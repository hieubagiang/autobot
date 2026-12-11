# CGV Telegram config Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (or subagent-driven-development). Steps use checkbox syntax.

**Goal:** Configure the CGV watcher (movie, date, cinemas, poll interval) from Telegram via `/cgv` commands on the existing xeca bot.

**Architecture:** shared JSON config (`cgv_config.py`) written by the bot (`cgv_control.py` + thin hook in `xeca_telegram_bot.py`) and re-read each loop by `cgv_watch.py`.

**Tech Stack:** Python 3.9+ (`from __future__ import annotations`), `requests`, stdlib `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-11-cgv-telegram-config-design.md`

## Global Constraints
- Interval: `1m`, `30m` or seconds, minimum 30. Date accepts `dd/mm`, `dd/mm/yyyy`, `yyyymmdd`.
- Only `https://www.cgv.vn/default/<slug>.html` links are fetched. Config path `data/cgv_watch_config.json`, status `data/cgv_watch_status.json`, both gitignored.
- Alert key: `movie_id|date|cinema`.

## Review Focus
- Corrupt/missing config file never crashes the watcher or bot (Task 1).
- Link to a non-CGV host or non-movie page is rejected without any request (Task 2).
- Unknown cinema name is not saved silently; wish list never becomes empty (Task 2).
- After all wish-list cinemas alerted, the watcher keeps running and resumes on config change (Task 3).
- Unauthorised chat cannot change config (existing bot whitelist; Task 4 smoke).

### Task 1: `cgv_config.py` — config, interval, date
Files: create `cgv_config.py`, `tests/test_cgv_config.py`.
Interfaces — produces: `DEFAULTS: dict`; `parse_interval(text)->int`; `parse_cgv_date(text, today: date)->Optional[str]` (YYYYMMDD, `dd/mm` rolls to next year if already past); `load_config(path, fallback=None)->dict`; `save_config(path, cfg)->None`; `update_config(path, fallback=None, **changes)->dict`; `write_status(path, **fields)`; `read_status(path)->dict`.
- [ ] Tests: defaults when missing/corrupt/invalid field types; save→load round trip; `update_config` keeps other fields; `parse_interval` cases (moved from watcher tests); `parse_cgv_date` (`22/12`, `22/12/2026`, `20261222`, `31/02`→None, past dd/mm rolls year); status round trip.
- [ ] Implement; run `python3 -m unittest tests.test_cgv_config`.

### Task 2: `cgv_client.py` additions + `cgv_control.py`
Files: modify `cgv_client.py`; create `cgv_control.py`, `tests/test_cgv_control.py`, fixtures `tests/fixtures/cgv_now_showing.html`, `tests/fixtures/cgv_movie_page.html` (trimmed real pages).
Interfaces — produces in client: `parse_movie_url(text)->Optional[str]`; `parse_movie_page(html)->Optional[tuple[str,str]]` (id, title); `parse_now_showing(html)->list[tuple[str,str]]` (id, title; only entries with a Quickbooking id); `fetch_page(url)->str`.
In control: `class Net` with `movie_page(url)`, `now_showing()`, `schedule(movie_id,date)` (real impl via client; tests pass fakes); `handle(rest:str, paths:Paths, net:Net, today:date)->Reply` where `Reply=(text:str, markup:Optional[dict])`; `select_movie(movie_id, title, paths)->str`.
- [ ] Tests (fake Net): status text includes title/date/cinemas/interval; `poll 30m` saved, `poll 5` rejected; `movie` returns buttons with `cgvmovie:<id>` callback data; `movie <link>` shows title + confirm button; `movie https://evil.com/x.html` and non-movie pages rejected with zero Net calls; `date 22/12` saved; `cinema` lists known cinemas with ✅ marks; `cinema add Landmark 81` saved when known; unknown name rejected with suggestion; unknown name accepted with note when no schedule exists; `cinema remove` removes; removing last entry refused; callback `select_movie` writes id+title.
- [ ] Implement; run tests.

### Task 3: Watcher re-reads config
Files: modify `cgv_watch.py`, `tests/test_cgv_watch.py`.
- [ ] Tests: alert key includes movie id; `check_once` writes status via `status_path`; helper `idle_wait(seconds, config_path, tick=…)` returns early when config mtime changes (tested with tick=0.01); loop-level helper `effective_args(config_path, base_args)` returns Namespace from config; when all patterns alerted and not `--keep-running`, `should_poll(args,state,keep_running)` is False.
- [ ] Implement: per-loop config reload; first start writes config from CLI args if file absent; idle instead of exiting; keep `--once` semantics.

### Task 4: Bot hook, docs, deploy
Files: modify `xeca_telegram_bot.py` (dispatch `/cgv`, callback `cgvmovie`, help text, `BOT_COMMANDS`), `README.md`, `.gitignore`, add `tests/test_cgv_bot_hook.py`.
- [ ] Test: `Bot.dispatch("/cgv poll 30m")` with patched paths writes config and returns confirmation; callback `cgvmovie:<id>` selects movie.
- [ ] Run all tests; commit; push; on server `git pull`, restart `cgv-watch` and `xeca-bot`; verify logs; do NOT send test Telegram messages without asking.
