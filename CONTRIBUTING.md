# Contributing

Work on a topic branch, not directly on the deployment branch. Keep each change limited to one behavior and explain which client contract it affects. For XiaoZhi, preserve `/stream_pcm` JSON, the no-result case, and an MP3 URL the client can reach. Keep the English and Vietnamese README sections in sync.

## Before review

1. Read the applicable repository instructions and inspect `git diff`. Do not commit environment files, signed audio URLs, secrets, local host settings or captured media.
2. Add or update **offline** tests. Stub upstream network and FFmpeg boundaries; use synthetic fixtures you can share. A real provider, Render service, Raspberry Pi runner or physical device is not a substitute for local tests.
3. In the pull request, name the base commit, the tests actually run, and anything unverified. Record deployment implications and a rollback target. Do not dispatch a deployment or reconfigure a live service to validate a contribution. See [SECURITY.md](SECURITY.md) for sensitive findings.

## Provenance and reuse

[Initial recorded commit](https://github.com/abc999roses/xiaozhi-music-server-2/commit/c643230) → [Docker changes](https://github.com/abc999roses/xiaozhi-music-server-2/commit/14aa21c) → [provider update](https://github.com/abc999roses/xiaozhi-music-server-2/commit/f93f451) → [review baseline](https://github.com/abc999roses/xiaozhi-music-server-2/commit/360c370b6401d611c9508bc4736b9327f32b032c). GitHub shows `chuhieu173` on these commits; `abc999roses` is the repository namespace. Neither fact proves sole authorship, earlier upstream sources or authority to license every file.

No project-level license was identified in that baseline. Do not presume permission to redistribute or relicense the application. Before proposing a license or importing code/media, identify its source, rights holder, version, license text and notice obligations. Retain attribution; flag unknown provenance for the maintainer rather than guessing. Public visibility is not a substitute for permission.

The service’s direct Python packages are listed in [requirements.txt](requirements.txt). Review each pinned release and its transitive dependencies separately; the Docker image also includes Python/Debian packages, CA certificates and FFmpeg, whose distribution obligations can depend on the build. Record the actual artifacts' notices before distributing an image. Their licenses are not a license for this application or for media served through it.
