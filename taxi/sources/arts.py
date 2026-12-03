"""Keyless event feeds for big Sydney venues: Sydney Opera House (list pages + one detail page per event) and
ICC Sydney / TikTok Entertainment Centre (the ICC what's-on list). Same item contract as taxi.sources.events."""
import logging
import re
from datetime import date, datetime, time as dtime, timezone
from html import unescape
from urllib.parse import urlsplit

from taxi.model import SYD
from taxi.net import SourceError, clean
from taxi.sources.events import _ld_events, _text, _window

OH = "https://www.sydneyoperahouse.com"
OH_MAX_PAGES = 15  # the list is not date-ordered (long runs sit on later pages), so every page up to the cap is read
OH_MAX_DETAILS = 20
OH_ROOMS = {"Concert Hall": "Sydney Opera House", "Joan Sutherland Theatre": "Sydney Opera House",
            "Forecourt": "Sydney Opera House Forecourt"}  # exact card text: "Joan Sutherland Theatre Northern Foyer" is a foyer
# card category (some cards have none) or the first path segment of the event link -> short genre
OH_GENRE = {"Contemporary Music": "Concert", "Classical Music": "Concert", "Musical Theatre": "Theatre", "Kids & Families": "Kids and family",
            "on-the-steps": "Concert", "contemporary-music": "Concert", "classical-music": "Concert",
            "sydney-symphony-orchestra": "Concert", "sydney-philharmonia-choirs": "Concert"}
ICC = "https://iccsydney.com.au/whats-on/"
ICC_VENUES = {"iccsydney.com.au": "ICC Sydney", "tiktokentcent.com": "TikTok Entertainment Centre"}
ICC_INFO = {"concerts-theatre": "Concert / Theatre", "theatre-arts": "Theatre", "conventions-conferences": "Conference",
            "exhibitions": "Expo", "kids-family": "Kids and family", "sports": "Sport", "dance": "Dance", "awards": "Awards"}
MAX_EXHIBITION_DAYS = 14
# a RELOCATED card never says where the show moved, so it cannot be placed
DEAD_WORDS = ("cancelled", "canceled", "postponed", "relocated")
log = logging.getLogger(__name__)

_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_PART = re.compile(r"(\d{1,2})(?:\s+([A-Za-z]{3,9}))?(?:\s+(\d{4}))?")
_TIME = re.compile(r"(\d{1,2})(?:[:.](\d\d))?\s*([ap])\.?m", re.I)
_COMMENT = re.compile(r"(?s)<!--.*?-->")
_OH_CARD = re.compile(r'(?s)class="card card--[^"]*"[^>]*>(.*?)<div class="card__image">')
_OH_ROW = re.compile(r'(?s)<tr class="performance[^"]*">(.*?)</tr>')
_OH_CELL = re.compile(r'(?s)<td class="performance__cell">(.*?)</td>')
_ARTICLE = re.compile(r"(?is)<article\b([^>]*type-events[^>]*)>(.*?)</article>")
_STATUS = re.compile(r"\s*\|\s*(cancelled|canceled|postponed|relocated|rescheduled|sold out)\s*$", re.I)


def _dates(text: str) -> list[date]:
    """'4 Dec 2026', '2 - 5 Dec 2026', '1 & 2 Mar 2027', '17 Dec 2026 - 3 Jan 2027', '30 May - 02 June 2027' -> dates ('&' lists, a dash is a range)."""
    text = _text(text)
    parts = [_PART.fullmatch(p) for p in re.split(r"\s*[–—&-]\s*", text)]
    if not all(parts):
        raise ValueError(f"bad date text {text!r}")
    month = year = None
    out = []
    for m in reversed(parts):  # months and years are written once, on the last part
        month = _MONTHS[m[2][:3].lower()] if m[2] else month
        year = int(m[3]) if m[3] else year
        out.append(date(year, month, int(m[1])))
    out.reverse()
    if "&" in text or len(out) == 1:
        return out
    if out[0] > out[1]:  # "30 Dec - 2 Jan 2027": the first part is in the year before
        out[0] = out[0].replace(year=out[0].year - 1)
    return [date.fromordinal(n) for n in range(out[0].toordinal(), out[1].toordinal() + 1)]


def _noon(d: date) -> datetime:
    return datetime.combine(d, dtime(12, 0), tzinfo=SYD)


def _item(prefix, slug, d, name, venue, info, url, start=None) -> dict:
    return {"id": f"{prefix}:{slug}-{d:%Y%m%d}", "name": name, "venue": venue, "address": "", "lat": None, "lon": None,
            "start": start or _noon(d), "url": url.split("?")[0], "info": info, "timed": start is not None}


def _slug(url: str) -> str:
    return urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]


# ---------- Sydney Opera House ----------

def _robots_allow(txt: str, path: str) -> bool:
    """Longest matching Allow/Disallow wins. shortcut: reads every group as User-agent *, fine while the file has one group."""
    best = (-1, False)
    for line in txt.splitlines():
        k, _, v = line.split("#")[0].partition(":")
        k, v = k.strip().lower(), v.strip()
        if k not in ("allow", "disallow") or not v:
            continue
        if (path == v[:-1]) if v.endswith("$") else path.startswith(v):
            best = max(best, (len(v), k == "allow"))
    return best[1] if best[0] >= 0 else True


def _oh_cards(html: str):
    for block in _OH_CARD.findall(_COMMENT.sub("", html)):
        try:
            href = re.search(r'href="(/[^"?#]+)', block)[1]
            name = _text(re.search(r"(?s)<span>(.*?)</span>\s*</a>", block)[1])
            days = _dates(re.search(r'(?s)card__dates">(.*?)</p>', block)[1])
        except (TypeError, ValueError, KeyError) as e:
            log.warning("opera house: skipped malformed card (%s)", type(e).__name__)
            continue
        room = re.search(r'(?s)card__venue">(.*?)</p>', block)
        cat = re.search(r'(?s)card__category">(.*?)</p>', block)
        room = _text(room[1]) if room else ""
        if room in OH_ROOMS:
            cat = _text(cat[1]) if cat else ""
            yield {"href": href, "name": name, "days": days, "room": room, "genre": OH_GENRE.get(cat) or OH_GENRE.get(href.split("/")[1]) or cat or "Event"}


def _oh_times(html: str) -> dict[date, datetime | None]:
    """Per day, the latest start in the 'Dates and times' table (local time); None when the day has no time. Empty without a table."""
    out: dict[date, datetime | None] = {}
    for row in _OH_ROW.findall(_COMMENT.sub("", html)):
        cells = [_text(c) for c in _OH_CELL.findall(row)]
        try:
            d = _dates(re.search(r"\d{1,2}\s+[A-Za-z]+\s+\d{4}", cells[0])[0])[0]
        except (IndexError, TypeError, ValueError):
            continue
        t = _TIME.search(cells[1]) if len(cells) > 1 else None
        s = datetime.combine(d, dtime(int(t[1]) % 12 + 12 * (t[3].lower() == "p"), int(t[2] or 0)), tzinfo=SYD) if t else None
        out[d] = max((x for x in (out.get(d), s) if x), default=None)
    return out


def _oh_ld_start(html: str) -> datetime | None:
    """The JSON-LD startDate has no zone but is UTC (07:00:00 = 6:00pm Sydney in the page's own table)."""
    for e in _ld_events(html):
        try:
            return datetime.fromisoformat(e["startDate"]).replace(tzinfo=timezone.utc).astimezone(SYD)
        except (KeyError, TypeError, ValueError):
            continue
    return None


def fetch_opera_house(get_text, days, w) -> list[dict]:
    """Concert Hall, Joan Sutherland Theatre and Forecourt events, one item per performance day inside the window."""
    first, last = _window(days)
    robots = get_text(OH + "/robots.txt")
    if not _robots_allow(robots, "/whats-on"):
        raise SourceError("www.sydneyoperahouse.com: robots.txt does not allow /whats-on")
    cards, seen = [], set()
    for page in range(OH_MAX_PAGES):
        try:
            found = list(_oh_cards(get_text(f"{OH}/whats-on?page={page}")))
        except Exception as e:
            if page == 0:
                raise
            log.warning("opera house: page %d failed, keeping earlier pages (%s)", page, clean(str(e)))
            break
        if not found and page:
            break
        for c in found:
            c["days"] = [d for d in c["days"] if first <= _noon(d) < last]
            if c["days"] and c["href"] not in seen and _robots_allow(robots, c["href"]):
                seen.add(c["href"])
                cards.append(c)
    out = []
    for n, c in enumerate(cards):
        url, times = OH + c["href"], {d: None for d in c["days"]}  # day -> start; None = no confirmed time
        if n < OH_MAX_DETAILS:
            try:
                html = get_text(url)
                table = _oh_times(html)
                if table:
                    times = {d: s for d, s in table.items() if first <= _noon(d) < last}
                elif (ld := _oh_ld_start(html)) and ld.date() in times:
                    times[ld.date()] = ld
            except Exception as e:
                log.warning("opera house: no detail for %s, times unknown (%s)", c["name"], clean(str(e)))
        elif n == OH_MAX_DETAILS:
            log.warning("opera house: detail fetch cap reached, %d events left without times", len(cards) - n)
        for d, s in times.items():
            out.append(_item("oh", _slug(url), d, c["name"], OH_ROOMS[c["room"]], f"{c['genre']} · {c['room']}", url, s))
    return out


# ---------- ICC Sydney + TikTok Entertainment Centre ----------

def fetch_icc(get_text, days, w) -> list[dict]:
    """ICC Sydney and TikTok Entertainment Centre list; no start times there, so every item is timed False."""
    first, last = _window(days)
    out = []
    for attrs, block in _ARTICLE.findall(get_text(ICC)):
        try:
            href = re.search(r'<a href="(https?://[^"]+)"', block)[1].split("?")[0]
            venue = ICC_VENUES[urlsplit(href).netloc.removeprefix("www.")]
            title = _text(re.search(r'(?s)class="entry-title">(.*?)</h2>', block)[1])
            run = _dates(re.search(r'(?s)class="published">(.*?)</span>', block)[1])
        except (TypeError, ValueError, KeyError):
            continue  # not an event card (no link, no date) or a link to some other organiser
        try:
            status = _STATUS.search(title)
            if status and status[1].lower() in DEAD_WORDS:
                continue
            kind = (re.search(r"event-categories-([\w-]+)", attrs) or [0, ""])[1]
            if kind == "exhibitions" and len(run) > MAX_EXHIBITION_DAYS:
                continue
            name = _STATUS.sub("", title)
            for d in run:
                if first <= _noon(d) < last:
                    out.append(_item("icc", _slug(href), d, name, venue, ICC_INFO.get(kind, "Event"), href))
        except (TypeError, ValueError) as e:
            log.warning("icc: skipped malformed event (%s)", type(e).__name__)
    return out
