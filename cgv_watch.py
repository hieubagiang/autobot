"""Watch CGV for Avengers: Doomsday showtimes and notify via Telegram when a wish-list cinema opens.

A cinema only shows up in CGV's schedule once its showtimes for that day are on sale, so the first
time a wish-list cinema appears for --date we send ONE Telegram message with showtimes + booking links.

Usage:
    python cgv_watch.py --once                          # single check using the saved config, print + exit
    python cgv_watch.py                                 # poll every 1 minute until all wish-list cinemas alerted
    python cgv_watch.py --interval 30m                  # poll every 30 minutes
    python cgv_watch.py --cinema "Royal City" --cinema "Landmark 81"
    python cgv_watch.py --once --date 20261220          # test: Royal City already has showtimes on 20/12
    python cgv_watch.py --test-telegram
"""

from __future__ import annotations

import argparse
import os
import random
import re
import sys
import time
from datetime import datetime
from typing import Callable, Optional

from argparse import Namespace

from cgv_client import classify_response, fetch_schedule, match_wishlist, parse_schedule, Showtime
from cgv_config import (
    CONFIG_FILE,
    DEFAULTS,
    STATE_FILE,
    STATUS_FILE,
    load_config,
    load_state,
    parse_interval,
    read_status,
    save_config,
    save_state,
    write_status,
)
from tqtt_client import load_env_file, send_telegram_message

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

DEFAULT_STATE_FILE = STATE_FILE


def log(msg: str):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def _key(movie_id: str, date: str, cinema: str) -> str:
    return f"{movie_id}|{date}|{cinema}"


def pending_patterns(args, state: dict) -> list:
    """Wish-list entries that have not alerted yet for args.movie_id on args.date."""
    prefix = f"{args.movie_id}|{args.date}|"
    done = [a[len(prefix):].lower() for a in state["alerted"] if a.startswith(prefix)]
    return [p for p in args.cinema if not any(p.strip().lower() in name for name in done)]


def should_poll(args, state: dict, keep_running: bool) -> bool:
    return keep_running or bool(pending_patterns(args, state))


def effective_args(config_path: str, fallback: dict) -> Namespace:
    """Current settings = config file (re-read every call) over `fallback`."""
    cfg = load_config(config_path, fallback)
    return Namespace(movie_id=cfg["movie_id"], movie_title=cfg["movie_title"], date=cfg["date"],
                     cinema=list(cfg["cinemas"]), interval_s=cfg["interval_s"])


def _mtime(path: str):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def idle_wait(seconds: float, config_path: str, tick: float = 2.0, sleep: Callable[[float], None] = time.sleep) -> bool:
    """Sleep up to `seconds` in short ticks; return True early if the config file changed."""
    before = _mtime(config_path)
    deadline = time.time() + seconds
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            return False
        sleep(min(tick, remaining))
        if _mtime(config_path) != before:
            return True


TELEGRAM_LIMIT = 4000  # Telegram rejects text > 4096 chars with 400 Bad Request


def scrub(text: str) -> str:
    """Hide bot tokens (…/bot<id>:<secret>/…) that requests embeds in exception messages."""
    return re.sub(r"bot\d+:[\w-]+", "bot***", text)


def describe_error(e: Exception) -> str:
    resp = getattr(e, "response", None)
    body = ""
    if resp is not None:
        try:
            body = " | " + resp.text[:200]
        except Exception:
            pass
    return scrub(f"{e}{body}")


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> "list[str]":
    """Split on line boundaries into chunks of at most `limit` chars."""
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # a single over-long line: hard cut
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    parts.append(cur)
    return parts


def _pretty_date(date: str) -> str:
    return f"{date[6:8]}/{date[4:6]}/{date[0:4]}"


def format_alert(date: str, cinema: str, showtimes: "list[Showtime]", title: str = "Avengers: Doomsday") -> str:
    """Showtimes grouped by room/format on one line each, plus the booking link of each group's first showtime
    (one line per showtime with its own link made a 44-showtime cinema exceed Telegram's 4096-char limit)."""
    lines = [f"🎬 {title} đã MỞ BÁN tại {cinema} ngày {_pretty_date(date)}!", ""]
    groups: dict = {}
    for s in showtimes:
        groups.setdefault((s.room, s.fmt), []).append(s)
    for (room, fmt), shows in groups.items():
        label = " · ".join(x for x in (room, fmt) if x) or "Suất chiếu"
        lines.append(f"{label}: {', '.join(s.time for s in shows)}")
        lines.append(shows[0].url)
    return "\n".join(lines)


def check_once(
    args,
    state: dict,
    notify: Callable[[str], None],
    fetch: Callable[..., str] = fetch_schedule,
    state_path: Optional[str] = None,
    status_path: Optional[str] = None,
) -> str:
    """One poll. Returns 'alerted' | 'none' | 'blocked' | 'error'. State is marked only after notify succeeds."""

    def finish(result: str, **extra) -> str:
        if status_path:
            try:
                write_status(status_path, result=result, **extra)
            except OSError as e:
                log(f"không ghi được status: {e}")
        return result

    try:
        body = fetch(args.movie_id, args.date)
    except Exception as e:
        log(f"fetch lỗi: {describe_error(e)}")
        return finish("error", detail=describe_error(e)[:200])

    kind = classify_response(body)
    if kind == "blocked":
        log(f"bị WAF chặn hoặc phản hồi lạ ({len(body)} byte)")
        return finish("blocked")
    if kind == "empty":
        log(f"{_pretty_date(args.date)}: CGV chưa có suất nào")
        return finish("none", cinemas=0)

    cinemas = parse_schedule(body)
    matched = match_wishlist(cinemas, args.cinema)
    new = {name: shows for name, shows in matched.items()
           if _key(args.movie_id, args.date, name) not in state["alerted"]}
    log(f"{_pretty_date(args.date)}: {len(cinemas)} rạp có suất, wish list khớp {len(matched)}, mới {len(new)}")

    title = getattr(args, "movie_title", None) or "Avengers: Doomsday"
    alerted = False
    for name, shows in new.items():
        try:
            notify(format_alert(args.date, name, shows, title))
        except Exception as e:
            log(f"gửi Telegram lỗi: {describe_error(e)}")
            return finish("error", cinemas=len(cinemas), detail="telegram: " + describe_error(e)[:150])
        state["alerted"].append(_key(args.movie_id, args.date, name))
        if state_path:
            save_state(state_path, state)
        alerted = True
    return finish("alerted" if alerted else "none", cinemas=len(cinemas))


def make_notify(token: Optional[str], chat_id: Optional[str]) -> Callable[[str], None]:
    if not (token and chat_id):
        log("[WARN] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID chưa cấu hình, chỉ in ra console.")

    def notify(text: str):
        print(text, flush=True)
        if token and chat_id:
            for chunk in split_message(text):
                send_telegram_message(token, chat_id, chunk)

    return notify


def main():
    p = argparse.ArgumentParser(description="Watch CGV showtimes and notify via Telegram (config: data/cgv_watch_config.json, "
                                            "editable from Telegram with /cgv)")
    p.add_argument("--movie-id", help=f"Mã phim CGV (mặc định {DEFAULTS['movie_id']})")
    p.add_argument("--date", help=f"YYYYMMDD (mặc định {DEFAULTS['date']})")
    p.add_argument("--cinema", action="append", help="Tên rạp (khớp một phần, lặp được). Mặc định: Vincom Royal City")
    p.add_argument("--interval", help="1m, 30m hoặc số giây (tối thiểu 30). Mặc định 1m")
    p.add_argument("--jitter", type=int, default=10, help="Giây ngẫu nhiên cộng thêm vào interval")
    p.add_argument("--once", action="store_true", help="Kiểm tra 1 lần rồi thoát (cờ cấu hình ghi đè file cho lần này, không ghi file)")
    p.add_argument("--keep-running", action="store_true", help="Vẫn poll khi mọi rạp wish list đã báo")
    p.add_argument("--test-telegram", action="store_true", help="Gửi tin thử rồi thoát")
    p.add_argument("--blocked-alert-after", type=int, default=5, help="Số lần lỗi liên tiếp trước khi cảnh báo")
    p.add_argument("--config-file", default=CONFIG_FILE)
    p.add_argument("--status-file", default=STATUS_FILE)
    p.add_argument("--state-file", default=DEFAULT_STATE_FILE)
    p.add_argument("--env-file", default=".env")
    args = p.parse_args()

    cli = {}
    if args.movie_id:
        if not args.movie_id.isdigit():
            p.error("--movie-id phải là số")
        cli["movie_id"] = args.movie_id
        cli["movie_title"] = f"Phim {args.movie_id}"
    if args.date:
        if len(args.date) != 8 or not args.date.isdigit():
            p.error("--date phải có dạng YYYYMMDD")
        cli["date"] = args.date
    if args.cinema:
        cli["cinemas"] = args.cinema
    if args.interval:
        try:
            cli["interval_s"] = parse_interval(args.interval)
        except ValueError as e:
            p.error(str(e))

    load_env_file(args.env_file)
    notify = make_notify(os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID"))
    if args.test_telegram:
        notify("✅ cgv_watch: tin nhắn thử")
        return

    fallback = dict(DEFAULTS, **cli)
    if args.once:
        def current() -> Namespace:  # explicit flags win for a one-off check
            a = effective_args(args.config_file, DEFAULTS)
            for k, v in cli.items():
                setattr(a, {"cinemas": "cinema"}.get(k, k), v)
            return a
    else:
        if not os.path.exists(args.config_file):
            save_config(args.config_file, fallback)
            log(f"tạo {args.config_file} từ tham số dòng lệnh/mặc định")
        elif cli:
            log("[WARN] đã có file cấu hình — bỏ qua cờ cấu hình dòng lệnh; đổi bằng Telegram /cgv")

        def current() -> Namespace:
            return effective_args(args.config_file, fallback)

    state = load_state(args.state_file)
    a = current()
    log(f"bắt đầu: {a.movie_title} | rạp {a.cinema} | ngày {_pretty_date(a.date)} | poll {a.interval_s}s")
    fails = 0
    warned = False
    idle_logged = False
    while True:
        a = current()
        if not args.once and not should_poll(a, state, args.keep_running):
            if not idle_logged:
                log("mọi rạp wish list đã báo — tạm dừng poll, chờ đổi cấu hình (/cgv).")
                idle_logged = True
            idle_wait(30, args.config_file)
            continue
        idle_logged = False

        result = check_once(a, state, notify, state_path=args.state_file, status_path=args.status_file)
        if result in ("blocked", "error"):
            fails += 1
            if fails >= args.blocked_alert_after and not warned:
                try:
                    detail = read_status(args.status_file).get("detail") or result
                    notify(f"⚠️ cgv_watch lỗi/bị chặn {fails} lần liên tiếp ({detail}), vẫn đang thử lại.")
                    warned = True
                except Exception as e:
                    log(f"gửi cảnh báo lỗi: {describe_error(e)}")
        else:
            fails, warned = 0, False

        if args.once:
            log(f"kết quả: {result}")
            break

        sleep_for = a.interval_s + random.uniform(0, args.jitter)
        if fails >= args.blocked_alert_after:
            sleep_for = min(sleep_for * 2, max(sleep_for, 600))
        idle_wait(sleep_for, args.config_file)


if __name__ == "__main__":
    main()
