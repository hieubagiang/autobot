# like-blog-itviec

Auto like bài viết trên [itviec.com](https://itviec.com) sử dụng Selenium + undetected-chromedriver.

## Cài đặt

```bash
pip install -r requirements.txt
```

## Cấu hình

1. Sửa `CHROME_PATH` trong `itviec_google_login.py` trỏ đến `chrome.exe` của bạn
2. Tạo file `accounts.txt` với định dạng:

```
email1@gmail.com|password1
email2@gmail.com|password2
```

## Chạy

```bash
# Dùng file mặc định accounts.txt, 5 workers
python itviec_google_login.py

# Truyền file khác
python itviec_google_login.py accounts_2.txt

# Tuỳ chỉnh số Chrome chạy song song
python itviec_google_login.py accounts_2.txt --workers 3
```

## Tính năng

- ✅ Đăng nhập Google tự động
- ✅ Xử lý onboarding modal (tài khoản mới)
- ✅ Like bài viết, verify trạng thái trước khi tiếp tục
- ✅ Chạy song song nhiều Chrome cùng lúc
- ✅ Đánh dấu `DONE|` vào file accounts sau khi like thành công → retry an toàn
- ✅ Report kết quả cuối session

## CGV watcher (theo dõi mở bán vé CGV)

Báo Telegram khi rạp trong wish list (mặc định `Vincom Royal City`) mở bán vé phim đang theo dõi
(mặc định Avengers: Doomsday, ngày 21/12/2026). Cần `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` trong `.env`.

**Cấu hình ngay trong Telegram** (qua `xeca-bot`, chỉ chat `TELEGRAM_CHAT_ID` dùng được; watcher áp dụng tức thì, không cần restart):

```
/cgv                          xem cấu hình + lần poll gần nhất
/cgv poll 1m | 30m | <giây>   chu kỳ poll (tối thiểu 30 giây)
/cgv movie                    chọn phim từ danh sách đang chiếu (nút bấm)
/cgv movie <link CGV>         chọn phim theo link, vd https://www.cgv.vn/default/avengers-doomsday.html
/cgv date 22/12               ngày theo dõi (dd/mm, dd/mm/yyyy, yyyymmdd)
/cgv cinema                   liệt kê rạp đã có suất (✅ = đang theo dõi)
/cgv cinema add <tên rạp>     thêm rạp (gõ đủ tên; không khớp rạp nào thì bot từ chối + gợi ý)
/cgv cinema remove <tên rạp>
```

**Đăng nhập CGV qua Telegram** (cần để xem sơ đồ ghế; captcha do **bạn** gõ, bot không giải captcha):

```
/cgv login            bot mở Chromium, điền CGV_EMAIL/CGV_PASSWORD (.env trên server), gửi ảnh captcha → bạn gõ ký tự trong ảnh
                      (nút 🔄 Ảnh khác / ❌ Huỷ; sai captcha tối đa 3 lần; /cancel cũng huỷ được)
/cgv                  có thêm dòng 🔐 trạng thái phiên (còn hiệu lực / hết hạn / chưa đăng nhập)
/cgv seatdump [link]  lưu thô trang chọn ghế (HTML sau JS + XHR + ảnh) vào data/cgv_dump/<seq>/ để phát triển sơ đồ ghế
```

Phiên lưu ở `data/cgv_session.json` (chứa cookie đăng nhập — đã gitignore).

Cấu hình lưu ở `data/cgv_watch_config.json` (cờ dòng lệnh chỉ dùng để tạo file lần đầu). Dòng lệnh:

```bash
python3 cgv_watch.py --test-telegram                 # gửi tin thử
python3 cgv_watch.py --once --date 20261220          # test thật, không ghi file: 20/12 đã có Royal City
python3 cgv_watch.py                                 # chạy liên tục (service cgv-watch trên server)
python3 -m unittest discover -s tests -t .           # test (test hook bot cần Python >= 3.10)
```
