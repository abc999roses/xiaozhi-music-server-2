"""In-process HTTP contracts; includes an optional local FFmpeg regression."""
import asyncio
import re
import shutil
import subprocess
import tempfile
import threading
import wave
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import app as service


VIDEO = "demo_123-xy"
MP3 = f"/stream/{VIDEO}.mp3"
SOURCE = "https://audio.invalid/demo"


class FakeProcess:
    """Small async-process double. EOF does not imply the child has been reaped."""

    def __init__(self, *chunks):
        self.stdout = Mock()
        self.stdout.read = AsyncMock(side_effect=chunks)
        self.returncode = None
        self.terminate = Mock()
        self.kill = Mock()
        self.wait = AsyncMock(side_effect=self._wait)
        self.communicate = AsyncMock(side_effect=self._communicate)

    async def _wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    async def _communicate(self):
        await self._wait()
        return b"", None


class MusicHttpTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(service.app, raise_server_exceptions=False))
        self.resolve = self.enterContext(patch.object(service, "_resolve_stream_sync"))
        self.resolve.return_value = service.StreamResponse(videoId=VIDEO, url=SOURCE, mimeType="audio/mp4")
        self.search = self.enterContext(patch.object(service, "_search_sync"))
        self.get = self.enterContext(patch.object(service.requests, "get", side_effect=AssertionError("unmocked HTTP")))
        self.which = self.enterContext(patch.object(service.shutil, "which", return_value="/fake/ffmpeg"))
        self.spawn = self.enterContext(patch.object(asyncio, "create_subprocess_exec", new_callable=AsyncMock))
        # Guard the synchronous path as well when checking the pre-fix revision.
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("unexpected subprocess")))

    def assert_error(self, response, status):
        self.assertEqual(response.status_code, status)
        self.assertTrue(response.headers["content-type"].startswith("application/json"))
        self.assertTrue(response.json()["detail"])

    def test_invalid_id(self):
        self.assert_error(self.client.get("/stream/bad.mp3"), 400)
        self.resolve.assert_not_called()
        self.spawn.assert_not_awaited()

    def test_missing_ffmpeg(self):
        self.which.return_value = None
        self.assert_error(self.client.get(MP3), 503)
        self.resolve.assert_not_called()
        self.spawn.assert_not_awaited()

    def test_missing_audio(self):
        self.resolve.side_effect = HTTPException(404, "No audio")
        self.assert_error(self.client.get(MP3), 404)
        self.resolve.assert_called_once_with(VIDEO)
        self.spawn.assert_not_awaited()

    def test_provider_failure(self):
        self.resolve.side_effect = HTTPException(502, "Upstream unavailable")
        self.assert_error(self.client.get(MP3), 502)
        self.resolve.assert_called_once_with(VIDEO)
        self.spawn.assert_not_awaited()

    def test_unstartable_ffmpeg(self):
        self.spawn.side_effect = OSError("unavailable")
        self.assert_error(self.client.get(MP3), 503)

    def test_empty_output_before_response(self):
        proc = self.spawn.return_value = FakeProcess(b"")
        self.assert_error(self.client.get(MP3), 502)
        self.assertIsNotNone(proc.returncode, "empty stream left a child running")

    def test_silent_ffmpeg_times_out_before_response(self):
        proc = self.spawn.return_value = FakeProcess()
        async def stall(size):
            await asyncio.Event().wait()
        proc.stdout.read.side_effect = stall
        with patch.object(service, "FFMPEG_READ_TIMEOUT", 0.05, create=True):
            self.assert_error(self.client.get(MP3), 502)
        self.assertIsNotNone(proc.returncode, "silent stream left a child running")

    def test_mp3_success(self):
        proc = self.spawn.return_value = FakeProcess(b"ID3", b"frame", b"")
        response = self.client.get(MP3)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "audio/mpeg")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["accept-ranges"], "none")
        self.assertEqual(response.content, b"ID3frame")
        self.resolve.assert_called_once_with(VIDEO)
        self.spawn.assert_awaited_once()
        self.assertIn(SOURCE, self.spawn.await_args.args)
        self.assertIsNotNone(proc.returncode, "completed stream left a child running")

    @staticmethod
    async def drive_mp3(receive, send):
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1", "method": "GET", "scheme": "http", "path": MP3,
            "raw_path": MP3.encode(), "root_path": "", "query_string": b"",
            "headers": [], "client": ("test", 1), "server": ("test", 80),
        }
        await asyncio.wait_for(service.app(scope, receive, send), timeout=2)

    def test_disconnect_during_ffmpeg_startup(self):
        # The first stdout read never completes. A disconnect, not the 20s
        # output timeout, must end the request without committing a false 200.
        proc = self.spawn.return_value = FakeProcess()

        async def run():
            reading = asyncio.Event()
            never = asyncio.Event()
            sent = []

            async def read(size):
                reading.set()
                await never.wait()

            async def receive():
                await reading.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                sent.append(message)

            proc.stdout.read.side_effect = read
            await self.drive_mp3(receive, send)
            self.assertTrue(reading.is_set())
            self.assertFalse(any(m.get("status") == 200 or m.get("body") for m in sent))

        asyncio.run(run())
        proc.terminate.assert_called_once()
        self.assertIsNotNone(proc.returncode, "startup disconnect left a child running")

    def test_failed_encoder_after_first_bytes_does_not_finish_response(self):
        proc = self.spawn.return_value = FakeProcess(b"partial", b"")

        async def failed_exit():
            proc.returncode = 7
            return 7

        async def run():
            sent = []
            never = asyncio.Event()

            async def receive():
                await never.wait()

            async def send(message):
                sent.append(message)

            proc.wait.side_effect = failed_exit
            with self.assertRaises(ExceptionGroup) as error:
                await self.drive_mp3(receive, send)
            self.assertIsNotNone(error.exception.subgroup(RuntimeError))
            self.assertEqual([m["status"] for m in sent if "status" in m], [200])
            bodies = [m for m in sent if m["type"] == "http.response.body"]
            self.assertEqual([m["body"] for m in bodies], [b"partial"])
            self.assertTrue(all(m.get("more_body") for m in bodies))

        asyncio.run(run())
        self.assertEqual(proc.returncode, 7)

    def test_mp3_disconnect_reaps_child(self):
        # TestClient buffers bytes, so drive the HTTP disconnect at the ASGI boundary.
        proc = self.spawn.return_value = FakeProcess()
        async def run():
            first_body = asyncio.Event()
            never = asyncio.Event()
            sent = []
            async def read(size):
                if proc.stdout.read.await_count == 1:
                    return b"ID3"
                await never.wait()
            async def receive():
                await first_body.wait()
                return {"type": "http.disconnect"}
            async def send(message):
                sent.append(message)
                if message["type"] == "http.response.body" and message.get("body"):
                    first_body.set()
            proc.stdout.read.side_effect = read
            await self.drive_mp3(receive, send)
            self.assertEqual(sent[0]["status"], 200)
            self.assertTrue(first_body.is_set())
        asyncio.run(run())
        proc.terminate.assert_called_once()
        self.assertIsNotNone(proc.returncode, "disconnect left a child running")

    def test_health_and_search(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        track = service.Track(videoId=VIDEO, title="Demo", artists=["Artist"], youtubeUrl=SOURCE)
        self.search.return_value = [track]
        response = self.client.get("/api/search", params={"q": "demo", "limit": 2})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["videoId"], VIDEO)
        self.search.assert_called_once_with("demo", 2)

    def test_xiaozhi_metadata_returns_local_mp3_url(self):
        self.enterContext(patch.object(service, "PUBLIC_BASE_URL", "", create=True))
        self.search.return_value = [service.Track(videoId=VIDEO, title="Demo", artists=["A"], youtubeUrl=SOURCE)]
        response = self.client.get("/stream_pcm", params={"song": "song", "artist": "artist"},
                                   headers={"x-forwarded-host": "public.invalid", "x-forwarded-proto": "https"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"title": "Demo", "artist": "A", "audio_url": f"https://public.invalid{MP3}",
                                           "lyric_url": "", "video_id": VIDEO})
        self.search.assert_called_once_with("song artist", 1)
        self.resolve.assert_not_called()

    def test_provider_metadata(self):
        response = self.client.get(f"/api/stream/{VIDEO}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["url"], SOURCE)
        self.resolve.assert_called_once_with(VIDEO)

    def test_audio_passes_range_and_closes_upstream(self):
        upstream = Mock(status_code=206, headers={"Content-Type": "audio/mp4", "Content-Length": "2",
                                                 "Content-Range": "bytes 1-2/5", "Accept-Ranges": "bytes"})
        upstream.iter_content.return_value = [b"a", b"", b"b"]
        self.get.side_effect = None
        self.get.return_value = upstream
        response = self.client.get(f"/api/audio/{VIDEO}", headers={"Range": "bytes=1-2"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, b"ab")
        self.assertEqual(response.headers["content-range"], "bytes 1-2/5")
        self.assertEqual(response.headers["content-type"], "audio/mp4")
        self.assertEqual(response.headers["accept-ranges"], "bytes")
        self.assertEqual(self.get.call_args.kwargs["headers"]["Range"], "bytes=1-2")
        upstream.close.assert_called_once_with()
        self.spawn.assert_not_awaited()

    def test_search_provider_failure_is_a_safe_502(self):
        self.search.side_effect = ConnectionError("https://provider.invalid/?key=private")
        for path, params in (("/api/search", {"q": "demo"}), ("/stream_pcm", {"song": "demo"})):
            with self.subTest(path=path), self.assertLogs(service.logger, "WARNING") as logs:
                response = self.client.get(path, params=params)
                self.assert_error(response, 502)
                self.assertNotIn("private", response.text + "".join(logs.output))

    def test_blank_search_is_rejected_without_a_provider_call(self):
        self.assert_error(self.client.get("/api/search", params={"q": "  "}), 400)
        self.assert_error(self.client.get("/stream_pcm", params={"song": " ", "artist": " "}), 400)
        self.search.assert_not_called()

    def test_malformed_ids_never_reach_the_provider(self):
        for video_id in ("bad", "a" * 10, "a" * 12, "ế" * 11, "demo.123-xy"):
            for path in (f"/api/stream/{video_id}", f"/api/audio/{video_id}", f"/stream/{video_id}.mp3"):
                with self.subTest(path=path):
                    self.assert_error(self.client.get(path), 400)
        self.resolve.assert_not_called()

    def test_configured_address_wins_over_forwarded_headers(self):
        self.search.return_value = [service.Track(videoId=VIDEO, title="Demo", youtubeUrl=SOURCE)]
        with patch.object(service, "PUBLIC_BASE_URL", "https://music.example"):
            response = self.client.get("/stream_pcm", params={"song": "song"},
                                       headers={"x-forwarded-host": "attacker.invalid"})
        self.assertEqual(response.json()["audio_url"], f"https://music.example{MP3}")

    def test_homepage_escapes_provider_values(self):
        page = self.client.get("/").text
        template = page[page.index("items.map("):page.index(".join('')")]
        values = re.findall(r"\$\{(.*?)\}", template)
        self.assertTrue(values)
        for value in values:
            with self.subTest(value=value):
                self.assertTrue(value.startswith("esc("), "provider data is inserted into HTML without escaping")

    def test_transcode_limit_refuses_then_recovers(self):
        self.enterContext(patch.object(service, "_transcode_slots", threading.BoundedSemaphore(1), create=True))
        self.spawn.side_effect = lambda *args, **kwargs: FakeProcess(b"frame", b"")
        with service._transcode_slots:
            self.assert_error(self.client.get(MP3), 503)
            self.spawn.assert_not_awaited()
        for _ in range(2):  # A finished stream gives its slot back.
            self.assertEqual(self.client.get(MP3).status_code, 200)
        self.spawn.side_effect = OSError("unavailable")
        for _ in range(2):  # So does one that fails to start.
            response = self.client.get(MP3)
            self.assert_error(response, 503)
            self.assertIn("FFmpeg", response.json()["detail"])


class ResolverTests(unittest.TestCase):
    def test_capacity_stays_occupied_until_worker_exits(self):
        async def run(cancel):
            started = [threading.Event() for _ in range(service.RESOLVE_WORKERS)]
            release = threading.Event()
            result = service.StreamResponse(videoId=VIDEO, url=SOURCE)

            def resolve(key):
                if key.isdigit():
                    started[int(key)].set()
                    if not release.wait(5):
                        raise AssertionError("worker not released")
                return result

            with patch.object(service, "_resolve_stream_sync", side_effect=resolve) as lookup, \
                    patch.object(service, "RESOLVE_TIMEOUT", 1 if not cancel else 4):
                jobs = [asyncio.create_task(service._resolve_stream(str(i))) for i in range(len(started))]
                try:
                    for event in started:
                        self.assertTrue(await asyncio.to_thread(event.wait, 1))
                    if cancel:
                        for task in jobs:
                            task.cancel()
                    done = await asyncio.gather(*jobs, return_exceptions=True)
                    for exc in done:
                        if cancel:
                            self.assertIsInstance(exc, asyncio.CancelledError)
                        else:
                            self.assertIsInstance(exc, HTTPException)
                            self.assertEqual(exc.status_code, 502)
                    with self.assertRaises(HTTPException) as busy:
                        await service._resolve_stream(VIDEO)
                    self.assertEqual(busy.exception.status_code, 503)
                    self.assertEqual(lookup.call_count, len(jobs), "busy work was queued")
                finally:
                    release.set()
                    await asyncio.gather(*jobs, return_exceptions=True)
                async def retry():
                    while True:
                        try:
                            return await service._resolve_stream(VIDEO)
                        except HTTPException as exc:
                            if exc.status_code != 503:
                                raise
                            await asyncio.sleep(0.005)
                self.assertEqual(await asyncio.wait_for(retry(), 1), result)

        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                asyncio.run(run(cancel))

    def test_extractor_metadata_errors(self):
        service._stream_cache.clear()
        self.addCleanup(service._stream_cache.clear)
        with patch.object(service.yt_dlp, "YoutubeDL") as ydl, \
                TestClient(service.app, raise_server_exceptions=False) as client:
            extract = ydl.return_value.__enter__.return_value.extract_info
            cases = [
                ({"formats": None}, 502),
                ({"formats": [{"url": SOURCE, "acodec": None}]}, 502),
                ({"formats": []}, 404),
                ({"formats": [{"url": SOURCE, "acodec": "none"}]}, 404),
            ]
            for payload, status in cases:
                with self.subTest(payload=payload):
                    extract.return_value = payload
                    resp = client.get(f"/api/stream/{VIDEO}")
                    self.assertEqual(resp.status_code, status)
                    self.assertTrue(resp.json()["detail"])
                    self.assertNotIn(SOURCE, resp.text)

    def test_cached_stream_is_served_while_all_workers_are_busy(self):
        cached = service.StreamResponse(videoId=VIDEO, url=SOURCE)
        service._stream_cache.set(VIDEO, cached, 60)
        self.addCleanup(service._stream_cache.clear)
        for _ in range(service.RESOLVE_WORKERS):
            self.assertTrue(service._resolver_slots.acquire(blocking=False))
            self.addCleanup(service._resolver_slots.release)
        self.assertEqual(asyncio.run(service._resolve_stream(VIDEO)).url, SOURCE)


@unittest.skipUnless(shutil.which("ffmpeg"), "local FFmpeg not installed")
class LocalFFmpegTests(unittest.TestCase):
    def test_synthetic_audio_and_empty_input(self):
        # No provider or HTTP listener: feed a generated local WAV to the real
        # encoder and decode the HTTP response to distinguish frames from tags.
        with tempfile.TemporaryDirectory() as tmp, TestClient(service.app) as client:
            path = Path(tmp) / "fixture.wav"
            for samples, status in [(0, 502), (1600, 200)]:
                with self.subTest(samples=samples):
                    with wave.open(str(path), "wb") as wav:
                        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                        wav.writeframes(b"\x00\x00" * samples)
                    fixture = service.StreamResponse(videoId=VIDEO, url=str(path))
                    with patch.object(service, "_resolve_stream_sync", return_value=fixture):
                        response = client.get(MP3)
                    self.assertEqual(response.status_code, status)
                    if samples:
                        self.assertEqual(response.headers["content-type"], "audio/mpeg")
                        decoded = subprocess.run(
                            ["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0", "-f", "s16le", "pipe:1"],
                            input=response.content, capture_output=True, check=True, timeout=5,
                        )
                        self.assertGreaterEqual(len(decoded.stdout), samples * 2)
                    else:
                        self.assertTrue(response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
