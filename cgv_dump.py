"""Save a raw CGV seat-selection page (DOM after JS + XHR responses + screenshot) using the stored login session.

Phase-1 tool: lets the seat-map parser be written against the real structure. Nothing is sent to Telegram."""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Optional

from cgv_config import DUMP_DIR
from cgv_session import UA

DUMP_ROOT = DUMP_DIR

BOOKING_PREFIX = "https://www.cgv.vn/default/cinemas/booking/tickets/"
MAX_BODY = 200_000


def is_booking_url(url: str) -> bool:
    return (url or "").startswith(BOOKING_PREFIX) and " " not in url


def seq_of(url: str) -> str:
    m = re.search(r"/seq/(\d+)", url)
    return m.group(1) if m else re.sub(r"\W+", "_", url[-40:])


def dump_booking_page(url: str, state_path: str, out_root: str, headless: Optional[bool] = None) -> dict:
    """Open `url` with the saved session and write page.html / network.json / xhr_N.txt / screenshot.png under
    out_root/<seq>/. Returns a summary dict. Cookies and request headers are never written."""
    from playwright.sync_api import sync_playwright

    if headless is None:
        headless = not (sys.platform == "linux" and os.path.exists("/tmp/.X11-unix/X99"))
    out = os.path.join(out_root, seq_of(url))
    os.makedirs(out, exist_ok=True)
    captured = []

    with sync_playwright() as pw:
        kwargs = {"headless": headless}
        if not headless:
            kwargs["env"] = {**os.environ, "DISPLAY": ":99"}
        browser = pw.chromium.launch(**kwargs)
        try:
            ctx = browser.new_context(storage_state=state_path, user_agent=UA, locale="vi-VN",
                                      viewport={"width": 1280, "height": 900})
            page = ctx.new_page()

            def on_response(resp):
                try:
                    if resp.request.resource_type in ("xhr", "fetch"):
                        body = resp.text()[:MAX_BODY]
                        captured.append({"url": resp.url, "method": resp.request.method, "status": resp.status,
                                         "content_type": resp.headers.get("content-type", ""), "body": body})
                except Exception:
                    pass

            page.on("response", on_response)
            main = page.goto(url, wait_until="networkidle", timeout=60000)
            page.wait_for_timeout(3000)
            html = page.content()
            final_url = page.url
            with open(os.path.join(out, "page.html"), "w", encoding="utf-8") as f:
                f.write(html)
            try:
                page.screenshot(path=os.path.join(out, "screenshot.png"), full_page=True)
            except Exception:
                pass
        finally:
            browser.close()

    index = []
    for i, c in enumerate(captured):
        name = f"xhr_{i}.txt"
        with open(os.path.join(out, name), "w", encoding="utf-8") as f:
            f.write(c.pop("body"))
        index.append(dict(c, file=name))
    with open(os.path.join(out, "network.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=2)
    return {
        "status": main.status if main else None,
        "final_url": final_url,
        "login_redirect": "/customer/account/login" in final_url,
        "html_bytes": len(html),
        "seat_markers": len(re.findall(r"seat", html, re.I)),
        "xhr": len(index),
        "dir": out,
    }
