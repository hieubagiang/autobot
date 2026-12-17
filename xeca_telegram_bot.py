"""Two-way Telegram control bot for the Xeca automation.

Long-polls Telegram getUpdates and only accepts commands/button-taps from the whitelisted
TELEGRAM_CHAT_ID (.env) — anyone else messaging the bot is ignored. Runs as its own
systemd service (xeca-bot.service), separate from xeca-watch.service (which only ever
*sends* notifications and never calls getUpdates, so the two don't conflict).

Commands (also exposed as the Telegram "/" menu via setMyCommands, and as inline buttons
under each /list item — buttons call the same handlers as the text commands):
  /add <HN-HT|HT-HN> <dd/mm/yyyy|yyyymmdd> [quantity=1]  - add a ticket request
  /setpickup <id> <tên điểm đón...>                       - override pickup point
  /setdropoff <id> <tên điểm trả...>                      - override dropoff point
  /setdeparttime <id> <X> <Y> [thuong|limousine|ca_hai]    - restrict to departures in [X,Y] + bus type
  /list                                                    - list watchlist items (with buttons)
  /remove <id>                                             - remove an item
  /status                                                  - service + live sale-open check
  /book <id>                                               - preview plan, ask to /confirm
  /confirm <code>                                          - confirm the pending /book (real money!)
  /instant <id> on|off [HH:MM] [dd/mm/yyyy]                - keep re-locking a seat until stopped
                                                              (optional HH:MM tightens polling near a known open time;
                                                              add a date if it's more than ~24h ahead)
  /passenger                                               - show the passenger name/phone used for real bookings
  /setpassenger <phone> <tên...>                            - change passenger name/phone
  /start /stop /restart                                    - control xeca-watch.service
  /logs [n]                                                - last n lines of xeca-watch logs
  /cgv [poll|movie|date|cinema ...]                        - configure the CGV showtime watcher (see cgv_control.py)
  /help                                                     - this list

Usage:
    python xeca_telegram_bot.py
"""

import html
import json
import os
import random
import re
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta

import requests

from xeca_client import (
    BUS_TYPE_FILTERS,
    DIRECTIONS,
    get_direction,
    load_env_file,
    resolve_target_time,
    send_telegram_message,
)

BUS_TYPE_LABELS = {
    "thuong": "chỉ xe giường nằm (thường)",
    "limousine": "chỉ Limousine",
    "ca_hai": "cả xe thường lẫn Limousine",
}
from xeca_control import (
    add_ticket_request,
    get_logs,
    get_status,
    instant_lock_loop,
    list_ticket_requests,
    remove_ticket_request,
    run_booking,
    service_control,
)
import cgv_control
import cgv_dump
import cgv_login
from xeca_auto_book import describe_plan, plan_booking
from xeca_state import DEFAULT_STATE_FILE, get_item, get_passenger_info, set_passenger, update_item

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

CONFIRM_TTL_SECONDS = 120
SETTIME_TTL_SECONDS = 120
LONG_POLL_TIMEOUT = 25

BOT_COMMANDS = [
    {"command": "cgv", "description": "Cấu hình theo dõi vé CGV: poll / movie / date / cinema"},
    {"command": "add", "description": "Thêm vé cần theo dõi: <chiều> <ngày> [số lượng]"},
    {"command": "list", "description": "Xem watchlist"},
    {"command": "status", "description": "Trạng thái service + kiểm tra mở bán"},
    {"command": "book", "description": "Xem trước kế hoạch đặt vé (cần /confirm)"},
    {"command": "instant", "description": "Bật/tắt tự động giữ ghế liên tục: <id> on|off [HH:MM] [dd/mm/yyyy]"},
    {"command": "cancel", "description": "Huỷ thao tác đang chờ (đặt giờ / confirm)"},
    {"command": "paid", "description": "Đánh dấu 1 vé đã thanh toán xong: <id>"},
    {"command": "remove", "description": "Xoá 1 vé khỏi watchlist"},
    {"command": "setpickup", "description": "Ghi đè điểm đón"},
    {"command": "setdropoff", "description": "Ghi đè điểm trả"},
    {"command": "setdeparttime", "description": "Giới hạn khung giờ khởi hành + loại xe: <id> <X> <Y> [thuong|limousine|ca_hai]"},
    {"command": "passenger", "description": "Xem thông tin hành khách hiện tại"},
    {"command": "setpassenger", "description": "Đổi tên/SĐT hành khách: <sđt> <tên>"},
    {"command": "logs", "description": "Xem log gần nhất"},
    {"command": "restart", "description": "Khởi động lại service theo dõi"},
    {"command": "tqtt", "description": "Trạng thái đăng ký TQTT (is_open + service)"},
    {"command": "help", "description": "Danh sách lệnh"},
]


def parse_date(text: str) -> int | None:
    """Returns yyyymmdd as an int, or None if `text` isn't 'dd/mm/yyyy'/'yyyymmdd' shaped
    OR isn't an actual calendar date (e.g. '32/13/2026' matches the digit-count shape but
    isn't a real date — validated by round-tripping through datetime.date() rather than
    just checking digit counts)."""
    text = text.strip()
    m = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", text)
    if m:
        d, mo, y = m.groups()
        yyyymmdd_str = f"{y}{mo}{d}"
    elif re.match(r"^\d{8}$", text):
        yyyymmdd_str = text
    else:
        return None

    yyyymmdd = int(yyyymmdd_str)
    try:
        datetime(yyyymmdd // 10000, (yyyymmdd // 100) % 100, yyyymmdd % 100)
    except ValueError:
        return None
    return yyyymmdd


STATUS_LABELS = {
    "pending": "⏳ Đang chờ mở bán",
    "notified": "🎉 Đã mở bán, sẵn sàng /book",
    "pending_payment": "⏳ Đã giữ chỗ — CHỜ THANH TOÁN",
    "instant_holding": "🔒 Đang tự động giữ chỗ (instant)",
    "paid": "✅ ĐÃ THANH TOÁN",
    "cancelled": "🚫 Đã huỷ",
}


def format_item(item: dict, live: dict | None = None) -> str:
    direction = DIRECTIONS.get(item["direction"], {}).get("label", item["direction"])
    status_label = STATUS_LABELS.get(item["status"], item["status"])
    header = f"[{item['id']}] {direction} - {item['depart_date']} - x{item.get('quantity', 1)} - {status_label}"
    if item.get("instant"):
        header += " ⚡"
    if item.get("target_time"):
        header += f" ⏱{format_target_time_display(item['target_time'])}"

    booking = item.get("booking")
    if booking:
        seat_names = ", ".join(booking.get("seat_names") or [])
        lines = [
            header,
            f"Người đặt: {booking.get('cust_name')} ({booking.get('cust_mobile')})",
            f"Giờ đi - đến: {booking.get('start_time')} - {booking.get('end_time')}",
            f"Ghế: {seat_names}",
            f"Giá: {booking.get('price_per_seat'):,}đ/vé x{len(booking.get('seat_names') or [])} = {booking.get('total_price'):,}đ",
            f"Điểm đón: {booking.get('pickup_name')}",
            f"Điểm trả: {booking.get('dropoff_name')}",
        ]
        if item["status"] != "paid":
            lines.append(f"Hạn giữ chỗ: {booking.get('hold_expiry')}")
            if booking.get("payment_url"):
                lines.append(f"Link thanh toán: {booking['payment_url']}")
        return "\n".join(lines)

    line = header
    if item.get("pickup_name"):
        line += f"\n  Đón: {format_priority_names(item['pickup_name'])}"
    if item.get("dropoff_name"):
        line += f"\n  Trả: {format_priority_names(item['dropoff_name'])}"
    if item.get("depart_from") and item.get("depart_to"):
        bus_label = BUS_TYPE_LABELS.get(item.get("bus_type", "ca_hai"), "cả 2 loại")
        line += f"\n  Khởi hành: {item['depart_from']}-{item['depart_to']} ({bus_label})"
    if live:
        if live.get("error"):
            line += f"\n  ⚠️ {live['error']}"
        else:
            icon = "✅ Đã mở bán" if live.get("open") else "🔒 Chưa mở"
            line += f"\n  {icon}: {live.get('reason', '')}"
    return line


def format_priority_names(value) -> str:
    """item['pickup_name']/['dropoff_name'] is an ordered priority list (see
    xeca_auto_book.resolve_points) — a single not-yet-migrated old string is also
    accepted, shown as-is."""
    if isinstance(value, list):
        return " > ".join(value)
    return value


def parse_time_input(value: str) -> str | None:
    """Validates 'HH:MM' or 'HH:MM:SS' (proper 0-23h/0-59m/0-59s range, not just digit
    shape) and returns it unchanged if valid, None otherwise. Shared by /instant's inline
    [HH:MM] arg and the button-driven "reply with a time" flow (see cb_settime)."""
    try:
        fmt = "%H:%M:%S" if value.count(":") == 2 else "%H:%M"
        datetime.strptime(value, fmt)
    except ValueError:
        return None
    return value


def format_target_time_display(value: str) -> str:
    """item['target_time'] is stored as an absolute 'YYYY-MM-DD HH:MM:SS' (see
    xeca_client.resolve_target_time) — shown here as a short 'dd/mm HH:MM' for buttons/
    headers instead of the full timestamp. Falls back to the raw value for any
    not-yet-migrated old bare "HH:MM" entries."""
    try:
        dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value
    return dt.strftime("%d/%m %H:%M")


def item_keyboard(item: dict) -> dict:
    item_id = item["id"]
    instant_btn = (
        {"text": "⚡ Tắt instant", "callback_data": f"instoff:{item_id}"}
        if item.get("instant")
        else {"text": "⚡ Bật instant", "callback_data": f"inston:{item_id}"}
    )
    target_time = item.get("target_time")
    settime_btn = {
        "text": f"⏱ Đổi giờ ({format_target_time_display(target_time)})" if target_time else "⏱ Đặt giờ mở bán",
        "callback_data": f"settime:{item_id}",
    }
    rows = [
        [{"text": "📖 Book", "callback_data": f"book:{item_id}"}, instant_btn, {"text": "🗑 Xoá", "callback_data": f"remove:{item_id}"}],
        [settime_btn],
    ]
    if item.get("status") in ("pending_payment", "instant_holding"):
        rows.append([{"text": "✅ Đã thanh toán", "callback_data": f"paid:{item_id}"}])
    return {"inline_keyboard": rows}


class Bot:
    def __init__(self, token: str, chat_id: str, state_file: str, env_file: str):
        self.token = token
        self.chat_id = str(chat_id)
        self.state_file = state_file
        self.env_file = env_file
        self.api = f"https://api.telegram.org/bot{token}"
        self.pending_confirm = None  # {"item_id", "code", "expires_at"}
        self.pending_time_request = None  # {"item_id", "expires_at"} — see cb_settime/handle_message
        self.instant_threads = {}  # item_id -> {"stop_event": Event, "thread": Thread}
        self.cgv_paths = cgv_control.Paths()
        self.cgv_net = cgv_control.Net()
        self.cgv_dump_fn = cgv_dump.dump_booking_page
        self.cgv_dump_running = False
        # Captcha is typed by the human (hard rule) — see cgv_login.py.
        self.cgv_login = cgv_login.LoginManager(
            self.cgv_login_event, cgv_login.PlaywrightDriver,
            lambda: (os.environ.get("CGV_EMAIL"), os.environ.get("CGV_PASSWORD")), self.cgv_paths.session)

    def send(self, text: str, parse_mode: str | None = None, reply_markup: dict | None = None):
        payload = {"chat_id": self.chat_id, "text": text}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = reply_markup
        resp = requests.post(f"{self.api}/sendMessage", json=payload, timeout=20)
        resp.raise_for_status()
        return resp.json()

    def send_photo(self, png: bytes, caption: str, reply_markup: dict | None = None):
        data = {"chat_id": self.chat_id, "caption": caption}
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)
        resp = requests.post(f"{self.api}/sendPhoto", data=data, files={"photo": ("captcha.png", png, "image/png")},
                             timeout=30)
        resp.raise_for_status()
        return resp.json()

    def cgv_login_event(self, kind: str, **data):
        """Called from the login worker thread; relays progress to the chat."""
        try:
            if kind == "captcha":
                caption = (f"🔐 Captcha CGV (lần {data.get('attempt', 1)}/{cgv_login.MAX_ATTEMPTS})"
                           f"{data.get('note', '')}\nGõ đúng các ký tự trong ảnh rồi gửi cho tôi.")
                markup = {"inline_keyboard": [[{"text": "🔄 Ảnh khác", "callback_data": "cgvlogin:refresh"},
                                               {"text": "❌ Huỷ", "callback_data": "cgvlogin:cancel"}]]}
                self.send_photo(data["png"], caption, markup)
                return
            text = {
                "success": "✅ Đã đăng nhập CGV, phiên đã lưu. Gõ /cgv để xem trạng thái phiên.",
                "failed": f"❌ Đăng nhập thất bại: {data.get('detail', '')}",
                "error": f"❌ Lỗi khi đăng nhập CGV: {data.get('detail', '')}",
                "cancelled": "Đã huỷ đăng nhập CGV.",
                "timeout": "⌛ Quá lâu không có captcha — đã đóng trình duyệt. Gõ /cgv login để thử lại.",
            }.get(kind)
            if text:
                self.send(text)
        except Exception:
            traceback.print_exc()

    def set_commands(self):
        try:
            requests.post(f"{self.api}/setMyCommands", json={"commands": BOT_COMMANDS}, timeout=10)
        except Exception:
            traceback.print_exc()

    def get_updates(self, offset: int | None):
        params = {"timeout": LONG_POLL_TIMEOUT}
        if offset is not None:
            params["offset"] = offset
        resp = requests.get(f"{self.api}/getUpdates", params=params, timeout=LONG_POLL_TIMEOUT + 10)
        resp.raise_for_status()
        return resp.json().get("result", [])

    def resume_instant_items(self):
        for item in list_ticket_requests(self.state_file):
            if item.get("instant"):
                print(f"[BOT] Resuming instant-lock for {item['id']} after restart")
                self.start_instant(item["id"])

    def run(self):
        requests.get(f"{self.api}/deleteWebhook", timeout=10)
        self.set_commands()
        self.resume_instant_items()
        print(f"[BOT] Listening for chat_id={self.chat_id} ...")
        offset = None
        while True:
            try:
                updates = self.get_updates(offset)
            except Exception as e:
                print(f"[BOT] getUpdates error: {e}")
                time.sleep(5)
                continue

            for update in updates:
                offset = update["update_id"] + 1
                try:
                    if "callback_query" in update:
                        self.handle_callback_query(update["callback_query"])
                    elif "message" in update or "edited_message" in update:
                        self.handle_message(update.get("message") or update.get("edited_message"))
                except Exception:
                    traceback.print_exc()

    def handle_message(self, message: dict):
        from_id = str(message.get("from", {}).get("id"))
        text = (message.get("text") or "").strip()
        if not text or from_id != self.chat_id:
            if text:
                print(f"[BOT] Ignoring message from unauthorized chat_id={from_id}")
            return

        # CGV login: while a captcha image is awaiting an answer, the next plain (non-command) message IS the captcha.
        if self.cgv_login.waiting() and not text.startswith("/"):
            self.cgv_login.answer(text)
            self.send("⏳ Đang gửi captcha…")
            return

        # Button-driven "reply with a time" flow (see cb_settime) — a bare non-command
        # reply while a request is pending is read as the HH:MM answer instead of falling
        # through to dispatch(), which would otherwise just show the help text for it.
        # Commands (leading "/") always pass through normally, so /cancel etc. still work.
        if self.pending_time_request and not text.startswith("/"):
            if datetime.now() > self.pending_time_request["expires_at"]:
                self.pending_time_request = None
            else:
                item_id = self.pending_time_request["item_id"]
                reply_parts = text.split()
                target_time = parse_time_input(reply_parts[0]) if reply_parts else None
                if not target_time:
                    self.send("Giờ không hợp lệ, dùng HH:MM (vd 08:00) hoặc \"HH:MM dd/mm/yyyy\", hoặc /cancel để huỷ.")
                    return
                yyyymmdd = None
                if len(reply_parts) >= 2:
                    yyyymmdd = parse_date(reply_parts[1])
                    if yyyymmdd is None:
                        self.send("Ngày không hợp lệ, dùng dd/mm/yyyy hoặc yyyymmdd sau giờ, vd \"08:00 13/08/2026\", hoặc /cancel để huỷ.")
                        return
                self.pending_time_request = None
                try:
                    reply = self.set_instant(item_id, True, target_time=resolve_target_time(target_time, yyyymmdd=yyyymmdd))
                except Exception as e:
                    traceback.print_exc()
                    reply = f"❌ Lỗi: {e}"
                if reply:
                    self.send(reply)
                return

        try:
            reply = self.dispatch(text)
        except Exception as e:
            traceback.print_exc()
            reply = f"❌ Lỗi: {e}"
        if reply:
            try:
                self.send(reply)
            except Exception:
                traceback.print_exc()

    def handle_callback_query(self, cq: dict):
        from_id = str(cq.get("from", {}).get("id"))
        data = cq.get("data", "")
        try:
            requests.post(f"{self.api}/answerCallbackQuery", json={"callback_query_id": cq["id"]}, timeout=10)
        except Exception:
            traceback.print_exc()
        if from_id != self.chat_id:
            print(f"[BOT] Ignoring callback from unauthorized chat_id={from_id}")
            return

        action, _, item_id = data.partition(":")
        try:
            if action == "book":
                reply = self.cmd_book(item_id)
            elif action == "remove":
                reply = self.cmd_remove(item_id)
            elif action == "inston":
                reply = self.set_instant(item_id, True)
            elif action == "instoff":
                reply = self.set_instant(item_id, False)
            elif action == "settime":
                reply = self.cb_settime(item_id)
            elif action == "paid":
                reply = self.cmd_paid(item_id)
            elif action == "cgvlogin":
                if item_id == "refresh":
                    self.cgv_login.refresh()
                    reply = "🔄 Đang lấy ảnh captcha mới…"
                else:
                    self.cgv_login.cancel()
                    reply = ""
            elif action == "cgvmovie":
                reply = cgv_control.select_movie(item_id, self.cgv_paths, self.cgv_net)
            else:
                reply = f"Không hiểu hành động: {data}"
        except Exception as e:
            traceback.print_exc()
            reply = f"❌ Lỗi: {e}"
        if reply:
            self.send(reply)

    def dispatch(self, text: str) -> str:
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        rest = parts[1] if len(parts) > 1 else ""

        handlers = {
            "/add": self.cmd_add,
            "/setpickup": self.cmd_setpickup,
            "/setdropoff": self.cmd_setdropoff,
            "/setdeparttime": self.cmd_setdeparttime,
            "/list": self.cmd_list,
            "/remove": self.cmd_remove,
            "/status": self.cmd_status,
            "/book": self.cmd_book,
            "/confirm": self.cmd_confirm,
            "/instant": self.cmd_instant,
            "/cancel": lambda r: self.cmd_cancel(),
            "/paid": lambda r: self.cmd_paid(r.strip()),
            "/passenger": lambda r: self.cmd_passenger(),
            "/setpassenger": self.cmd_setpassenger,
            "/stop": lambda r: service_control("stop"),
            "/restart": lambda r: service_control("restart"),
            "/logs": self.cmd_logs,
            "/tqtt": lambda r: self.cmd_tqtt(),
            "/cgv": self.cmd_cgv,
            "/help": lambda r: self.cmd_help(),
        }
        if cmd == "/start" and rest.strip() == "":
            return service_control("start")
        handler = handlers.get(cmd)
        if not handler:
            return self.cmd_help()
        return handler(rest)

    def cmd_help(self) -> str:
        return (
            "Lệnh:\n"
            "/add <HN-HT|HT-HN> <dd/mm/yyyy> [số lượng=1]\n"
            "/setpickup <id> <tên điểm đón>\n"
            "/setdropoff <id> <tên điểm trả>\n"
            "/setdeparttime <id> <X> <Y> [thuong|limousine|ca_hai] — chỉ xét chuyến khởi hành trong [X,Y] + loại xe "
            "(mặc định ca_hai — cả xe thường lẫn Limousine), áp dụng cho cả /book và instant, vd "
            "/setdeparttime abc123 20:00 23:59 limousine\n"
            "/list — danh sách vé đang theo dõi (kèm nút bấm)\n"
            "/remove <id>\n"
            "/status — trạng thái service + kiểm tra mở bán trực tiếp\n"
            "/book <id> — xem trước kế hoạch, cần /confirm để đặt thật\n"
            "/confirm <mã> — xác nhận đặt vé thật (có hiệu lực 2 phút)\n"
            "/instant <id> on|off [HH:MM] [dd/mm/yyyy] — tự động giữ ghế liên tục (chưa thanh toán, tự giữ lại khi hết hạn)\n"
            "  Thêm HH:MM (giờ dự kiến mở bán) để tạm KHÔNG poll cho tới gần giờ đó, rồi tự chuyển sang dồn dập, vd /instant <id> on 08:00\n"
            "  Thêm cả ngày nếu còn xa hơn ~24h, vd /instant <id> on 08:00 13/08/2026 (không thì hiểu là lần kế tiếp đồng hồ chỉ giờ đó)\n"
            "  Hoặc bấm nút ⏱ trong /list rồi trả lời bằng giờ, có thể kèm ngày (\"HH:MM [dd/mm/yyyy]\") trong tin nhắn tiếp theo\n"
            "/cancel — huỷ thao tác đang chờ (đặt giờ qua nút, hoặc /confirm)\n"
            "/paid <id> — đánh dấu đã thanh toán xong (dừng auto-relock nếu đang instant)\n"
            "/passenger — xem tên/SĐT hành khách hiện tại\n"
            "/setpassenger <sđt> <tên> — đổi tên/SĐT hành khách dùng khi đặt vé thật\n"
            "/start /stop /restart — điều khiển service theo dõi\n"
            "/logs [n]\n"
            "/tqtt — trạng thái đăng ký TQTT (is_open + service)\n"
            "/cgv — cấu hình theo dõi vé CGV (poll, phim, ngày, rạp); gõ /cgv help để xem chi tiết"
        )

    def cmd_passenger(self) -> str:
        name, phone = get_passenger_info(self.state_file)
        if not name or not phone:
            return "Chưa có thông tin hành khách. Dùng /setpassenger <sđt> <tên> để thiết lập."
        return f"Hành khách hiện tại:\nSĐT: {phone}\nTên: {name}"

    def cmd_setpassenger(self, rest: str) -> str:
        parts = rest.split(maxsplit=1)
        if len(parts) < 2:
            return "Cú pháp: /setpassenger <số điện thoại> <tên>"
        phone, name = parts
        set_passenger(name.strip(), phone.strip(), self.state_file)
        return f"✅ Đã cập nhật hành khách:\nSĐT: {phone.strip()}\nTên: {name.strip()}"

    def cmd_add(self, rest: str) -> str:
        parts = rest.split()
        if len(parts) < 2:
            return "Cú pháp: /add <HN-HT|HT-HN> <dd/mm/yyyy> [số lượng=1]"
        direction_code = parts[0].upper()
        depart_date = parse_date(parts[1])
        if depart_date is None:
            return "Ngày không hợp lệ, dùng dd/mm/yyyy hoặc yyyymmdd."
        quantity = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
        try:
            item = add_ticket_request(direction_code, depart_date, quantity, state_file=self.state_file)
        except ValueError as e:
            return str(e)
        extra = ""
        direction = get_direction(direction_code)
        if not direction.get("default_pickup_name") or not direction.get("default_dropoff_name"):
            extra = f"\n⚠️ Chiều '{direction['label']}' chưa có điểm đón/trả mặc định — dùng /setpickup và /setdropoff trước khi /book."
        return f"✅ Đã thêm watchlist:\n{format_item(item)}{extra}"

    def cmd_setpickup(self, rest: str) -> str:
        parts = rest.split(maxsplit=1)
        if len(parts) < 2:
            return "Cú pháp: /setpickup <id> <tên điểm đón 1>, <tên điểm đón 2>, ... (theo thứ tự ưu tiên)"
        item_id, names_str = parts
        item = get_item(item_id, self.state_file)
        if not item:
            return f"Không tìm thấy id={item_id}"
        names = [n.strip() for n in names_str.split(",") if n.strip()]
        update_item(item_id, path=self.state_file, pickup_name=names)
        return f"✅ Đã set điểm đón ưu tiên cho [{item_id}]: {' > '.join(names)} (thử theo thứ tự, dùng cái đầu tiên có sẵn trên chuyến)"

    def cmd_setdropoff(self, rest: str) -> str:
        parts = rest.split(maxsplit=1)
        if len(parts) < 2:
            return "Cú pháp: /setdropoff <id> <tên điểm trả 1>, <tên điểm trả 2>, ... (theo thứ tự ưu tiên)"
        item_id, names_str = parts
        item = get_item(item_id, self.state_file)
        if not item:
            return f"Không tìm thấy id={item_id}"
        names = [n.strip() for n in names_str.split(",") if n.strip()]
        update_item(item_id, path=self.state_file, dropoff_name=names)
        return f"✅ Đã set điểm trả ưu tiên cho [{item_id}]: {' > '.join(names)} (thử theo thứ tự, dùng cái đầu tiên có sẵn trên chuyến)"

    def cmd_setdeparttime(self, rest: str) -> str:
        parts = rest.split()
        if len(parts) not in (3, 4):
            return "Cú pháp: /setdeparttime <id> <X> <Y> [thuong|limousine|ca_hai] (vd: /setdeparttime abc123 20:00 23:59 limousine)"
        item_id, depart_from, depart_to = parts[0], parts[1], parts[2]
        item = get_item(item_id, self.state_file)
        if not item:
            return f"Không tìm thấy id={item_id}"
        if not parse_time_input(depart_from) or not parse_time_input(depart_to):
            return "Giờ không hợp lệ, dùng định dạng HH:MM hoặc HH:MM:SS cho cả X và Y."
        bus_type = "ca_hai"
        if len(parts) == 4:
            bus_type = parts[3].lower()
            if bus_type not in BUS_TYPE_FILTERS:
                return "Loại xe không hợp lệ, dùng 'thuong', 'limousine' hoặc 'ca_hai' (mặc định nếu bỏ trống)."
        update_item(item_id, path=self.state_file, depart_from=depart_from, depart_to=depart_to, bus_type=bus_type)
        bus_label = BUS_TYPE_LABELS[bus_type]
        return (
            f"✅ [{item_id}] Chỉ xét chuyến khởi hành {depart_from}-{depart_to}, {bus_label}. "
            f"Áp dụng cho cả /book và instant camp — chuyến ngoài khung/loại này bị bỏ qua dù còn chỗ."
        )

    def cmd_list(self, rest: str) -> str:
        items = list_ticket_requests(self.state_file)
        if not items:
            return "Watchlist rỗng. Dùng /add để thêm."
        for item in items:
            self.send(format_item(item), reply_markup=item_keyboard(item))
        return ""

    def cmd_paid(self, item_id: str) -> str:
        if not item_id:
            return "Cú pháp: /paid <id>"
        item = get_item(item_id, self.state_file)
        if not item:
            return f"Không tìm thấy id={item_id}"
        if item["status"] not in ("pending_payment", "instant_holding"):
            return f"[{item_id}] không có giao dịch nào đang chờ thanh toán (status={item['status']})."

        update_item(item_id, path=self.state_file, status="paid", instant=False)
        entry = self.instant_threads.pop(item_id, None)
        if entry:
            entry["stop_event"].set()
        return f"✅ Đã đánh dấu [{item_id}] là đã thanh toán. Chúc bạn thượng lộ bình an!"

    def cmd_remove(self, rest: str) -> str:
        item_id = rest.strip()
        if not item_id:
            return "Cú pháp: /remove <id>"
        entry = self.instant_threads.pop(item_id, None)
        if entry:
            entry["stop_event"].set()
        ok = remove_ticket_request(item_id, self.state_file)
        return f"✅ Đã xoá {item_id}" if ok else f"Không tìm thấy id={item_id}"

    def cmd_status(self, rest: str) -> str:
        status = get_status(self.state_file)
        lines = [f"Service xeca-watch: {status['service_active']}"]
        if not status["items"]:
            lines.append("Watchlist rỗng.")
        for item in status["items"]:
            lines.append(format_item(item, item.get("live")))
        return "\n\n".join(lines)

    def cmd_logs(self, rest: str) -> str:
        n = int(rest.strip()) if rest.strip().isdigit() else 20
        logs = get_logs(n)
        if not logs:
            return "(không có log)"
        self.send(f"<pre>{html.escape(logs[-3500:])}</pre>", parse_mode="HTML")
        return ""

    def cgv_seatdump(self, arg: str) -> str:
        if self.cgv_net.session_status(self.cgv_paths.session) != "ok":
            return "⚠️ Cần phiên CGV còn hiệu lực — gõ /cgv login trước."
        url, err = cgv_control.resolve_seat_url(arg, self.cgv_paths, self.cgv_net)
        if err:
            return err
        if self.cgv_dump_running:
            return "⏳ Đang lưu một trang ghế khác, đợi xong rồi thử lại."
        self.cgv_dump_running = True

        def work():
            try:
                s = self.cgv_dump_fn(url, self.cgv_paths.session, cgv_dump.DUMP_ROOT)
                warn = "\n⚠️ Bị chuyển về trang đăng nhập — phiên có thể đã hết hạn." if s.get("login_redirect") else ""
                self.send(f"✅ Đã lưu trang ghế: {s['dir']}\nHTTP {s['status']} · {s['html_bytes']} byte · "
                          f"{s['xhr']} XHR · 'seat' xuất hiện {s['seat_markers']} lần{warn}")
            except Exception as e:
                traceback.print_exc()
                self.send(f"❌ Lưu trang ghế lỗi: {cgv_control.scrub(str(e))[:300]}")
            finally:
                self.cgv_dump_running = False

        threading.Thread(target=work, name="cgv-dump", daemon=True).start()
        return "⏳ Đang lưu trang ghế (khoảng 30–60 giây)…"

    def cmd_cgv(self, rest: str) -> str:
        sub, _, arg = rest.strip().partition(" ")
        if sub.lower() == "login":
            return self.cgv_login.start()
        if sub.lower() == "seatdump":
            return self.cgv_seatdump(arg)
        text, markup = cgv_control.handle(rest, self.cgv_paths, self.cgv_net, datetime.now().date())
        if markup:
            self.send(text, reply_markup=markup)
            return ""
        return text

    def cmd_tqtt(self) -> str:
        try:
            from tqtt_client import TqttClient
            capacity = TqttClient().get_capacity()
        except Exception as e:
            return f"❌ Lỗi khi gọi API TQTT: {e}"

        from xeca_control import systemctl_is_active
        is_open = capacity.get("is_open")
        icon = "✅ ĐÃ MỞ ĐĂNG KÝ" if is_open else "🔒 Chưa mở"
        return (
            f"{icon}\n"
            f"is_open={is_open} | capacity_valid={capacity.get('capacity_valid')}\n"
            f"tqtt-watch.service: {systemctl_is_active('tqtt-watch.service')}\n"
            f"tqtt-register.service: {systemctl_is_active('tqtt-register.service')}"
        )

    def cmd_book(self, rest: str) -> str:
        item_id = rest.strip()
        item = get_item(item_id, self.state_file)
        if not item:
            return f"Không tìm thấy id={item_id}"

        direction = get_direction(item["direction"])
        try:
            from xeca_client import XecaClient
            client = XecaClient()
            plan = plan_booking(client, item["depart_date"], direction, item.get("quantity", 1),
                                 item.get("pickup_name"), item.get("dropoff_name"),
                                 depart_from=item.get("depart_from"), depart_to=item.get("depart_to"),
                                 bus_type=item.get("bus_type", "ca_hai"))
        except RuntimeError as e:
            return f"Chưa thể đặt: {e}"

        code = f"{random.randint(0, 9999):04d}"
        self.pending_confirm = {
            "item_id": item_id,
            "code": code,
            "expires_at": datetime.now() + timedelta(seconds=CONFIRM_TTL_SECONDS),
        }
        return (
            f"{describe_plan(plan, direction)}\n\n"
            f"⚠️ Đây là ĐẶT VÉ THẬT (tốn tiền thật). "
            f"Gõ /confirm {code} trong {CONFIRM_TTL_SECONDS}s để xác nhận."
        )

    def cmd_confirm(self, rest: str) -> str:
        code = rest.strip()
        if not self.pending_confirm:
            return "Không có yêu cầu /book nào đang chờ xác nhận."
        if datetime.now() > self.pending_confirm["expires_at"]:
            self.pending_confirm = None
            return "Mã xác nhận đã hết hạn. Chạy lại /book <id>."
        if code != self.pending_confirm["code"]:
            return "Mã không đúng."

        item_id = self.pending_confirm["item_id"]
        self.pending_confirm = None
        self.send(f"⏳ Đang đặt vé thật cho {item_id} ...")
        returncode, output = run_booking(item_id, confirm=True, state_file=self.state_file, env_file=self.env_file)
        status = "✅ Xong" if returncode == 0 else "❌ Có lỗi"
        self.send(f"{status} (exit={returncode})\n<pre>{html.escape(output[-3500:])}</pre>", parse_mode="HTML")
        return ""

    def cb_settime(self, item_id: str) -> str:
        item = get_item(item_id, self.state_file)
        if not item:
            return f"Không tìm thấy id={item_id}"
        self.pending_time_request = {
            "item_id": item_id,
            "expires_at": datetime.now() + timedelta(seconds=SETTIME_TTL_SECONDS),
        }
        current = f" (đang đặt: {format_target_time_display(item['target_time'])})" if item.get("target_time") else ""
        return (
            f"🕐 Nhập giờ dự kiến mở bán cho [{item_id}]{current}: HH:MM (vd 08:00) cho hôm nay/gần nhất, "
            f"hoặc thêm ngày \"HH:MM dd/mm/yyyy\" (vd 08:00 13/08/2026) nếu còn xa. "
            f"Có hiệu lực {SETTIME_TTL_SECONDS}s. Gõ /cancel để huỷ."
        )

    def cmd_cancel(self) -> str:
        if self.cgv_login.running():
            self.cgv_login.cancel()
            self.pending_time_request = None
            self.pending_confirm = None
            return "Đã huỷ."
        if not self.pending_time_request and not self.pending_confirm:
            return "Không có thao tác nào đang chờ để huỷ."
        self.pending_time_request = None
        self.pending_confirm = None
        return "Đã huỷ."

    def cmd_instant(self, rest: str) -> str:
        parts = rest.split()
        if len(parts) not in (2, 3, 4) or parts[1].lower() not in ("on", "off"):
            return "Cú pháp: /instant <id> on|off [HH:MM] [dd/mm/yyyy]"
        item_id, action = parts[0], parts[1].lower()
        target_time = None
        if len(parts) >= 3:
            if action != "on":
                return "Chỉ dùng [HH:MM] khi bật (on), vd: /instant <id> on 08:00"
            if not parse_time_input(parts[2]):
                return "Giờ không hợp lệ, dùng định dạng HH:MM hoặc HH:MM:SS (0-23h/0-59p), vd: /instant <id> on 08:00"
            yyyymmdd = None
            if len(parts) == 4:
                yyyymmdd = parse_date(parts[3])
                if yyyymmdd is None:
                    return "Ngày không hợp lệ, dùng dd/mm/yyyy hoặc yyyymmdd, vd: /instant <id> on 08:00 13/08/2026"
            # Resolved to a concrete absolute datetime right now, not stored as the bare
            # "HH:MM" — see xeca_client.resolve_target_time()'s docstring (2026-08-10
            # incident: re-parsing a bare "HH:MM" after a service restart past that time
            # silently rolled the target to tomorrow, abandoning real active seat holds).
            # Passing an explicit date avoids the separate "next occurrence" ambiguity
            # when scheduling more than ~24h ahead of the real date.
            target_time = resolve_target_time(parts[2], yyyymmdd=yyyymmdd)
        return self.set_instant(item_id, action == "on", target_time=target_time)

    def set_instant(self, item_id: str, enable: bool, target_time: str | None = None) -> str:
        item = get_item(item_id, self.state_file)
        if not item:
            return f"Không tìm thấy id={item_id}"

        if enable:
            if item_id in self.instant_threads:
                return f"[instant {item_id}] đã đang bật rồi."
            cust_name, cust_mobile = get_passenger_info(self.state_file)
            if not cust_name or not cust_mobile:
                return "Chưa có thông tin hành khách — dùng /setpassenger <sđt> <tên> trước khi bật instant."
            fields = {"instant": True}
            if target_time:
                fields["target_time"] = target_time
            update_item(item_id, path=self.state_file, **fields)
            extra = f" Sẽ tự poll dồn dập quanh giờ {target_time}." if target_time else ""
            return self.start_instant(item_id) + extra
        else:
            update_item(item_id, path=self.state_file, instant=False)
            entry = self.instant_threads.pop(item_id, None)
            if entry:
                entry["stop_event"].set()
            return f"🛑 Đã tắt instant-book cho [{item_id}]."

    def start_instant(self, item_id: str) -> str:
        stop_event = threading.Event()
        thread = threading.Thread(
            target=instant_lock_loop,
            args=(item_id, stop_event, self.send, self.state_file, self.env_file),
            daemon=True,
        )
        self.instant_threads[item_id] = {"stop_event": stop_event, "thread": thread}
        thread.start()
        return (
            f"⚡ Đã bật instant-book cho [{item_id}]. Sẽ tự giữ ghế liên tục (chưa thanh toán) "
            f"và tự giữ lại khi hết hạn, cho đến khi bạn /instant {item_id} off."
        )


def main():
    load_env_file(".env")
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[ERROR] Thiếu TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID trong .env")
        return

    bot = Bot(token, chat_id, DEFAULT_STATE_FILE, ".env")
    bot.run()


if __name__ == "__main__":
    main()
