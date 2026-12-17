# CGV đăng nhập qua Telegram + sơ đồ ghế (design, short) — Giai đoạn 1

Người dùng duyệt trong chat 17/12/2026. Nối tiếp [cgv-telegram-config](2026-12-11-cgv-telegram-config-design.md).

## Intent
Xem sơ đồ ghế (đã bán/còn trống) của suất chiếu CGV và gợi ý ghế đẹp ngay trong Telegram. Sơ đồ ghế CGV nằm sau đăng nhập
(trang `booking/tickets/...` chuyển sang trang login), nên cần phiên đăng nhập tài khoản của người dùng.

## Hard rule
**Captcha ở trang đăng nhập do con người gõ.** Không OCR, không gửi ảnh cho API giải captcha, kể cả dịch vụ bên thứ ba hoặc LLM
(khớp nguyên tắc sẵn có của `cinema_booking`: không tự động vượt CAPTCHA).

## Phạm vi giai đoạn 1
- `/cgv login`: Playwright điền email/mật khẩu (`CGV_EMAIL`/`CGV_PASSWORD` trong `.env`, người dùng tự thêm), gửi **ảnh captcha** vào Telegram
  (nút 🔄 Ảnh khác, ❌ Huỷ); tin nhắn thường kế tiếp của người dùng là captcha. Sai captcha → ảnh mới, tối đa 3 lần.
  Thành công → lưu `storage_state` vào `data/cgv_session.json`, đóng trình duyệt.
- `/cgv` thêm dòng 🔐 trạng thái phiên: chưa đăng nhập / còn hiệu lực / hết hạn (kiểm tra bằng GET `/customer/account/`, 302→login = hết hạn).
- `/cgv seatdump [link đặt vé]`: mở trang chọn ghế bằng phiên đã lưu, lưu **thô** HTML sau JS + các phản hồi XHR + ảnh chụp vào `data/cgv_dump/<seq>/`
  (không gửi nội dung lên Telegram), để viết bộ phân tích ghế ở giai đoạn 2. Mặc định lấy suất đầu tiên của rạp wish list.
- Ngoài phạm vi: phân tích ghế, vẽ sơ đồ, gợi ý ghế, `/cgv format` (giai đoạn 2).

## Design
- `cgv_session.py`: đọc `storage_state`, kiểm tra phiên (`check_session`).
- `cgv_login.py`: `LoginFlow` (máy trạng thái, nhận `Driver` giả được), `PlaywrightDriver`, `LoginManager` (thread, hàng đợi trả lời).
  Playwright sync gắn với thread tạo ra nó → mọi thao tác trình duyệt nằm trong một thread worker.
- `cgv_dump.py`: dump trang ghế bằng Playwright (thread riêng, chạy tối đa ~60 giây).
- Hook vào `xeca_telegram_bot.py`: lệnh, nút `cgvlogin:*`, chặn tin nhắn thường làm captcha khi đang chờ, `/cancel`.
- Chromium chạy headed trên Xvfb `:99` (như `cinema_booking`), chỉ khởi động khi đăng nhập/dump rồi đóng (RAM server ~2.4 GB trống).
- Mật khẩu không bao giờ vào log/Telegram; thông báo lỗi được lọc.
