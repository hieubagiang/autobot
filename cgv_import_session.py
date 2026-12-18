"""Import a CGV login session that the HUMAN created in their own browser (captcha solved by them there).

Why: CGV's bot protection rejects the login POST from the server's automated browser, so the person logs in normally on
their own browser and hands the resulting cookies to the bot. The cookies are read from STDIN (never from argv, so
nothing lands in shell history) and their values are never printed.

Usage (on your Mac; copy the cookie text / "Copy as cURL" first):
    pbpaste | ssh hieuit-cf 'cd /opt/autobot && ./venv/bin/python cgv_import_session.py'
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Dict

from cgv_config import SESSION_FILE
from cgv_session import check_session


def parse_cookie_input(text: str) -> Dict[str, str]:
    """Cookie pairs from a raw `a=1; b=2` string, a `Cookie: ...` header line, or a `curl` command (-b / -H cookie:)."""
    text = re.sub(r"\\\s*\n", " ", (text or "").strip())
    if not text:
        return {}
    cookie_str = None
    m = re.search(r"""(?:^|\s)(?:-b|--cookie)\s+\$?(['"])(.*?)\1""", text, re.S)
    if m:
        cookie_str = m.group(2)
    else:
        m = re.search(r"""-H\s+\$?(['"])\s*cookie:\s*(.*?)\1""", text, re.S | re.I)
        if m:
            cookie_str = m.group(2)
        elif text.lower().startswith("curl"):
            return {}
        else:
            cookie_str = re.sub(r"^\s*cookie:\s*", "", text, flags=re.I)
    out: Dict[str, str] = {}
    for part in cookie_str.replace("\n", " ").split(";"):
        part = part.strip()
        if "=" in part:
            name, value = part.split("=", 1)
            if name.strip():
                out[name.strip()] = value.strip()
    return out


def build_storage_state(cookies: Dict[str, str]) -> dict:
    """Playwright storage_state format (host-only cookies for www.cgv.vn)."""
    return {
        "cookies": [{"name": k, "value": v, "domain": "www.cgv.vn", "path": "/", "expires": -1, "httpOnly": False,
                     "secure": True, "sameSite": "Lax"} for k, v in cookies.items()],
        "origins": [],
    }


def import_cookies(text: str, path: str = SESSION_FILE) -> str:
    cookies = parse_cookie_input(text)
    if not cookies:
        return ("❌ Không tìm thấy cookie trong dữ liệu nhập. Dán giá trị header Cookie, hoặc cả lệnh `curl` "
                "(DevTools → Network → chuột phải một request tới www.cgv.vn → Copy → Copy as cURL).")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(build_storage_state(cookies), f)
    os.chmod(path, 0o600)
    lines = [f"Đã lưu {len(cookies)} cookie vào {path} (không in giá trị)."]
    if "frontend" not in cookies:
        lines.append("⚠️ Không thấy cookie `frontend` — có thể bạn copy từ request chưa đăng nhập hoặc copy thiếu.")
    state = check_session(path)
    lines.append({
        "ok": "✅ Phiên còn hiệu lực — CGV chấp nhận cookie từ IP server này. Gõ /cgv seatdump trong Telegram.",
        "expired": "❌ CGV chuyển về trang đăng nhập: cookie chưa đăng nhập / đã hết hạn, hoặc CGV gắn cookie với IP máy bạn "
                   "nên từ chối khi dùng từ IP server.",
        "error": "⚠️ Không kiểm tra được (lỗi mạng hoặc tường lửa CGV trả 'Request Rejected' cho IP server).",
        "none": "❌ File phiên không đọc được.",
    }.get(state, state))
    return "\n".join(lines)


if __name__ == "__main__":
    if sys.stdin.isatty():
        print(__doc__)
        sys.exit(2)
    print(import_cookies(sys.stdin.read()))
