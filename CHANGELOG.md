# Changelog

## Unreleased

This section describes the local stabilization changes relative to `360c370b6401d611c9508bc4736b9327f32b032c`, not a production release.

- Release the project under the MIT License.
- Remove the workflow that rebuilt a Raspberry Pi on every push to `master`. It stopped the running container before building, and it needed a self-hosted runner, which is unsafe on a public repository.
- Add a container health check on `/health`, so `docker ps` and Compose report an unresponsive process.
- Ignore an invalid integer setting with a warning instead of failing to start; accept spaces in comma-separated settings.
- Limit each in-process cache to 256 entries and drop expired ones. Previously the caches grew until a restart.
- Serve tracks from the cache even when all four resolver slots are busy, instead of returning 503.
- Report the remaining lifetime in `expiresIn` when a stream comes from the cache.
- Accept search results whose artists or title are null.
- Return a JSON 502 from `/api/search` and `/stream_pcm` when the provider fails, instead of a plain-text 500.
- Reject a search query that contains only spaces with HTTP 400.
- Fill in `mimeType` on `/api/stream`. It was always null.
- Reject video IDs that are not 11 ASCII letters, digits, `-` or `_` before contacting the provider.
- Add `PUBLIC_BASE_URL` to pin the address in `audio_url`. On Render it defaults to `RENDER_EXTERNAL_URL`.
- Replace `tv_embedded` with `default` in the player clients. The pinned yt-dlp has no `tv_embedded` and already fell back to its default clients, so lookups behave as before.
- Escape the thumbnail, duration and video ID on the demo page.
- Limit concurrent MP3 streams with `MAX_TRANSCODES` (default 8). Requests above the limit get HTTP 503.
- MP3 responses: check for invalid IDs, missing FFmpeg, upstream lookup failures, and first output bytes before committing a successful response. The intent is to return an HTTP error for startup failures instead of an empty 200. Once audio has started, the status cannot be changed; downstream interruptions terminate the stream.
- Suppress standalone ID3 tags so a zero-sample source produces a startup 502 rather than a metadata-only 200. Add an offline synthetic WAV test when FFmpeg is available.
- Bound provider URL lookups to four active workers per process. Return 503 when full, retain capacity accounting after HTTP timeout/cancellation, and return a sanitized 502 for malformed provider format data.
- Manage the FFmpeg subprocess asynchronously and release it on completion, failure or client disconnect. Do not report a normal end to an already-started stream when the encoder exits unsuccessfully.
- Document the English and Vietnamese setup and API, offline review, candidate health checks, rollback, provenance and private reporting.
