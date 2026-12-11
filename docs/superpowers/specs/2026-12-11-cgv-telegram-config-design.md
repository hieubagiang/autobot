# CGV watcher — cấu hình qua Telegram (design, short)

Mở rộng [cgv-showtime-watch](2026-12-11-cgv-showtime-watch-design.md). Người dùng duyệt thiết kế trong chat 11/12/2026.

## Intent
Đổi phim, ngày, rạp (wish list) và chu kỳ poll ngay trong Telegram; watcher áp dụng ngay, không sửa file/restart.

## Approaches
1. **Thêm nhóm lệnh `/cgv` vào `xeca-bot` hiện có — ĐƯỢC CHỌN.** `xeca-bot` đã long-poll `getUpdates` trên `TELEGRAM_BOT_TOKEN`; hai tiến trình không thể cùng nhận lệnh trên một token. Có tiền lệ (`/tqtt`). Không cần bot mới.
2. Bot riêng với token mới (như `cinema_booking`, `crypto_signals`): tách bạch nhưng phải tạo bot ở BotFather, thêm một service.
3. Watcher tự `getUpdates`: xung đột 409 với xeca-bot. Loại.

## Design
- `cgv_config.py`: cấu hình dùng chung giữa bot và watcher, file `data/cgv_watch_config.json`
  `{movie_id, movie_title, date, cinemas[], interval_s}`; ghi atomic; thiếu/hỏng → dùng giá trị mặc định/CLI.
  Chứa `parse_interval`, `parse_cgv_date`.
- `cgv_control.py`: xử lý lệnh `/cgv ...` thành (text, nút bấm), mạng được tiêm vào để test.
- Lệnh: `/cgv` (xem cấu hình + lần poll gần nhất), `/cgv poll 1m|30m|<giây>`, `/cgv movie` (nút chọn từ danh sách đang chiếu),
  `/cgv movie <link CGV>` (đọc trang phim, hiện tên + nút xác nhận), `/cgv date <dd/mm[/yyyy]|yyyymmdd>`,
  `/cgv cinema` (liệt kê rạp CGV đã biết, đánh dấu wish list), `/cgv cinema add|remove <tên>`.
- `cinema add` kiểm tra tên với các rạp xuất hiện trong lịch của ngày theo dõi và 2 ngày trước đó; không khớp rạp nào → từ chối kèm gợi ý
  (chưa có lịch để đối chiếu → vẫn lưu, có ghi chú). Wish list không được trống.
- Watcher đọc lại cấu hình mỗi vòng; lúc chờ ngủ từng nhịp ngắn và dậy ngay khi file cấu hình đổi (đổi 30m→1m có hiệu lực tức thì).
  Ghi `data/cgv_watch_status.json` (lần poll gần nhất, kết quả, số rạp) cho `/cgv`.
- Khoá "đã báo" gồm `movie_id|date|cinema` nên đổi phim/ngày tự báo lại được, đổi về không báo lặp.
- Khi mọi rạp wish list đã báo, watcher **không thoát** nữa: dừng poll CGV, chờ cấu hình đổi (để còn đổi phim sau này).
- Chỉ nhận lệnh từ `TELEGRAM_CHAT_ID` (cơ chế sẵn có của bot). Chỉ fetch trang trên `www.cgv.vn` khi nhận link.

## Non-goals
Theo dõi nhiều phim cùng lúc; tự đặt vé; bot Telegram riêng.
