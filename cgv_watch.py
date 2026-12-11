"""Watch CGV for Avengers: Doomsday showtimes and notify via Telegram when a wish-list cinema opens.

A cinema only shows up in CGV's schedule once its showtimes for that day are on sale, so the first
time a wish-list cinema appears for --date we send ONE Telegram message with showtimes + booking links.

Usage:
    python cgv_watch.py --once                          # single check of 21/12, print + exit
    python cgv_watch.py                                 # poll every 1 minute until all wish-list cinemas alerted
    python cgv_watch.py --interval 30m                  # poll every 30 minutes
    python cgv_watch.py --cinema "Royal City" --cinema "Landmark 81"
    python cgv_watch.py --once --date 20261220          # test: Royal City already has showtimes on 20/12
    python cgv_watch.py --test-telegram
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime
from typing import Callable, Optional

from cgv_client import classify_response, fetch_schedule, match_wishlist, parse_schedule, Showtime
from tqtt_client import load_env_file, send_telegram_message

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

MIN_INTERVAL = 30
DEFAULT_MOVIE_ID = "26029800"  # Avengers: Doomsday
DEFAULT_DATE = "20261221"
DEFAULT_STATE_FILE = os.path.join("data", "cgv_watch_state.json")


def log(msg: str):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def parse_interval(text: str) -> int:
    """'1m' -> 60, '30m' -> 1800, '90' -> 90 (seconds). Rejects anything under 30 seconds."""
    t = (text or "").strip().lower()
    try:
        seconds = int(t[:-1]) * 60 if t.endswith("m") else int(t)
    except ValueError:
        raise ValueError(f"invalid interval {text!r}: use 1m, 30m or a number of seconds") from None
    if seconds < MIN_INTERVAL:
        raise ValueError(f"interval {text!r} too short: minimum is {MIN_INTERVAL} seconds")
    return seconds


def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        alerted = data.get("alerted")
        if isinstance(alerted, list):
            return {"alerted": [str(a) for a in alerted]}
    except (OSError, ValueError, AttributeError):
        pass
    return {"alerted": []}


def save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _key(date: str, cinema: str) -> str:
    return f"{date}|{cinema}"


def pending_patterns(args, state: dict) -> list:
    """Wish-list entries that have not alerted yet for args.date."""
    prefix = f"{args.date}|"
    done = [a[len(prefix):].lower() for a in state["alerted"] if a.startswith(prefix)]
    return [p for p in args.cinema if not any(p.strip().lower() in name for name in done)]


def _pretty_date(date: str) -> str:
    return f"{date[6:8]}/{date[4:6]}/{date[0:4]}"


def format_alert(date: str, cinema: str, showtimes: "list[Showtime]") -> str:
    lines = [f"🎬 Avengers: Doomsday đã MỞ BÁN tại {cinema} ngày {_pretty_date(date)}!", ""]
    for s in showtimes:
        label = " · ".join(x for x in (s.room, s.fmt) if x)
        lines.append(f"{s.time}  {label}\n{s.url}")
    return "\n".join(lines)


def check_once(
    args,
    state: dict,
    notify: Callable[[str], None],
    fetch: Callable[..., str] = fetch_schedule,
    state_path: Optional[str] = None,
) -> str:
    """One poll. Returns 'alerted' | 'none' | 'blocked' | 'error'. State is marked only after notify succeeds."""
    try:
        body = fetch(args.movie_id, args.date)
    except Exception as e:
        log(f"fetch lỗi: {e}")
        return "error"

    kind = classify_response(body)
    if kind == "blocked":
        log(f"bị WAF chặn hoặc phản hồi lạ ({len(body)} byte)")
        return "blocked"
    if kind == "empty":
        log(f"{_pretty_date(args.date)}: CGV chưa có suất nào")
        return "none"

    cinemas = parse_schedule(body)
    matched = match_wishlist(cinemas, args.cinema)
    new = {name: shows for name, shows in matched.items() if _key(args.date, name) not in state["alerted"]}
    log(f"{_pretty_date(args.date)}: {len(cinemas)} rạp có suất, wish list khớp {len(matched)}, mới {len(new)}")

    alerted = False
    for name, shows in new.items():
        try:
            notify(format_alert(args.date, name, shows))
        except Exception as e:
            log(f"gửi Telegram lỗi: {e}")
            return "error"
        state["alerted"].append(_key(args.date, name))
        if state_path:
            save_state(state_path, state)
        alerted = True
    return "alerted" if alerted else "none"


def make_notify(token: Optional[str], chat_id: Optional[str]) -> Callable[[str], None]:
    if not (token and chat_id):
        log("[WARN] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID chưa cấu hình, chỉ in ra console.")

    def notify(text: str):
        print(text, flush=True)
        if token and chat_id:
            send_telegram_message(token, chat_id, text)

    return notify


def main():
    p = argparse.ArgumentParser(description="Watch CGV showtimes for Avengers: Doomsday and notify via Telegram")
    p.add_argument("--movie-id", default=DEFAULT_MOVIE_ID)
    p.add_argument("--date", default=DEFAULT_DATE, help="YYYYMMDD, mặc định 20261221")
    p.add_argument("--cinema", action="append", help="Tên rạp (khớp một phần, lặp được). Mặc định: Vincom Royal City")
    p.add_argument("--interval", default="1m", help="1m, 30m hoặc số giây (tối thiểu 30). Mặc định 1m")
    p.add_argument("--jitter", type=int, default=10, help="Giây ngẫu nhiên cộng thêm vào interval")
    p.add_argument("--once", action="store_true", help="Kiểm tra 1 lần rồi thoát")
    p.add_argument("--keep-running", action="store_true", help="Không dừng khi mọi rạp wish list đã báo")
    p.add_argument("--test-telegram", action="store_true", help="Gửi tin thử rồi thoát")
    p.add_argument("--blocked-alert-after", type=int, default=5, help="Số lần lỗi liên tiếp trước khi cảnh báo")
    p.add_argument("--state-file", default=DEFAULT_STATE_FILE)
    p.add_argument("--env-file", default=".env")
    args = p.parse_args()
    args.cinema = args.cinema or ["Vincom Royal City"]
    if len(args.date) != 8 or not args.date.isdigit():
        p.error("--date phải có dạng YYYYMMDD")
    try:
        interval = parse_interval(args.interval)
    except ValueError as e:
        p.error(str(e))

    load_env_file(args.env_file)
    notify = make_notify(os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID"))

    if args.test_telegram:
        notify("✅ cgv_watch: tin nhắn thử")
        return

    state = load_state(args.state_file)
    log(f"theo dõi {args.cinema} ngày {_pretty_date(args.date)}, interval {interval}s (+0..{args.jitter}s)")
    fails = 0
    warned = False
    while True:
        result = check_once(args, state, notify, state_path=args.state_file)
        if result in ("blocked", "error"):
            fails += 1
            if fails >= args.blocked_alert_after and not warned:
                try:
                    notify(f"⚠️ cgv_watch lỗi/bị chặn {fails} lần liên tiếp, vẫn đang thử lại.")
                    warned = True
                except Exception as e:
                    log(f"gửi cảnh báo lỗi: {e}")
        else:
            fails, warned = 0, False

        if args.once:
            log(f"kết quả: {result}")
            break
        if not args.keep_running and not pending_patterns(args, state):
            log("mọi rạp wish list đã báo, dừng.")
            break

        sleep_for = interval + random.uniform(0, args.jitter)
        if fails >= args.blocked_alert_after:
            sleep_for = min(sleep_for * 2, max(sleep_for, 600))
        time.sleep(sleep_for)


if __name__ == "__main__":
    main()
