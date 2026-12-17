"""`/cgv ...` Telegram commands: change the CGV watcher's config. Network access is injected (Net) for tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from cgv_dump import is_booking_url
from cgv_session import check_session
from cgv_client import (
    NOW_SHOWING_URL,
    classify_response,
    fetch_page,
    fetch_schedule,
    parse_movie_page,
    parse_movie_url,
    match_wishlist,
    parse_now_showing,
    parse_schedule,
)
from cgv_config import (
    CONFIG_FILE,
    SESSION_FILE,
    STATE_FILE,
    STATUS_FILE,
    load_config,
    load_state,
    parse_cgv_date,
    parse_interval,
    read_status,
    scrub,
    update_config,
)

Reply = Tuple[str, Optional[dict]]

HELP = (
    "Cấu hình theo dõi CGV:\n"
    "/cgv — xem cấu hình + lần poll gần nhất\n"
    "/cgv poll 1m|30m|<giây> — chu kỳ poll (tối thiểu 30 giây)\n"
    "/cgv movie — chọn phim từ danh sách đang chiếu\n"
    "/cgv movie <link phim CGV> — chọn phim theo link\n"
    "/cgv date <dd/mm|dd/mm/yyyy> — ngày theo dõi\n"
    "/cgv cinema — danh sách rạp CGV (✅ = đang theo dõi)\n"
    "/cgv cinema add <tên rạp> | /cgv cinema remove <tên rạp>\n"
    "/cgv login — đăng nhập CGV (bot gửi ảnh captcha, bạn gõ lại)\n"
    "/cgv seatdump [link đặt vé] — lưu thô trang chọn ghế để phát triển sơ đồ ghế"
)


@dataclass
class Paths:
    config: str = CONFIG_FILE
    status: str = STATUS_FILE
    state: str = STATE_FILE
    session: str = SESSION_FILE


class Net:
    def movie_page(self, url: str) -> str:
        return fetch_page(url)

    def now_showing(self) -> str:
        return fetch_page(NOW_SHOWING_URL)

    def schedule(self, movie_id: str, day: str) -> str:
        return fetch_schedule(movie_id, day)

    def session_status(self, path: str) -> str:
        return check_session(path)


_TITLES: Dict[str, str] = {}  # movie_id -> title, filled when a list/link is shown (callback_data can't carry titles)


def pretty_date(d: str) -> str:
    return f"{d[6:8]}/{d[4:6]}/{d[0:4]}"


def pretty_interval(seconds: int) -> str:
    return f"{seconds // 60} phút" if seconds % 60 == 0 else f"{seconds} giây"


def known_cinemas(net, movie_id: str, day: str) -> List[str]:
    """Cinemas with showtimes on the target day or the 2 days before (later days open progressively)."""
    names = set()
    base = datetime.strptime(day, "%Y%m%d").date()
    for back in range(3):
        d = (base - timedelta(days=back)).strftime("%Y%m%d")
        try:
            body = net.schedule(movie_id, d)
        except Exception:
            continue
        if classify_response(body) == "ok":
            names.update(parse_schedule(body))
    return sorted(names)


SESSION_LINES = {
    "ok": "✅ còn hiệu lực",
    "expired": "⚠️ hết hạn — gõ /cgv login",
    "none": "chưa đăng nhập — gõ /cgv login",
    "error": "không kiểm tra được (lỗi mạng?)",
}


def resolve_seat_url(arg: str, paths: Paths, net) -> "Tuple[Optional[str], Optional[str]]":
    """(url, None) or (None, error). No arg -> first showtime of a wish-list cinema on the configured date."""
    arg = (arg or "").strip()
    if arg:
        arg = arg.split()[0]
        if not is_booking_url(arg):
            return None, "❌ Link phải dạng https://www.cgv.vn/default/cinemas/booking/tickets/..."
        return arg, None
    cfg = load_config(paths.config)
    try:
        body = net.schedule(cfg["movie_id"], cfg["date"])
    except Exception as e:
        return None, f"❌ Không tải được lịch chiếu: {e}"
    if classify_response(body) != "ok":
        return None, "❌ Chưa có lịch chiếu cho ngày này."
    matched = match_wishlist(parse_schedule(body), cfg["cinemas"])
    for shows in matched.values():
        if shows:
            return shows[0].url, None
    return None, f"❌ Chưa có rạp nào trong wish list ({', '.join(cfg['cinemas'])}) có suất ngày {pretty_date(cfg['date'])}."


def _status(paths: Paths, net) -> Reply:
    cfg = load_config(paths.config)
    st = read_status(paths.status)
    prefix = f"{cfg['movie_id']}|{cfg['date']}|"
    alerted = [a[len(prefix):] for a in load_state(paths.state)["alerted"] if a.startswith(prefix)]
    lines = [
        f"🎬 {cfg['movie_title']} (id {cfg['movie_id']})",
        f"📅 Ngày: {pretty_date(cfg['date'])}",
        f"🏢 Rạp: {', '.join(cfg['cinemas'])}",
        f"⏱ Poll: mỗi {pretty_interval(cfg['interval_s'])}",
        f"🔔 Đã báo: {', '.join(alerted) if alerted else 'chưa'}",
        f"🔐 Phiên CGV: {SESSION_LINES.get(net.session_status(paths.session), SESSION_LINES['error'])}",
    ]
    if st:
        lines.append(f"🕒 Lần poll gần nhất: {st.get('at')} — {st.get('result')}"
                     + (f", {st['cinemas']} rạp có suất" if "cinemas" in st else ""))
    else:
        lines.append("🕒 Chưa có lần poll nào được ghi nhận")
    lines.append("\n" + HELP.split("\n", 1)[1])
    return "\n".join(lines), None


def _movie_button(movie_id: str, title: str) -> dict:
    return {"text": title[:60], "callback_data": f"cgvmovie:{movie_id}"}


def _cmd_movie(arg: str, net) -> Reply:
    if not arg:
        try:
            movies = parse_now_showing(net.now_showing())
        except Exception as e:
            return f"❌ Không tải được danh sách phim: {e}", None
        if not movies:
            return "❌ Không đọc được danh sách phim đang chiếu.", None
        for mid, title in movies:
            _TITLES[mid] = title
        rows = [[_movie_button(mid, title)] for mid, title in movies]
        return "Chọn phim cần theo dõi:", {"inline_keyboard": rows}
    url = parse_movie_url(arg.split()[0])
    if not url:
        return "❌ Link không hợp lệ: cần dạng https://www.cgv.vn/default/<tên-phim>.html", None
    try:
        info = parse_movie_page(net.movie_page(url))
    except Exception as e:
        return f"❌ Không tải được trang phim: {e}", None
    if not info:
        return "❌ Không đọc được mã phim (có thể phim chưa mở đặt vé trên CGV).", None
    mid, title = info
    _TITLES[mid] = title
    return f"Tìm thấy: {title} (id {mid}). Theo dõi phim này?", {"inline_keyboard": [[_movie_button(mid, "✅ Theo dõi " + title)]]}


def select_movie(movie_id: str, paths: Paths, net) -> str:
    title = _TITLES.get(movie_id)
    if not title:
        try:
            title = dict(parse_now_showing(net.now_showing())).get(movie_id)
        except Exception:
            title = None
    title = title or f"Phim {movie_id}"
    cfg = update_config(paths.config, movie_id=movie_id, movie_title=title)
    return (f"✅ Đã chọn phim: {title} (id {movie_id}).\n"
            f"Ngày theo dõi vẫn là {pretty_date(cfg['date'])} — đổi bằng /cgv date nếu cần.")


def _cmd_cinema(arg: str, paths: Paths, net) -> Reply:
    cfg = load_config(paths.config)
    sub, _, name = arg.partition(" ")
    sub, name = sub.lower(), name.strip()
    wish = cfg["cinemas"]

    if sub == "":
        known = known_cinemas(net, cfg["movie_id"], cfg["date"])
        if not known:
            return "Chưa có lịch chiếu nào để liệt kê rạp. Wish list: " + ", ".join(wish), None
        lines = [("✅ " if any(w.lower() in k.lower() for w in wish) else "• ") + k for k in known]
        return (f"Rạp đã có suất (ngày {pretty_date(cfg['date'])} và 2 ngày trước):\n" + "\n".join(lines)
                + "\n\nWish list: " + ", ".join(wish)), None

    if sub == "add" and name:
        known = known_cinemas(net, cfg["movie_id"], cfg["date"])
        matches = [k for k in known if name.lower() in k.lower()]
        if any(w.lower() == name.lower() for w in wish):
            return f"Đã có trong wish list: {name}", None
        note = ""
        if known and not matches:
            words = [w for w in name.lower().split() if len(w) >= 3]
            hints = [k for k in known if any(w in k.lower() for w in words)][:8]
            hint = ("\nGợi ý: " + ", ".join(hints)) if hints else ""
            return f"❌ Không rạp nào khớp \"{name}\" — chưa lưu.{hint}", None
        if not known:
            note = "\n(Chưa có lịch nào để đối chiếu, đã lưu đúng tên bạn gõ.)"
        elif len(matches) > 3:
            note = f"\n⚠️ Khớp {len(matches)} rạp, khá rộng — gõ đủ tên nếu chỉ muốn một rạp."
        elif matches:
            note = "\nKhớp: " + ", ".join(matches)
        update_config(paths.config, cinemas=wish + [name])
        return f"✅ Đã thêm \"{name}\" vào wish list.{note}", None

    if sub == "remove" and name:
        keep = [w for w in wish if w.lower() != name.lower()]
        if len(keep) == len(wish):
            keep = [w for w in wish if name.lower() not in w.lower()]
        if len(keep) == len(wish):
            return f"❌ Không có \"{name}\" trong wish list: {', '.join(wish)}", None
        if not keep:
            return "❌ Wish list không được trống — thêm rạp khác trước khi xoá rạp này.", None
        removed = [w for w in wish if w not in keep]
        update_config(paths.config, cinemas=keep)
        return f"✅ Đã xoá {', '.join(removed)}. Wish list: {', '.join(keep)}", None

    return HELP, None


def handle(rest: str, paths: Paths, net, today: date) -> Reply:
    sub, _, arg = (rest or "").strip().partition(" ")
    sub, arg = sub.lower(), arg.strip()
    if sub == "":
        return _status(paths, net)
    if sub == "poll":
        try:
            seconds = parse_interval(arg)
        except ValueError as e:
            return f"❌ {e}", None
        update_config(paths.config, interval_s=seconds)
        return f"✅ Poll mỗi {pretty_interval(seconds)} (áp dụng ngay).", None
    if sub == "movie":
        return _cmd_movie(arg, net)
    if sub == "date":
        d = parse_cgv_date(arg, today)
        if not d:
            return "❌ Ngày không hợp lệ, dùng dd/mm, dd/mm/yyyy hoặc yyyymmdd.", None
        update_config(paths.config, date=d)
        return f"✅ Theo dõi ngày {pretty_date(d)}.", None
    if sub == "cinema":
        return _cmd_cinema(arg, paths, net)
    return HELP, None
