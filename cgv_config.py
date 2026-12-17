"""Shared CGV-watcher configuration: written by the Telegram bot, re-read by the watcher every loop."""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from typing import Optional

CONFIG_FILE = os.path.join("data", "cgv_watch_config.json")
STATUS_FILE = os.path.join("data", "cgv_watch_status.json")
STATE_FILE = os.path.join("data", "cgv_watch_state.json")
MIN_INTERVAL = 30
SESSION_FILE = os.path.join("data", "cgv_session.json")
DUMP_DIR = os.path.join("data", "cgv_dump")
LOGIN_DEBUG_PNG = os.path.join("data", "cgv_login_debug.png")
LOGIN_DEBUG_TXT = os.path.join("data", "cgv_login_debug.txt")

DEFAULTS = {
    "movie_id": "26029800",
    "movie_title": "AVENGERS: NGÀY TẬN THẾ 2026",
    "date": "20261221",
    "cinemas": ["Vincom Royal City"],
    "interval_s": 60,
}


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


def parse_cgv_date(text: str, today: date) -> Optional[str]:
    """'22/12' | '22/12/2026' | '20261222' -> 'YYYYMMDD' (None if invalid). A bare dd/mm already past rolls to next year."""
    t = (text or "").strip()
    try:
        if re.fullmatch(r"\d{8}", t):
            d = datetime.strptime(t, "%Y%m%d").date()
        elif re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", t):
            d = datetime.strptime(t, "%d/%m/%Y").date()
        elif re.fullmatch(r"\d{1,2}/\d{1,2}", t):
            d = datetime.strptime(f"{t}/{today.year}", "%d/%m/%Y").date()
            if d < today:
                d = d.replace(year=today.year + 1)
        else:
            return None
    except ValueError:
        return None
    return d.strftime("%Y%m%d")


def _valid(key: str, value) -> bool:
    if key in ("movie_id", "movie_title", "date"):
        ok = isinstance(value, str) and bool(value.strip())
        if key == "movie_id":
            ok = ok and value.isdigit()
        if key == "date":
            ok = ok and bool(re.fullmatch(r"\d{8}", value))
        return ok
    if key == "cinemas":
        return isinstance(value, list) and bool(value) and all(isinstance(c, str) and c.strip() for c in value)
    if key == "interval_s":
        return isinstance(value, int) and not isinstance(value, bool) and value >= MIN_INTERVAL
    return False


def load_config(path: str, fallback: Optional[dict] = None) -> dict:
    """Config merged over `fallback` (default DEFAULTS); invalid/missing fields fall back individually."""
    base = dict(fallback or DEFAULTS)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return base
    if not isinstance(data, dict):
        return base
    for key in DEFAULTS:
        if key in data and _valid(key, data[key]):
            base[key] = data[key]
    return base


def _atomic_write(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def save_config(path: str, cfg: dict) -> None:
    _atomic_write(path, {k: cfg[k] for k in DEFAULTS if k in cfg})


def update_config(path: str, fallback: Optional[dict] = None, **changes) -> dict:
    cfg = load_config(path, fallback)
    cfg.update(changes)
    save_config(path, cfg)
    return cfg


def write_status(path: str, **fields) -> None:
    fields["at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _atomic_write(path, fields)


def read_status(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_state(path: str) -> dict:
    """Alert state {"alerted": ["movie_id|date|cinema", ...]}; missing/corrupt file -> empty."""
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
    _atomic_write(path, state)


def scrub(text: str) -> str:
    """Hide bot tokens (…/bot<id>:<secret>/…) that requests embeds in exception messages."""
    return re.sub(r"bot\d+:[\w-]+", "bot***", text)


def read_env_file(path: str = ".env") -> dict:
    """Fresh KEY=VALUE parse of a .env file (no os.environ side effects). Missing file -> {}."""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                out[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def cgv_credentials(env_file: str = ".env"):
    """(email, password) from the .env file as it is NOW (so edits apply without restarting the bot), falling back to
    the process environment."""
    fresh = read_env_file(env_file)
    return (fresh.get("CGV_EMAIL") or os.environ.get("CGV_EMAIL"),
            fresh.get("CGV_PASSWORD") or os.environ.get("CGV_PASSWORD"))
