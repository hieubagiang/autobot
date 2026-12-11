# CGV showtime watcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Poll CGV's `ajaxschedule` endpoint and send one Telegram alert when a wish-list cinema (default `Vincom Royal City`) first has showtimes for Avengers: Doomsday on a target date (default 2026-12-21).

**Architecture:** `cgv_client.py` holds pure, network-light logic (fetch with Chrome-like headers, classify response, parse HTML into showtimes, wish-list match). `cgv_watch.py` is the CLI loop (interval, state file, Telegram), modelled on `tqtt_watch.py`. Tests use unittest with trimmed real HTML fixtures.

**Tech Stack:** Python 3 (`from __future__ import annotations`; local is 3.9), `requests`, stdlib `unittest`, `re`. No new dependencies (pytest is not installed).

**Spec:** `docs/superpowers/specs/2026-12-11-cgv-showtime-watch-design.md`

## Global Constraints

- Endpoint: `POST https://www.cgv.vn/default/cinemas/product/ajaxschedule/`, body `id=26029800&dy=YYYYMMDD`
- Required headers: `Content-Type: application/x-www-form-urlencoded; charset=UTF-8`, `X-Requested-With: XMLHttpRequest`, `Origin: https://www.cgv.vn`, `Referer: https://www.cgv.vn/default/avengers-doomsday.html`, Chrome-like `User-Agent`. No cookies.
- Response classes: HTML with `<div class="site sitecgv">` = ok; body < 1000 bytes without cinemas = empty; contains `Request Rejected` = blocked.
- Interval accepts `1m`, `30m`, or plain seconds; default `1m`; minimum 30 seconds; jitter default 10s.
- Wish list: repeatable `--cinema`, case-insensitive substring match, default `Vincom Royal City`.
- Alert once per (date, cinema); persisted in `data/cgv_watch_state.json` (gitignored).
- Telegram via `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` in `.env`; reuse `load_env_file`, `send_telegram_message` from `tqtt_client.py`.

## Review Focus

- Blocked response (`Request Rejected`) must never count as "open" (Tasks 1 and 2).
- Empty/short response means "not open", not an error (Task 1).
- Cinema listed under several formats/rooms is merged, not duplicated (Task 1).
- Restart after an alert must not re-alert (Task 2).
- Invalid interval (`0`, `10s`, `abc`) fails fast with a clear message (Task 2).
- Telegram send failure must not crash the loop nor mark the alert as sent (Task 2).

---

### Task 1: Client — fetch, classify, parse, match

**Files:**
- Create: `cgv_client.py`, `tests/__init__.py`, `tests/test_cgv_client.py`
- Create fixtures: `tests/fixtures/cgv_20261220.html` (trimmed real response containing `CGV Vincom Royal City` GOLDCLASS plus one other cinema), `tests/fixtures/cgv_20261221.html` (trimmed real response without Royal City), `tests/fixtures/cgv_blocked.html` (the 243-byte "Request Rejected" body)

**Interfaces:**
- Produces:
  - `@dataclass Showtime(time: str, room: str, fmt: str, url: str)`
  - `classify_response(body: str) -> str` returning `"ok" | "empty" | "blocked"`
  - `parse_schedule(html: str) -> dict[str, list[Showtime]]` (cinema name stripped → showtimes in page order, merged across formats)
  - `match_wishlist(cinemas: dict[str, list[Showtime]], wishlist: list[str]) -> dict[str, list[Showtime]]`
  - `fetch_schedule(movie_id: str, date: str, session: requests.Session | None = None, timeout: int = 20) -> str`

- [ ] **Step 1: Write failing tests** in `tests/test_cgv_client.py`: `test_classify_blocked` (blocked fixture → `"blocked"`), `test_classify_empty` (`""` and 110-byte string → `"empty"`), `test_classify_ok` (20/12 fixture → `"ok"`), `test_parse_finds_royal_city_goldclass` (20/12: key `"CGV Vincom Royal City"` exists, first showtime `time == "11:50"`, `room == "Rạp GOLDCLASS"`, url ends `/site/054/seq/15514286/dy/20261220`), `test_parse_no_royal_city_on_21` (21/12 parse has no key containing `Royal`), `test_parse_merges_formats` (a cinema present in two format tabs yields one key with all its showtimes), `test_match_wishlist_case_insensitive` (`["vincom royal city"]` matches; `["xyz"]` → `{}`).
- [ ] **Step 2: Run** `python3 -m unittest tests.test_cgv_client -v` → FAIL (module missing).
- [ ] **Step 3: Implement** the Interfaces above in `cgv_client.py`. Parse by scanning HTML tokens in order with one regex: format tab `<dt class="tab">\s*<span>(.*?)</span>` (last seen = current `fmt`), `<h3>(.*?)</h3>` (current cinema), `<h4>(.*?)</h4>` (current room), and `<a href="(…booking/tickets/site/…)">\s*<span>(\d\d:\d\d)</span>`. `fetch_schedule` POSTs with the Global Constraints headers and raises on non-200.
- [ ] **Step 4: Run** the same command → all PASS.
- [ ] **Step 5: Live smoke check** (not a test): `python3 -c "from cgv_client import *; print(list(parse_schedule(fetch_schedule('26029800','20261220')))[:3])"` prints cinema names including Royal City.

### Task 2: Watcher CLI — interval, state, loop, Telegram

**Files:**
- Create: `cgv_watch.py`, `tests/test_cgv_watch.py`
- Modify: `.gitignore` (add `data/cgv_watch_state.json`)

**Interfaces:**
- Consumes: Task 1 functions; `load_env_file`, `send_telegram_message` from `tqtt_client`.
- Produces:
  - `parse_interval(text: str) -> int` (seconds; `"1m"`→60, `"30m"`→1800, `"90"`→90; raises `ValueError` with message containing "interval" if <30 or malformed)
  - `load_state(path: str) -> dict` / `save_state(path: str, state: dict) -> None` (state shape `{"alerted": ["20261221|CGV Vincom Royal City"]}`; missing/corrupt file → `{"alerted": []}`)
  - `format_alert(date: str, cinema: str, showtimes: list[Showtime]) -> str`
  - `check_once(args, state, notify) -> str` — one poll; returns `"alerted" | "none" | "blocked" | "error"`; calls `notify(text)` for new matches only; marks state **only after** `notify` returns without raising.

- [ ] **Step 1: Write failing tests** (inject a fake fetcher via a `fetch=` parameter on `check_once`): `test_parse_interval_presets` (`1m`=60, `30m`=1800, `"45"`=45), `test_parse_interval_rejects` (`"0"`, `"10s"`, `"abc"`, `"10"` raise `ValueError`), `test_alert_once_then_silent` (fixture 20/12 → first call `"alerted"` and notify called once; second call `"none"`, notify count still 1), `test_blocked_is_not_open` (blocked body → `"blocked"`, notify not called), `test_empty_is_none`, `test_restart_does_not_realert` (save state, new `load_state`, same fixture → `"none"`), `test_notify_failure_not_marked` (notify raises → returns `"error"`, state unchanged, next call alerts again), `test_alert_text_has_time_and_link` (text contains `Vincom Royal City`, `11:50`, the booking URL).
- [ ] **Step 2: Run** `python3 -m unittest tests.test_cgv_watch -v` → FAIL.
- [ ] **Step 3: Implement** the above plus `main()` with flags `--movie-id` (`26029800`), `--date` (`20261221`), `--cinema` (append, default `["Vincom Royal City"]`), `--interval` (`1m`), `--jitter` (10), `--once`, `--keep-running`, `--test-telegram` (send a hello message and exit), `--blocked-alert-after` (5), `--state-file` (`data/cgv_watch_state.json`), `--env-file` (`.env`). Loop: `check_once`, count consecutive `blocked`/`error`; at the threshold send one "watcher bị chặn / lỗi" notice then keep going with doubled sleep (cap 10 min); exit when every wish-list name has alerted unless `--keep-running`. Sleep = interval + random(0..jitter). Print timestamped log lines.
- [ ] **Step 4: Run** the tests → all PASS.
- [ ] **Step 5: Live checks:** `python3 cgv_watch.py --once --date 20261220` (should alert or print "đã báo" for Royal City; with `--state-file` pointed at a temp path to avoid polluting real state) and `python3 cgv_watch.py --once` (21/12, expect `none` today).

### Task 3: Deploy notes

**Files:**
- Modify: `README.md` (add a short "CGV watcher" section with the three commands: test, 1m run, 30m run)

- [ ] **Step 1:** Add the section; show `nohup python3 cgv_watch.py --interval 1m > cgv_watch.log 2>&1 &` for the server and the `--interval 30m` variant.
- [ ] **Step 2:** `git diff --stat` shows only the files in this plan.
