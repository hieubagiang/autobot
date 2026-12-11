# CGV showtime watcher — design (short)

## Intent
Biết ngay khi CGV mở bán vé Avengers: Doomsday (movie id `26029800`, khởi chiếu 18/12/2026)
cho suất ngày **21/12/2026** tại **CGV Vincom Royal City**, hoặc tại bất kỳ rạp nào trong wish list.
Báo qua Telegram để người dùng kịp đặt vé.

## Findings (đã kiểm chứng 11/12/2026)
- `POST https://www.cgv.vn/default/cinemas/product/ajaxschedule/` với `id=26029800&dy=YYYYMMDD`
  trả HTML lịch chiếu toàn quốc. Cookie không cần.
- Rạp chỉ xuất hiện trong phản hồi khi đã có suất → "tên rạp xuất hiện" = vé đã mở.
- 20/12: 81 rạp, gồm `CGV Vincom Royal City` (site 054, có Rạp GOLDCLASS). 21/12: 51 rạp, chưa có Royal City.
  CGV mở lịch dần theo ngày/rạp.
- WAF (F5) trả "Request Rejected" (243 byte) nếu thiếu `Content-Type`, `Origin`, `Referer`, User-Agent kiểu Chrome.
  `id` sai trả ~110 byte rỗng.

## Goals
- Báo Telegram **một lần** khi một rạp trong wish list lần đầu xuất hiện cho ngày theo dõi, kèm giờ chiếu + link đặt vé.
- Chu kỳ poll cấu hình được: `1m` hoặc `30m` (hoặc số giây tuỳ ý), mặc định `1m`; cộng jitter ngẫu nhiên.
- Wish list cấu hình được, khớp theo một phần tên rạp (không phân biệt hoa thường), mặc định `Vincom Royal City`.
- Chạy được trên server (`/opt/autobot`) cùng các bot khác; có `--once` để test.

## Non-goals
- Không tự đặt vé, không đăng nhập, không dùng cookie người dùng.
- Không theo dõi phim/ngày khác ngoài tham số (mặc định cố định Doomsday + 21/12).
- Không dùng trình duyệt thật ở bản đầu.

## Anti-goals
- Báo lặp mỗi lần poll. Báo khi WAF lỗi như thể vé đã mở. Spam CGV (interval không dưới 30 giây).

## Approaches
1. **HTTP thuần `requests`, theo mẫu `tqtt_watch.py` — ĐƯỢC CHỌN.** Nhẹ, đã chạy được, hợp server. Rủi ro: WAF chặn IP datacenter.
2. Trình duyệt thật (Playwright/chrome-devtools): chắc nhưng nặng, hay hỏng.
3. HTTP + dự phòng trình duyệt: chắc nhất, code nhiều; để dành nếu cách 1 bị chặn trên server.

## Design
- File mới `cgv_watch.py` (+ `cgv_client.py` nếu cần tách), tái dùng `load_env_file` / `send_telegram_message`.
- Tham số: `--movie-id` (26029800), `--date` (20261221), `--cinema` (lặp được; mặc định "Vincom Royal City"),
  `--interval` (`1m` | `30m` | giây; mặc định `1m`), `--jitter` (mặc định 10s), `--once`, `--test-telegram`.
- Mỗi vòng: POST kèm header Chrome → parse các khối `<h3>tên rạp</h3>` và giờ chiếu (`<span>HH:MM</span>`, link `/site/…/seq/…`).
- Phân loại phản hồi: **OK** (có HTML lịch), **rỗng** (~110 byte: chưa có suất nào), **bị WAF** (chứa "Request Rejected").
  WAF/lỗi mạng → ghi log, tăng backoff, **không** coi là mở; sau N lần liên tiếp (mặc định 5) gửi 1 cảnh báo "watcher bị chặn".
- Khớp wish list → nếu rạp chưa nằm trong state thì gửi Telegram và ghi `data/cgv_watch_state.json`
  (ngày + tên rạp đã báo) để restart không báo lại.
- Rạp wish list đã mở thì tiếp tục theo dõi các rạp còn lại; thoát khi mọi rạp wish list đã báo (hoặc chạy mãi nếu `--keep-running`).
- Test: parser chạy trên HTML mẫu đã lưu (20/12 có Royal City, 21/12 không), không cần mạng; kiểm tra thật bằng `--once --date 20261220`.

## Left to the builder
Định dạng tin Telegram, cấu trúc log, tên file state, cách gom giờ chiếu theo phòng (GOLDCLASS/2D…), cập nhật `deploy.sh`/service nếu cần.
