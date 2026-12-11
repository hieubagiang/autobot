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

## CGV watcher (Avengers: Doomsday)

Báo Telegram khi rạp trong wish list (mặc định `Vincom Royal City`) mở bán vé ngày 21/12/2026. Cần `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` trong `.env`.

```bash
python3 cgv_watch.py --test-telegram                 # gửi tin thử
python3 cgv_watch.py --once --date 20261220          # test thật: ngày 20/12 đã có Royal City
nohup python3 cgv_watch.py --interval 1m  > cgv_watch.log 2>&1 &   # poll mỗi 1 phút
nohup python3 cgv_watch.py --interval 30m > cgv_watch.log 2>&1 &   # poll mỗi 30 phút
python3 cgv_watch.py --cinema "Royal City" --cinema "Landmark 81"  # thêm rạp vào wish list
python3 -m unittest discover -s tests -t .           # chạy test
```
