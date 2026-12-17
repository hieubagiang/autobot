"""CGV login driven from Telegram. The captcha image is sent to the user, who types it back.

HARD RULE: the captcha is solved by a human only — no OCR, no solver API, no LLM.

Structure: LoginFlow is a thread-free state machine over a Driver (fakeable in tests); LoginManager runs one flow in a
worker thread (Playwright's sync API is bound to the thread that created it, so every browser call stays in that thread).
"""

from __future__ import annotations

import os
import queue
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

from cgv_config import LOGIN_DEBUG_PNG, LOGIN_DEBUG_TXT, SESSION_FILE, scrub
from cgv_session import UA

LOGIN_URL = "https://www.cgv.vn/default/customer/account/login/"
MAX_ATTEMPTS = 3
TERMINAL = {"success", "failed", "error", "cancelled", "timeout"}
_CAPTCHA_WORDS = ("captcha", "ký tự", "mã xác", "mã bảo mật", "hình ảnh")  # "Sai mã bảo mật." observed live
_ERROR_SELECTORS = ["#correct", ".error-msg", ".messages", ".validation-advice", ".captcha-error", ".mage-error",
                    ".validation-failed", ".error", ".alert", ".message", "[class*=\"error\"]", "[class*=\"alert\"]"]


@dataclass
class LoginResult:
    status: str  # "ok" | "bad_captcha" | "failed"
    detail: str = ""
    png: Optional[bytes] = None


def classify_error(text: str) -> str:
    """CGV's on-page error text -> "bad_captcha" (retry with a fresh image) or "failed" (credentials etc.)."""
    low = (text or "").lower()
    return "bad_captcha" if any(w in low for w in _CAPTCHA_WORDS) else "failed"


def _clean(text: str, secrets: Tuple[str, ...]) -> str:
    text = scrub(text or "")
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


class LoginFlow:
    def __init__(self, driver_factory: Callable, email: str, password: str, emit: Callable, answers: "queue.Queue",
                 state_path: str, max_attempts: int = MAX_ATTEMPTS, idle_timeout: float = 300):
        self.driver_factory, self.email, self.password = driver_factory, email, password
        self.emit, self.answers, self.state_path = emit, answers, state_path
        self.max_attempts, self.idle_timeout = max_attempts, idle_timeout

    def run(self) -> None:
        driver = None
        try:
            driver = self.driver_factory()
            png = driver.open_login(self.email, self.password)
            attempt, failures = 1, 0
            self.emit("captcha", png=png, attempt=attempt, note="")
            while True:
                try:
                    cmd = self.answers.get(timeout=self.idle_timeout)
                except queue.Empty:
                    self.emit("timeout")
                    return
                if cmd[0] == "cancel":
                    self.emit("cancelled")
                    return
                if cmd[0] == "refresh":
                    self.emit("captcha", png=driver.refresh_captcha(), attempt=attempt, note="")
                    continue
                result = driver.submit(cmd[1])
                if result.status == "ok":
                    driver.save_state(self.state_path)
                    self.emit("success")
                    return
                if result.status == "bad_captcha":
                    failures += 1
                    if failures >= self.max_attempts:
                        self.emit("failed", detail=f"Sai captcha {failures} lần, dừng. Gõ /cgv login để thử lại.")
                        return
                    attempt += 1
                    self.emit("captcha", png=result.png or driver.refresh_captcha(), attempt=attempt,
                              note=" — captcha vừa rồi sai, thử ảnh mới")
                    continue
                self.emit("failed", detail=_clean(result.detail, (self.password, self.email)))
                return
        except Exception as e:  # noqa: BLE001 - surface every failure to the chat, never crash the bot
            self.emit("error", detail=_clean(f"{type(e).__name__}: {e}", (self.password,)))
        finally:
            if driver is not None:
                try:
                    driver.close()
                except Exception:
                    pass


class LoginManager:
    """Owns at most one LoginFlow thread. emit(kind, **data) is called from the worker thread."""

    def __init__(self, emit: Callable, driver_factory: Callable, creds: Callable, state_path: str = SESSION_FILE,
                 idle_timeout: float = 300):
        self._user_emit, self._factory, self._creds = emit, driver_factory, creds
        self._state_path, self._idle_timeout = state_path, idle_timeout
        self._thread: Optional[threading.Thread] = None
        self._answers: "queue.Queue" = queue.Queue()
        self._awaiting = False
        self._lock = threading.Lock()

    def _emit(self, kind: str, **data) -> None:
        if kind == "captcha":
            self._awaiting = True
        elif kind in TERMINAL:
            self._awaiting = False
        self._user_emit(kind, **data)

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def waiting(self) -> bool:
        return self.running() and self._awaiting

    def start(self) -> str:
        with self._lock:
            if self.running():
                return "⏳ Đang có một phiên đăng nhập CGV — gõ captcha trong ảnh, hoặc /cancel để huỷ."
            email, password = self._creds()
            if not email or not password:
                return ("❌ Thiếu CGV_EMAIL / CGV_PASSWORD trong .env trên server. "
                        "Thêm hai dòng đó (bạn tự sửa file), rồi gõ /cgv login lại.")
            self._answers = queue.Queue()
            self._awaiting = False
            flow = LoginFlow(self._factory, email, password, self._emit, self._answers, self._state_path,
                             idle_timeout=self._idle_timeout)
            self._thread = threading.Thread(target=flow.run, name="cgv-login", daemon=True)
            self._thread.start()
            return "🔐 Đang mở trang đăng nhập CGV, ảnh captcha sẽ gửi ngay…"

    def answer(self, text: str) -> None:
        self._awaiting = False
        self._answers.put(("answer", text.strip()))

    def refresh(self) -> None:
        self._answers.put(("refresh",))

    def cancel(self) -> None:
        self._answers.put(("cancel",))

    def join(self, timeout: Optional[float] = None) -> None:
        if self._thread:
            self._thread.join(timeout)


class PlaywrightDriver:
    """Real browser. Headed on the server's Xvfb :99 when present (like cinema_booking), headless elsewhere."""

    def __init__(self, headless: Optional[bool] = None):
        if headless is None:
            headless = not (sys.platform == "linux" and os.path.exists("/tmp/.X11-unix/X99"))
        self.headless = headless
        self._pw = self._browser = self._ctx = self._page = None
        self._email = self._password = ""

    # -- helpers ---------------------------------------------------------------------------------
    def _captcha_png(self) -> bytes:
        img = self._page.locator("form#cgv-login-form img.captcha-img")
        if img.count() == 0:
            img = self._page.locator("img.captcha-img").first
        img.wait_for(state="visible", timeout=15000)
        return img.screenshot()

    def _error_text(self) -> str:
        texts = []
        for sel in _ERROR_SELECTORS:
            for el in self._page.locator(sel).all():
                try:
                    t = (el.inner_text(timeout=500) or "").strip()
                except Exception:
                    continue
                if t:
                    texts.append(t)
        return " | ".join(dict.fromkeys(texts))[:300]

    def _logged_in(self) -> bool:
        p = self._page
        if p.locator('a[href*="customer/account/logout"]').count() > 0:
            return True
        return "/customer/account/login" not in p.url and p.locator("#cgv-login-form").count() == 0

    # -- Driver API ------------------------------------------------------------------------------
    def open_login(self, email: str, password: str) -> bytes:
        from playwright.sync_api import sync_playwright

        self._email, self._password = email, password
        self._pw = sync_playwright().start()
        kwargs = {"headless": self.headless}
        if not self.headless:
            kwargs["env"] = {**os.environ, "DISPLAY": ":99"}
        self._browser = self._pw.chromium.launch(**kwargs)
        self._ctx = self._browser.new_context(user_agent=UA, locale="vi-VN", viewport={"width": 1280, "height": 900})
        self._page = self._ctx.new_page()
        self._posts = []
        self._waf_rejected = None
        self._page.on("response", self._on_response)
        self._page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
        self._fill_credentials()
        return self._captcha_png()

    def _on_response(self, resp) -> None:
        """Remember responses to POSTs (e.g. the login call) for diagnostics. Request bodies are never stored."""
        try:
            if resp.request.method == "POST" and "cgv.vn" in resp.url:
                body = resp.text()[:1500]
                self._posts.append((resp.url, resp.status, resp.headers.get("content-type", ""), body))
                if "Request Rejected" in body:
                    self._waf_rejected = re.search(r"support ID is: <?(\d+)", body).group(1) if re.search(
                        r"support ID is: <?(\d+)", body) else "?"
        except Exception:
            pass

    def write_debug(self) -> None:
        """Screenshot + text dump when the outcome of a login attempt could not be classified."""
        p = self._page
        os.makedirs(os.path.dirname(LOGIN_DEBUG_PNG) or ".", exist_ok=True)
        try:
            p.screenshot(path=LOGIN_DEBUG_PNG)
        except Exception:
            pass
        parts = [f"url: {p.url}"]
        for sel in ("#correct", "#cgv-login-form"):
            try:
                html = p.locator(sel).first.evaluate("e => e.outerHTML")
                # never keep field values (email/password) in the dump
                html = re.sub(r'value="[^"]*"', 'value="***"', html)
                parts.append(f"--- {sel} outerHTML ---\n{html[:2500]}")
            except Exception as e:
                parts.append(f"--- {sel}: {type(e).__name__}")
        try:
            parts.append("--- body text (first 800) ---\n" + p.locator("body").inner_text(timeout=2000)[:800])
        except Exception:
            pass
        for url, status, ctype, body in getattr(self, "_posts", [])[-5:]:
            parts.append(f"--- POST response {status} {ctype} {url} ---\n{body}")
        text = scrub("\n".join(parts))
        for s in (self._email, self._password):
            if s:
                text = text.replace(s, "***")
        with open(LOGIN_DEBUG_TXT, "w", encoding="utf-8") as f:
            f.write(text)

    def _fill_credentials(self) -> None:
        p = self._page
        if not p.input_value('input[name="login[username]"]'):
            p.fill('input[name="login[username]"]', self._email)
        if not p.input_value('input[name="login[password]"]'):
            p.fill('input[name="login[password]"]', self._password)

    def refresh_captcha(self) -> bytes:
        p = self._page
        old = p.locator("img.captcha-img").first.get_attribute("src")
        p.locator("#captcha-reload").first.click()
        try:
            p.wait_for_function("old => document.querySelector('img.captcha-img').getAttribute('src') !== old",
                                arg=old, timeout=8000)
        except Exception:
            pass
        return self._captcha_png()

    def submit(self, text: str) -> LoginResult:
        p = self._page
        self._fill_credentials()
        p.fill('input[name="captcha[user_login]"]', text)
        self._waf_rejected = None
        p.click("#cgv-btnlogin")
        deadline = time.time() + 20
        while time.time() < deadline:
            time.sleep(0.7)
            if self._waf_rejected:
                try:
                    self.write_debug()
                except Exception:
                    pass
                return LoginResult("failed", detail=f"CGV chặn yêu cầu đăng nhập (tường lửa 'Request Rejected', mã {self._waf_rejected}). "
                                                    "Không phải do sai captcha hay mật khẩu.")
            try:
                if self._logged_in():
                    return LoginResult("ok")
                err = self._error_text()
                if err:
                    if classify_error(err) == "bad_captcha":
                        return LoginResult("bad_captcha", detail=err, png=self._captcha_png())
                    return LoginResult("failed", detail=err)
            except Exception:
                continue  # page navigating
        try:
            self.write_debug()
        except Exception:
            pass
        return LoginResult("failed", detail=f"Không nhận được kết quả đăng nhập (chẩn đoán trên server: {LOGIN_DEBUG_PNG}, "
                                            f"{LOGIN_DEBUG_TXT}).")

    def save_state(self, path: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._ctx.storage_state(path=path)
        os.chmod(path, 0o600)

    def close(self) -> None:
        for obj, meth in ((self._browser, "close"), (self._pw, "stop")):
            try:
                if obj:
                    getattr(obj, meth)()
            except Exception:
                pass


def smoke(png_path: str, bad_submit: bool, debug_dump: bool = False, wait: float = 0) -> None:
    """Server smoke test with a dummy account: open the page, save the captcha image, optionally submit a deliberately
    wrong captcha to observe the error markup. Never uses real credentials and never solves the captcha."""
    d = PlaywrightDriver()
    try:
        png = d.open_login("smoke-test@example.invalid", "not-a-real-password")
        with open(png_path, "wb") as f:
            f.write(png)
        print(f"captcha image: {len(png)} bytes -> {png_path} (headless={d.headless})")
        if bad_submit:
            if wait:
                print(f"waiting {wait}s before submit (simulating a human typing)…")
                time.sleep(wait)
            r = d.submit("0000")
            print("bad submit ->", r.status, "|", r.detail[:200], "| new png:", bool(r.png))
        if debug_dump:
            d.write_debug()
            print("debug files written:", LOGIN_DEBUG_PNG, LOGIN_DEBUG_TXT)
    finally:
        d.close()


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", metavar="PNG_PATH")
    ap.add_argument("--bad-submit", action="store_true")
    ap.add_argument("--debug-dump", action="store_true")
    ap.add_argument("--wait", type=float, default=0)
    a = ap.parse_args()
    if a.smoke:
        smoke(a.smoke, a.bad_submit, a.debug_dump, a.wait)
