# XiaoZhi Music Server

[English](#english) · [Tiếng Việt](#tiếng-việt)

## English

This FastAPI service looks up song metadata, resolves temporary provider URLs, and streams audio for a browser or XiaoZhi. The ESP32 contract returns a URL to **MP3**, not raw PCM. The application does not maintain a music library on disk. Use only content and access methods you are authorized to use; a provider denial is not an invitation to bypass its restrictions.

### Try it locally

Use a disposable checkout, Docker, and an unused local port. These commands build a local image and bind it to loopback only. They do not publish or deploy it.

```sh
docker build -t xiaozhi-music:local .
docker run --rm -p 127.0.0.1:10000:10000 xiaozhi-music:local
```

In a second terminal, run `curl -fsS http://127.0.0.1:10000/health`; expect HTTP 200 with `{"status":"ok"}`. Visit `/docs` there for the API. The homepage is an interactive demo and can make a provider request; it is not a no-network smoke check. The image includes FFmpeg and runs the service as a non-root user. A device on your LAN cannot reach your computer’s loopback address; configure a trusted LAN endpoint only after the local check passes.

For a Python-only development run, use Python 3.11 in a virtual environment, install `requirements.txt`, and start `python -m uvicorn app:app --host 127.0.0.1 --port 10000`. Install FFmpeg separately if you need the MP3 endpoint.

### Run the tests

From the repository root, in an activated Python 3.11 virtual environment:

```sh
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
```

Dependency installation needs a package source; the tests themselves use no network, account or live provider. If FFmpeg is installed, they also encode and decode a generated local WAV. The workflow runs these commands on pull requests and on pushes to `master`; it does not deploy.

All three routes that resolve source audio share four extractor slots per server process. At capacity a new lookup gets HTTP 503 without queuing; a track that is still cached does not need a slot. After 30 seconds the HTTP wait returns 502; that timeout cannot stop a running provider thread, so its slot remains occupied until it exits.

### Endpoints (all GET)

| Route | Result |
|---|---|
| `/health` | Process responds. Does not test provider access, the decoder, or audio quality. |
| `/api/search?q=...&limit=20` | Song metadata list; limit 1–50. HTTP 502 when the provider fails. |
| `/stream_pcm?song=...&artist=...` | XiaoZhi lookup; artist is optional. On a match, play `audio_url`; an empty value means no match, HTTP 502 means the lookup failed. |
| `/stream/{video_id}.mp3` | FFmpeg transcodes to MP3 for the device. |
| `/api/stream/{video_id}` | JSON with a temporary upstream URL; not the audio bytes. |
| `/api/audio/{video_id}` | Proxies provider audio bytes; encoding depends on the source. |
| `/`, `/docs` | Browser demo and interactive API documentation. |

### Configuration / Cấu hình

| Variable | Default | Meaning / Ý nghĩa |
|---|---|---|
| `PORT` | `10000` | Container listener / Cổng bên trong container. Map the host port accordingly. |
| `CORS_ORIGINS` | `*` | Browser origins, comma-separated / Các origin cho trình duyệt, phân tách bằng dấu phẩy. |
| `PUBLIC_BASE_URL` | empty / trống | Address used in `audio_url`, for example `https://music.example.org`. Set it on a public server; otherwise the address comes from request headers. On Render it defaults to `RENDER_EXTERNAL_URL` / Địa chỉ dùng trong `audio_url`. Nên đặt khi server mở ra internet; nếu trống, địa chỉ lấy từ header của yêu cầu. Trên Render, mặc định là `RENDER_EXTERNAL_URL`. |
| `SEARCH_CACHE_TTL` | `300` | In-process metadata cache lifetime, seconds / Thời gian cache kết quả tìm kiếm trong tiến trình (giây). |
| `STREAM_CACHE_TTL` | `180` | In-process URL cache lifetime, seconds / Thời gian cache URL trong tiến trình (giây); not a guarantee of provider URL validity. |
| `MAX_TRANSCODES` | `8` | MP3 streams encoded at the same time; one more gets HTTP 503. Lower it on a small host / Số luồng MP3 mã hoá cùng lúc; luồng tiếp theo nhận HTTP 503. Giảm bớt trên máy yếu. |
| `YOUTUBE_PLAYER_CLIENTS` | `default,web_safari,android_vr` | yt-dlp player clients, tried in order; `default` is the extractor's own choice / Các client của yt-dlp, thử lần lượt; `default` là lựa chọn của chính yt-dlp. |

Use full trusted origins for browser clients (e.g. `https://music.example.org`). CORS is not authentication. Supply applicable variables to the container explicitly; editing a shell file alone does not change a running process. No account cookie or API key is needed by the baseline.

Chỉ cho phép origin tin cậy khi dùng trình duyệt; CORS không thay cho xác thực. Truyền biến môi trường vào container; sửa file trên máy không tự cập nhật tiến trình đang chạy. Bản gốc không yêu cầu cookie tài khoản hoặc API key.

### Health gate and rollback

Before a separately approved deployment, identify the previous healthy revision, image digest/deploy ID, and matching nonsecret configuration. Keep that artifact available. Run the offline suite on the reviewed revision, start a **candidate** with no production routing, and check `/health` on the candidate. If it fails, leave the serving version in place. A green health check does not replace a separate, authorized playback test. Never validate a change by pushing it to the deployment branch.

* **Render:** `render.yaml` describes a Docker web service with `/health`. In a separate staging service confirm the exact revision, runtime and health path; review Render's auto-deploy setting on the live service before any future merge. Restore the previous eligible successful deploy from the service's Deploys page if needed, verify its configuration separately, and repeat the health check. [Render rollback behavior](https://render.com/docs/rollbacks).
* **Self-hosted:** no workflow in this repository deploys to a machine. `docker compose up -d --build` starts the service on a host you control, including a 64-bit Raspberry Pi. Try a candidate on a spare port first; do not replace a serving container to test it. Keep the previous image ID/digest and configuration until after cutover and validation. On failure, return routing to the old instance, or recreate it from the saved image and matching config, then check `/health` on the serving address. Do not rely on a fresh rebuild of an old tag as the only rollback path.

### License

[MIT](LICENSE). The license covers this application, not its dependencies, FFmpeg or the music you play through it. See the [contributor guide](CONTRIBUTING.md) for source history and [SECURITY.md](SECURITY.md) for private reporting.

## Tiếng Việt

Đây là dịch vụ FastAPI để tra thông tin bài hát, trả URL tạm thời từ nhà cung cấp hoặc truyền âm thanh tới trình duyệt và XiaoZhi. Tên `/stream_pcm` dễ gây nhầm: endpoint này trả **JSON có URL tới luồng MP3**, không trả PCM. Ứng dụng không lưu thư viện nhạc trên đĩa. Chỉ dùng nội dung và phương thức truy cập được phép; tôn trọng yêu cầu đăng nhập hoặc từ chối của nhà cung cấp.

### Chạy thử và kiểm tra

Hai lệnh Docker ở phần [Try it locally](#try-it-locally) tạo image trên máy và chỉ mở cổng trên loopback. Mở terminal thứ hai, gọi `curl -fsS http://127.0.0.1:10000/health`; kết quả mong đợi là HTTP 200 với `{"status":"ok"}`. Mở `/docs` để xem hợp đồng API. Trang `/` có thể tự gửi truy vấn ra nhà cung cấp, không dùng thay health check. Image có sẵn FFmpeg và chạy bằng user không phải root. Nếu dùng ESP32, kiểm tra trên máy trước rồi mới cấu hình địa chỉ mạng LAN tin cậy; loopback trên ESP32 là chính thiết bị.

Nếu không dùng Docker, dùng Python 3.11 trong môi trường ảo, cài `requirements.txt` và chạy lệnh Uvicorn ở phần tiếng Anh. Cần cài thêm FFmpeg để phát MP3.

Chạy hai lệnh ở phần [Run the tests](#run-the-tests) trong môi trường ảo. Chỉ bước cài phụ thuộc cần nguồn gói; khi chạy test không gọi mạng hay nhà cung cấp. Nếu máy có FFmpeg, bộ test cũng kiểm tra mã hoá và giải mã WAV tổng hợp. Workflow chạy test trên pull request và khi push lên `master`, không triển khai.

Ba endpoint cần phân giải URL âm thanh dùng chung tối đa bốn tác vụ mỗi tiến trình. Khi hết chỗ, yêu cầu mới nhận 503, không xếp hàng; bài còn trong cache không cần chỗ. Sau 30 giây chờ, HTTP trả 502 nhưng không thể ngắt thread của nhà cung cấp; chỉ khi tác vụ thực sự kết thúc mới nhả chỗ.

### Luồng gọi API

Gọi `GET /stream_pcm?song=...&artist=...` (có thể bỏ `artist`). Nếu `audio_url` rỗng thì không có kết quả, không gọi tiếp; HTTP 502 nghĩa là nhà cung cấp lỗi; nếu có, phát `/stream/{video_id}.mp3`. Trình duyệt có thể dùng `/api/search?q=...&limit=20` để tra metadata (giới hạn 1–50) và `/api/audio/{video_id}` để nhận luồng âm thanh gốc. `/api/stream/{video_id}` chỉ trả JSON chứa URL tạm thời. Không ghi URL này vào log, issue hoặc firmware. `/health` báo tiến trình đang đáp ứng, không chứng minh phần tìm kiếm, nguồn nhạc hoặc bộ giải mã hoạt động.

### Trước khi triển khai và cách quay lui

Ghi lại commit, digest image hoặc mã deploy đang tốt và cấu hình tương ứng (không ghi bí mật). Chạy bộ test offline, khởi động bản mới ở một cổng hoặc dịch vụ thử riêng rồi kiểm tra `/health`. Nếu lỗi, giữ nguyên bản đang phục vụ. Nếu cần kiểm tra âm thanh, dùng nội dung được phép trong môi trường thử; không xem HTTP 200 ở `/health` là kết quả phát nhạc.

* **Render:** dùng Dockerfile và đường dẫn `/health` trong `render.yaml`. Kiểm tra cài đặt auto-deploy của service trước khi merge. Nếu cần quay lui, chọn bản deploy thành công trước đó đủ điều kiện trong **Deploys**, đối chiếu lại cấu hình và kiểm tra `/health`; rollback không khôi phục mọi cài đặt.
* **Máy tự quản:** repo này không có workflow nào tự triển khai lên máy. Chạy `docker compose up -d --build` trên máy của bạn, kể cả Raspberry Pi 64-bit. Thử bản mới ở một cổng khác trước, không thay container đang phục vụ để kiểm thử. Giữ image tốt và cấu hình cũ đến hết quá trình xác nhận. Khi gặp lỗi, chuyển lại instance cũ hoặc tạo lại từ đúng image đã lưu; kiểm tra `/health` ở địa chỉ đang phục vụ.

### Giấy phép

[MIT](LICENSE). Giấy phép này áp dụng cho ứng dụng, không áp dụng cho thư viện phụ thuộc, FFmpeg hay bản nhạc bạn phát. Xem [CONTRIBUTING.md](CONTRIBUTING.md) để biết lịch sử mã nguồn và [SECURITY.md](SECURITY.md) để báo lỗi riêng tư.
