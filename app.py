"""Small YouTube Music backed API for Render's free web service."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import lru_cache
from threading import BoundedSemaphore, Lock
from typing import Any, Generic, TypeVar

import requests
import yt_dlp
from anyio import CancelScope, create_task_group
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.types import Receive, Scope, Send
from ytmusicapi import YTMusic


logger = logging.getLogger("music_server")


def _int_env(name: str, default: int, minimum: int = 0) -> int:
    """Read an integer setting. A typo must not stop the server from starting."""
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
        if value < minimum:
            raise ValueError
    except ValueError:
        logger.warning("Ignoring %s: expected an integer of at least %d, using %d", name, minimum, default)
        return default
    return value


def _list_env(name: str, default: str) -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


class Track(BaseModel):
    videoId: str
    title: str
    artists: list[str] = Field(default_factory=list)
    album: str | None = None
    duration: str | None = None
    thumbnail: str | None = None
    youtubeUrl: str


class StreamResponse(BaseModel):
    videoId: str
    url: str
    mimeType: str | None = None
    bitrate: int | None = None
    expiresIn: int | None = None


class XiaozhiStreamResponse(BaseModel):
    title: str
    artist: str
    audio_url: str
    lyric_url: str = ""
    video_id: str | None = None


# Render sets RENDER_EXTERNAL_URL by itself.
PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")


def public_base_url(request: Request) -> str:
    """Return the address that the device should call for audio.

    Without a configured address this relies on request headers, which any
    client can set. That is acceptable on a LAN, not on a public server.
    """
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
    host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc)).split(",")[0].strip()
    return f"{proto}://{host}".rstrip("/")


app = FastAPI(title="Lightweight Music Server", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_list_env("CORS_ORIGINS", "*"),
    allow_methods=["GET"],
    allow_headers=["*"],
)


@lru_cache(maxsize=1)
def music_client() -> YTMusic:
    return YTMusic()


T = TypeVar("T")


class _TTLCache(Generic[T]):
    """Bounded cache that drops the least recently used entry when full."""

    def __init__(self, max_entries: int) -> None:
        self._max_entries = max_entries
        self._entries: OrderedDict[str, tuple[float, T]] = OrderedDict()
        self._lock = Lock()  # Search and resolver threads share the caches.

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, key: str) -> T | None:
        entry = self.get_with_ttl(key)
        return None if entry is None else entry[0]

    def get_with_ttl(self, key: str) -> tuple[T, float] | None:
        """Return the value and its remaining lifetime in seconds."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            remaining = entry[0] - time.monotonic()
            if remaining <= 0:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return entry[1], remaining

    def set(self, key: str, value: T, ttl: float) -> None:
        with self._lock:
            self._entries[key] = (time.monotonic() + ttl, value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


CACHE_ENTRIES = 256
_search_cache: _TTLCache[list[Track]] = _TTLCache(CACHE_ENTRIES)
_stream_cache: _TTLCache[StreamResponse] = _TTLCache(CACHE_ENTRIES)
SEARCH_TTL = _int_env("SEARCH_CACHE_TTL", 300)
STREAM_TTL = _int_env("STREAM_CACHE_TTL", 180)
YOUTUBE_PLAYER_CLIENTS = _list_env("YOUTUBE_PLAYER_CLIENTS", "default,web_safari,android_vr")


def _thumbnail(item: dict[str, Any]) -> str | None:
    thumbs = item.get("thumbnails") or []
    return thumbs[-1].get("url") if thumbs else None


def _track(item: dict[str, Any]) -> Track:
    artists = [a.get("name", "") for a in item.get("artists") or [] if a.get("name")]
    album = item.get("album")
    return Track(
        videoId=item["videoId"],
        title=item.get("title") or "Untitled",
        artists=artists,
        album=album.get("name") if isinstance(album, dict) else album,
        duration=item.get("duration"),
        thumbnail=_thumbnail(item),
        youtubeUrl=f"https://music.youtube.com/watch?v={item['videoId']}",
    )


def _search_sync(query: str, limit: int) -> list[Track]:
    cached = _search_cache.get(query)
    if cached is not None:
        return cached[:limit]
    results = music_client().search(query, filter="songs")
    tracks = [_track(item) for item in results if item.get("videoId")]
    _search_cache.set(query, tracks, SEARCH_TTL)
    return tracks[:limit]


async def _search(query: str, limit: int) -> list[Track]:
    query = query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Từ khóa tìm kiếm không được để trống")
    try:
        return await asyncio.to_thread(_search_sync, query, limit)
    except Exception as exc:
        # The message can contain request details. The type is enough to triage.
        logger.warning("Search failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Không tìm được nhạc từ nhà cung cấp") from None


class _QuietExtractorLogger:
    """Extractor diagnostics can contain signed media URLs. Do not emit them."""

    def debug(self, message: str) -> None:
        pass

    warning = error = debug


# yt-dlp describes a format by file extension, not by MIME type.
AUDIO_MIME_TYPES = {
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "webm": "audio/webm",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
}


def _cached_stream(video_id: str) -> StreamResponse | None:
    entry = _stream_cache.get_with_ttl(video_id)
    if entry is None:
        return None
    response, remaining = entry
    return response.model_copy(update={"expiresIn": int(remaining)})


def _resolve_stream_sync(video_id: str) -> StreamResponse:
    cached = _cached_stream(video_id)
    if cached is not None:
        return cached
    info = None
    provider_blocked = False
    for player_client in YOUTUBE_PLAYER_CLIENTS:
        options = {
            "quiet": True,
            "logger": _QuietExtractorLogger(),
            "no_warnings": True,
            "skip_download": True,
            "format": "bestaudio/best",
            "noplaylist": True,
            "socket_timeout": 10,
            "retries": 1,
            "extractor_retries": 1,
            "extractor_args": {"youtube": {"player_client": [player_client]}},
        }
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
            if info:
                break
        except Exception as exc:
            # Extractor errors can contain signed URLs. Only expose a safe category.
            provider_blocked = provider_blocked or "Sign in to confirm" in str(exc) or "not a bot" in str(exc)
    if not info:
        detail = "YouTube yêu cầu xác minh" if provider_blocked else "Không lấy được luồng âm thanh từ nhà cung cấp"
        raise HTTPException(status_code=502, detail=detail)
    try:
        if not isinstance(info, dict) or not isinstance(info.get("formats", []), list):
            raise ValueError("invalid provider format list")
        formats = [f for f in info.get("formats", []) if f.get("url") and f.get("acodec") != "none"]
        if not formats and info.get("url") and info.get("acodec") != "none":
            formats = [info]
        if not formats:
            raise HTTPException(status_code=404, detail="Video không có audio stream khả dụng")
        # Prefer formats that common ESP32 audio decoders can consume directly.
        # AAC in an MP4 container is broadly supported by ESP32 audio players.
        # Prefer it over Opus/WebM, which many Xiaozhi builds cannot decode.
        def format_score(fmt: dict[str, Any]) -> tuple[int, float]:
            codec = fmt.get("acodec", "")
            preference = 3 if codec.startswith("mp4a") else 2 if codec.startswith("mp3") else 1
            return preference, float(fmt.get("abr") or fmt.get("tbr") or 0)

        chosen = max(formats, key=format_score)
        response = StreamResponse(videoId=video_id, url=chosen["url"], mimeType=AUDIO_MIME_TYPES.get(chosen.get("ext")), bitrate=int(chosen["abr"]) if chosen.get("abr") else None, expiresIn=STREAM_TTL)
    except (AttributeError, TypeError, ValueError, OverflowError):
        # A malformed upstream payload is not an application failure. Do not
        # expose validation details, which can contain temporary source URLs.
        raise HTTPException(status_code=502, detail="Dữ liệu âm thanh từ nhà cung cấp không hợp lệ") from None
    _stream_cache.set(video_id, response, STREAM_TTL)
    return response


@app.get("/", response_class=HTMLResponse)
async def root() -> str:
    return """<!doctype html>
<html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Music Server Test</title><style>
body{font:16px system-ui;background:#10131a;color:#eef1f7;max-width:760px;margin:40px auto;padding:0 18px}h1{margin-bottom:6px}p{color:#aeb8c8}.search{display:flex;gap:8px;margin:24px 0}.search input{flex:1;padding:13px;border:1px solid #394354;border-radius:9px;background:#1a202c;color:white;font-size:16px}.search button,.play{border:0;border-radius:9px;padding:12px 16px;background:#6c7cff;color:white;cursor:pointer}.card{display:flex;gap:14px;align-items:center;background:#181e29;border-radius:12px;padding:10px;margin:9px 0}.card img{width:64px;height:64px;object-fit:cover;border-radius:7px}.meta{flex:1}.title{font-weight:650}.sub{color:#aeb8c8;font-size:13px;margin-top:4px}audio{width:100%;margin-top:22px}#status{color:#9fe3b1;min-height:22px}
</style></head><body><h1>Music Server</h1><p>Tìm nhạc từ YouTube Music và phát qua audio proxy của server.</p>
<div class="search"><input id="q" value="lofi" placeholder="Tên bài hát hoặc nghệ sĩ"><button onclick="search()">Tìm</button></div><div id="status"></div><div id="results"></div><audio id="player" controls></audio>
<script>const $=id=>document.getElementById(id); async function search(){let q=$("q").value.trim();if(!q)return;$("status").textContent="Đang tìm...";try{let r=await fetch('/api/search?q='+encodeURIComponent(q));if(!r.ok)throw Error(await r.text());let items=await r.json();$("results").innerHTML=items.map(t=>`<div class="card"><img src="${esc(t.thumbnail||'')}" alt=""><div class="meta"><div class="title">${esc(t.title)}</div><div class="sub">${esc((t.artists||[]).join(', '))} · ${esc(t.duration||'')}</div></div><button class="play" data-id="${esc(t.videoId)}" onclick="play(this.dataset.id,this)">▶</button></div>`).join('');$("status").textContent=items.length+' kết quả';}catch(e){$("status").textContent='Lỗi: '+e.message}}async function play(id,button){button.textContent='…';let p=$("player");p.pause();p.removeAttribute('src');p.load();p.src='/api/audio/'+encodeURIComponent(id)+'?play='+Date.now();p.onplaying=()=>button.textContent='▶';p.onerror=()=>{button.textContent='▶';$("status").textContent='Không phát được audio, hãy thử lại';};try{await p.play();}catch(e){button.textContent='▶';$("status").textContent='Trình duyệt chặn phát audio: '+e.message;}}function esc(s){return String(s).replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',"'":'&#039;'}[c]))}search();</script></body></html>"""


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/search", response_model=list[Track])
async def search(q: str = Query(min_length=1, max_length=200), limit: int = Query(default=20, ge=1, le=50)) -> list[Track]:
    return await _search(q, limit)


@app.get("/stream_pcm", response_model=XiaozhiStreamResponse)
async def xiaozhi_stream_pcm(request: Request, song: str = Query(min_length=1, max_length=160), artist: str = Query(default="", max_length=160)) -> XiaozhiStreamResponse:
    """Xiaozhi-compatible search contract. The returned URL is MP3."""
    tracks = await _search(f"{song.strip()} {artist.strip()}", 1)
    if not tracks:
        return XiaozhiStreamResponse(title=song, artist=artist, audio_url="")
    track = tracks[0]
    base = public_base_url(request)
    return XiaozhiStreamResponse(
        title=track.title,
        artist=", ".join(track.artists) or artist,
        audio_url=f"{base}/stream/{track.videoId}.mp3",
        lyric_url="",
        video_id=track.videoId,
    )


# The executor starts threads lazily. Its slots belong to the actual jobs:
# cancelling an HTTP wait cannot stop an extractor that is already running.
RESOLVE_WORKERS = 4
RESOLVE_TIMEOUT = 30
_resolver_pool = ThreadPoolExecutor(max_workers=RESOLVE_WORKERS, thread_name_prefix="stream-resolver")
_resolver_slots = BoundedSemaphore(RESOLVE_WORKERS)


async def _resolve_stream(video_id: str) -> StreamResponse:
    cached = _cached_stream(video_id)
    if cached is not None:
        return cached  # No provider call, so no worker slot is needed.
    if not _resolver_slots.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="Bộ phân giải âm thanh đang bận")
    try:
        job = _resolver_pool.submit(_resolve_stream_sync, video_id)
    except BaseException:
        _resolver_slots.release()
        raise
    job.add_done_callback(lambda _: _resolver_slots.release())
    try:
        return await asyncio.wait_for(asyncio.wrap_future(job), timeout=RESOLVE_TIMEOUT)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=502, detail="Nhà cung cấp âm thanh không phản hồi") from None


VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def _check_video_id(video_id: str) -> None:
    if not VIDEO_ID.fullmatch(video_id):
        raise HTTPException(status_code=400, detail="video_id không hợp lệ")


@app.get("/api/stream/{video_id}", response_model=StreamResponse)
async def stream(video_id: str) -> StreamResponse:
    _check_video_id(video_id)
    return await _resolve_stream(video_id)


@app.get("/api/audio/{video_id}")
async def audio(video_id: str, request: Request) -> StreamingResponse:
    """Proxy actual audio bytes so simple ESP32 HTTP clients can decode them."""
    _check_video_id(video_id)
    stream_info = await _resolve_stream(video_id)
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
    if request.headers.get("range"):
        headers["Range"] = request.headers["range"]
    upstream = None
    try:
        upstream = await asyncio.to_thread(requests.get, stream_info.url, headers=headers, stream=True, timeout=20)
        upstream.raise_for_status()
    except requests.RequestException:
        if upstream is not None:
            upstream.close()
        raise HTTPException(status_code=502, detail="Không mở được audio stream") from None
    response_headers = {k: v for k, v in (("Content-Length", upstream.headers.get("Content-Length")), ("Content-Range", upstream.headers.get("Content-Range")), ("Accept-Ranges", upstream.headers.get("Accept-Ranges", "bytes")), ("Cache-Control", "no-store")) if v}
    media_type = upstream.headers.get("Content-Type") or stream_info.mimeType or "audio/mpeg"
    media_type = media_type.split(";")[0]
    def body():
        try:
            for chunk in upstream.iter_content(chunk_size=32 * 1024):
                if chunk:
                    yield chunk
        except requests.RequestException:
            # The browser/ESP32 may close a range request before the full
            # response finishes. Do not turn that normal disconnect into a
            # noisy ASGI 500 traceback.
            return
        finally:
            upstream.close()

    return StreamingResponse(body(), media_type=media_type, headers=response_headers, status_code=206 if upstream.status_code == 206 else 200)


FFMPEG_READ_TIMEOUT = 20  # seconds without any output, not a limit on song length
FFMPEG_STOP_TIMEOUT = 3
MAX_TRANSCODES = _int_env("MAX_TRANSCODES", 8, minimum=1)
_transcode_slots = BoundedSemaphore(MAX_TRANSCODES)


async def _stop_ffmpeg(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.terminate()
    # Drain stdout while waiting: waiting on a child with a full pipe can hang.
    try:
        await asyncio.wait_for(process.communicate(), timeout=FFMPEG_STOP_TIMEOUT)
    except asyncio.TimeoutError:
        with suppress(ProcessLookupError):
            process.kill()
        await process.communicate()


class _MP3Response(StreamingResponse):
    def __init__(self, ffmpeg: str, url: str) -> None:
        super().__init__((), media_type="audio/mpeg", headers={"Cache-Control": "no-store", "Accept-Ranges": "none"})
        self.ffmpeg = ffmpeg
        self.url = url

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not _transcode_slots.acquire(blocking=False):
            response = JSONResponse({"detail": "Server đang phát tối đa số luồng MP3"}, status_code=503)
            await response(scope, receive, send)
            return
        try:
            await self._stream(scope, receive, send)
        finally:
            _transcode_slots.release()

    async def _stream(self, scope: Scope, receive: Receive, send: Send) -> None:
        # A single listener covers both startup and streaming. Relying on the
        # default listener would leave the child running during preflight.
        async with create_task_group() as group:
            async def watch_disconnect() -> None:
                await self.listen_for_disconnect(receive)
                group.cancel_scope.cancel()

            group.start_soon(watch_disconnect)
            try:
                await self._transcode(send)
            except HTTPException as exc:
                # Only startup errors use HTTPException; headers are not sent yet.
                response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
                await response(scope, receive, send)
            finally:
                group.cancel_scope.cancel()

    async def _transcode(self, send: Send) -> None:
        try:
            with CancelScope(shield=True):
                process = await asyncio.create_subprocess_exec(
                    self.ffmpeg, "-nostdin", "-loglevel", "error",
                    "-rw_timeout", str(FFMPEG_READ_TIMEOUT * 1_000_000), "-i", self.url,
                    "-vn", "-codec:a", "libmp3lame", "-b:a", "128k", "-f", "mp3",
                    "-id3v2_version", "0", "pipe:1",  # Do not emit a header for empty audio.
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                )
        except OSError:
            raise HTTPException(status_code=503, detail="Không khởi động được FFmpeg") from None

        try:
            reader = process.stdout
            assert reader is not None
            try:
                first = await asyncio.wait_for(reader.read(32 * 1024), timeout=FFMPEG_READ_TIMEOUT)
            except (OSError, asyncio.TimeoutError):
                first = b""
            if not first:
                raise HTTPException(status_code=502, detail="Không nhận được dữ liệu MP3")

            async def chunks():
                yield first
                while chunk := await asyncio.wait_for(reader.read(32 * 1024), timeout=FFMPEG_READ_TIMEOUT):
                    yield chunk
                # EOF alone is not proof of success; do not send a normal
                # ASGI terminator after truncated output from a failed encoder.
                try:
                    status = await asyncio.wait_for(process.wait(), timeout=FFMPEG_STOP_TIMEOUT)
                except asyncio.TimeoutError:
                    raise RuntimeError("FFmpeg did not exit after output closed") from None
                if status != 0:
                    raise RuntimeError("FFmpeg did not finish the audio stream")

            self.body_iterator = chunks()
            await super().stream_response(send)
        finally:
            with CancelScope(shield=True):
                await _stop_ffmpeg(process)


@app.get("/stream/{video_id}.mp3")
async def mp3_stream(video_id: str) -> StreamingResponse:
    """Transcode the provider stream to MP3 for XiaoZhi's libhelix-mp3."""
    _check_video_id(video_id)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="MP3 stream cần FFmpeg trên server")
    info = await _resolve_stream(video_id)
    return _MP3Response(ffmpeg, info.url)
