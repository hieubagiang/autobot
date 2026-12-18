"""Persisted CGV login session (Playwright storage_state) and a cheap validity check."""

from __future__ import annotations

import json
import os
from typing import Dict, Optional

import requests

ACCOUNT_URL = "https://www.cgv.vn/default/customer/account/"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")


def cookies_for_requests(path: str) -> Optional[Dict[str, str]]:
    """{name: value} for www.cgv.vn from a storage_state file; None if missing/corrupt."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        cookies = data["cookies"]
        return {c["name"]: c["value"] for c in cookies if "cgv.vn" in c.get("domain", "")}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def check_session(path: str, http=requests, timeout: int = 20) -> str:
    """'none' (no/corrupt file) | 'ok' | 'expired' (CGV redirects to login) | 'error' (network/unknown)."""
    cookies = cookies_for_requests(path)
    if not cookies:
        return "none"
    try:
        resp = http.get(ACCOUNT_URL, cookies=cookies, headers={"User-Agent": UA, "Accept-Language": "vi"},
                        allow_redirects=False, timeout=timeout)
    except Exception:
        return "error"
    if resp.status_code == 200:
        # the WAF's "Request Rejected" page is also HTTP 200 — never count it as a valid session
        return "error" if "Request Rejected" in (resp.text or "") else "ok"
    if resp.status_code in (301, 302, 303, 307) and "login" in (resp.headers.get("Location") or ""):
        return "expired"
    return "error"
