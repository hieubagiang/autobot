"""CGV (cgv.vn) showtime client: fetch the per-movie schedule, classify the response, parse it.

The ``ajaxschedule`` endpoint returns the nationwide schedule for one movie and one day.
A cinema only appears in the HTML once it has at least one showtime, so "cinema name is present"
means "tickets for that cinema/day are on sale".
"""

from __future__ import annotations

import html as htmllib
import re
from dataclasses import dataclass
from typing import Optional

import requests

SCHEDULE_URL = "https://www.cgv.vn/default/cinemas/product/ajaxschedule/"
MOVIE_PAGE = "https://www.cgv.vn/default/avengers-doomsday.html"
NOW_SHOWING_URL = "https://www.cgv.vn/default/movies/now-showing.html"

# The F5 WAF rejects requests missing Content-Type / Origin / Referer / a browser User-Agent.
HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "X-Requested-With": "XMLHttpRequest",
    "Origin": "https://www.cgv.vn",
    "Referer": MOVIE_PAGE,
    "Accept": "*/*",
    "Accept-Language": "vi,en-US;q=0.9,en;q=0.8",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
}

_TOKEN_RE = re.compile(
    r'<dt class="tab">\s*<span>(?P<fmt>.*?)</span>'
    r"|<h3>(?P<cinema>.*?)</h3>"
    r"|<h4>(?P<room>.*?)</h4>"
    r'|<a href="(?P<url>[^"]*?/booking/tickets/site/[^"]*)">\s*<span>(?P<time>\d{1,2}:\d{2})</span>',
    re.S,
)


@dataclass
class Showtime:
    time: str
    room: str
    fmt: str
    url: str


def classify_response(body: str) -> str:
    """"ok" = has cinemas, "empty" = CGV says no showtimes yet, "blocked" = WAF or anything unrecognised.

    Unrecognised bodies are deliberately "blocked", never "ok": we must not report tickets as open on garbage.
    """
    if "Request Rejected" in body:
        return "blocked"
    if 'class="site sitecgv"' in body:
        return "ok"
    if not body.strip() or "không có suất chiếu" in body:
        return "empty"
    return "blocked"


def parse_schedule(html: str) -> dict[str, list[Showtime]]:
    """cinema name -> showtimes in page order, merged across formats/rooms."""
    cinemas: dict[str, list[Showtime]] = {}
    cinema: Optional[str] = None
    room = ""
    fmt = ""
    for m in _TOKEN_RE.finditer(html):
        if m.group("fmt") is not None:
            fmt = m.group("fmt").strip()  # city tabs come first; the format tab that follows overwrites it
        elif m.group("cinema") is not None:
            cinema = m.group("cinema").strip()
            room = ""
        elif m.group("room") is not None:
            room = m.group("room").strip()
        elif cinema is not None:
            cinemas.setdefault(cinema, []).append(Showtime(m.group("time"), room, fmt, m.group("url")))
    return cinemas


def match_wishlist(cinemas: dict[str, list[Showtime]], wishlist: list[str]) -> dict[str, list[Showtime]]:
    wanted = [w.strip().lower() for w in wishlist if w.strip()]
    return {name: shows for name, shows in cinemas.items() if any(w in name.lower() for w in wanted)}


def fetch_schedule(
    movie_id: str, date: str, session: Optional[requests.Session] = None, timeout: int = 20
) -> str:
    """POST the schedule query (date = YYYYMMDD). Raises on network error or non-200."""
    http = session or requests
    resp = http.post(SCHEDULE_URL, data={"id": movie_id, "dy": date}, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    return resp.text


_MOVIE_URL_RE = re.compile(r"^https://www\.cgv\.vn/default/([a-z0-9][a-z0-9\-]*)\.html(?:[?#]\S*)?$")


def parse_movie_url(text: str) -> Optional[str]:
    """Normalised https://www.cgv.vn/default/<slug>.html, or None (any other host/path is refused)."""
    m = _MOVIE_URL_RE.match((text or "").strip())
    return f"https://www.cgv.vn/default/{m.group(1)}.html" if m else None


def parse_movie_page(page: str) -> "Optional[tuple[str, str]]":
    """(movie_id, title) from a movie page, None if it has no booking button (e.g. not on sale yet)."""
    idm = re.search(r"Quickbooking\('(\d+)'\)", page)
    tm = re.search(r'property="og:title" content="([^"]*)"', page) or re.search(r"<title>(.*?)</title>", page, re.S)
    if not idm or not tm:
        return None
    title = htmllib.unescape(tm.group(1)).split(" | ")[0].strip()
    return (idm.group(1), title) if title else None


def parse_now_showing(page: str) -> "list[tuple[str, str]]":
    """[(movie_id, title)] for list entries that have a booking button."""
    out = []
    for block in page.split('<li class="film-lists')[1:]:
        idm = re.search(r"Quickbooking\('(\d+)'\)", block)
        tm = re.search(r'<h2 class="product-name"><a[^>]*title="([^"]*)"', block)
        if idm and tm:
            out.append((idm.group(1), htmllib.unescape(tm.group(1)).strip()))
    return out


def fetch_page(url: str, session: Optional[requests.Session] = None, timeout: int = 20) -> str:
    """GET a www.cgv.vn page with browser-like headers. Refuses any other host."""
    if not url.startswith("https://www.cgv.vn/"):
        raise ValueError("only https://www.cgv.vn/ pages are fetched")
    headers = {"User-Agent": HEADERS["User-Agent"], "Accept-Language": HEADERS["Accept-Language"],
               "Accept": "text/html,application/xhtml+xml"}
    resp = (session or requests).get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.text
