# CGV login (phase 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox syntax.

**Goal:** Telegram-driven CGV login (human-typed captcha), persisted session, raw seat-page dump.
**Architecture:** `LoginFlow` state machine over an injectable `Driver`; worker thread owns Playwright; bot relays events (photo/text) and routes replies.
**Tech Stack:** Python 3.9+/3.12 server, Playwright sync API (installed on server), unittest.
**Spec:** `docs/superpowers/specs/2026-12-17-cgv-login-seatmap-design.md`

## Global Constraints
- Captcha is typed by the human. No OCR / solver APIs.
- Session file `data/cgv_session.json`, dumps in `data/cgv_dump/`, debug `data/cgv_login_debug.png` — all gitignored.
- Never log or send `CGV_PASSWORD`.

## Review Focus
- Wrong captcha 3× stops with a clear message; Cancel/timeout closes the browser (Task 1).
- Missing `CGV_EMAIL`/`CGV_PASSWORD` is refused before any browser starts (Task 1).
- Second `/cgv login` while one is running does not start another browser (Task 1).
- Plain text is treated as captcha only while a login is awaiting one; commands always pass through (Task 3).
- `seatdump` accepts only `https://www.cgv.vn/default/cinemas/booking/tickets/` links (Task 2).
- Expired/missing session is reported, not crashed on (Task 2).

### Task 1: `cgv_login.py` + `cgv_session.py`
Tests (`tests/test_cgv_login.py`, fake Driver, answers pre-queued): success saves state + emits success; bad captcha twice then ok; 3 bad → failed; refresh emits new captcha; cancel; idle timeout; driver exception → error event with scrubbed text; manager refuses without creds; manager refuses second start; `check_session` 200→ok, 302→expired, no file→none.
Implement: `LoginResult`, `LoginFlow.run()`, `LoginManager.{start,waiting,answer,refresh,cancel}`, `PlaywrightDriver`, `cgv_session.{session_exists,cookies_for_requests,check_session}`.

### Task 2: `cgv_dump.py` + control hook
Tests: URL validation; default URL picks first showtime of the wish-list cinema; summary text for fake dump result.
Implement: `dump_booking_page(url, state_path, out_dir) -> dict`, `is_booking_url`, `default_seat_url(net, cfg)`, session line in `/cgv` status.

### Task 3: Bot hook, gitignore, README, deploy
Tests (py3.12): `/cgv login` without creds; text routed as captcha only while waiting; `cgvlogin:cancel` callback; `/cancel` cancels login.
Then: server smoke (open login page, capture captcha, one deliberate bad submit with a dummy account to learn the error markup), deploy, report.
