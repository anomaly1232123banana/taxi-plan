"""Keyless venue calendars: the Venues NSW stadium sites, Afterpay Arena (WordPress REST) and Sydney Showground (whats-on API)."""
import json
import logging
import re
from datetime import date, datetime, time as dtime, timedelta
from html import unescape

from taxi.model import SYD
from taxi.net import clean
from taxi.sources.events import _text, _window

VENUES_NSW = {  # site -> (id key, venue name)
    "accorstadium.com.au": ("accor", "Accor Stadium"),
    "allianzstadium.com.au": ("allianz", "Allianz Stadium"),
    "commbankstadium.com.au": ("commbank", "CommBank Stadium"),
    "sydneycricketground.com.au": ("scg", "Sydney Cricket Ground"),
}
AFTERPAY = "https://afterpayarena.com.au/wp-json/wp/v2/event?per_page=100&_fields=id,slug,title,link,acf"
SHOWGROUND = "https://www.sydneyshowground.com.au/api/ssg/search/whatson?page="
SHOWGROUND_PAGES = 6
MAX_RUN_DAYS = 4  # longer runs are exhibitions or TBC date windows, not crowd peaks
MORNING_LOOKBACK = 60  # a year-less date may be up to this many days before the first shift day
log = logging.getLogger(__name__)

_ARTICLE = re.compile(r"(?is)<article\b[^>]*>(.*?)</article>")
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def _month(s: str) -> int:
    return _MONTHS[s[:3].lower()]


def _infer(days, month: int, day: int) -> date:
    """The earliest year putting the date no more than ~2 months before the first shift day."""
    first = min(days)
    for y in (first.year - 1, first.year, first.year + 1):
        d = date(y, month, day)
        if d >= first - timedelta(days=MORNING_LOOKBACK):
            return d
    raise ValueError("no year fits")


def _span(a: date, b: date) -> list[date]:
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


def _items(days, key, name, venue, info, url, dates, when, extra=None) -> list[dict]:
    """One item per date inside the window; a run longer than MAX_RUN_DAYS yields nothing."""
    if (max(dates) - min(dates)).days + 1 > MAX_RUN_DAYS:
        return []
    first, last = _window(days)
    out = []
    for d in dates:
        start = datetime.combine(d, when or dtime(12, 0), tzinfo=SYD)
        if first <= start < last:
            out.append({"id": f"{key}-{d:%Y%m%d}", "name": name, "venue": venue, "address": "", "lat": None, "lon": None,
                        "start": start, "url": url.split("?")[0], "info": info, "timed": when is not None})
    return out


def _clock(s: str) -> dtime | None:
    m = re.fullmatch(r"(\d{1,2})(?::(\d\d))?\s*([ap])m", s.strip(), re.I)
    if not m:
        return None
    h = int(m[1]) % 12 + (12 if m[3].lower() == "p" else 0)
    return dtime(h, int(m[2] or 0))


# --- Venues NSW stadiums -------------------------------------------------------------------------------------------

_VN_DATE = re.compile(r"\w+,\s*(\w+)\s+(\d{1,2})(?:\s*\S\s*\w+,\s*(\w+)\s+(\d{1,2}))?")


def _venuesnsw_page(html: str, site: str, days) -> list[dict]:
    key, venue = VENUES_NSW[site]
    out = []
    for block in _ARTICLE.findall(html):
        href = re.search(r'href="/events/([^"/?]+)"', block)
        title = re.search(r'(?is)sr-only"[^>]*>(.*?)</span>', block)
        cat = re.search(r'(?is)data-atom="category"[^>]*>(.*?)</p>', block)
        texts = [_text(t) for t in re.findall(r'(?is)<p class="[^"]*font-title[^"]*text-white[^"]*"[^>]*>(.*?)</p>', block)]
        if not (href and title and texts):
            continue
        try:
            m = _VN_DATE.fullmatch(texts[0])
            a = _infer(days, _month(m[1]), int(m[2]))
            b = _infer(days, _month(m[3]), int(m[4])) if m[3] else a
            if b < a:
                b = b.replace(year=b.year + 1)
            when = None
            if len(texts) > 1:
                try:
                    when = datetime.strptime(texts[1], "%I:%M %p").time()
                except ValueError:
                    pass
            c = _text(cat[1]) if cat else ""
            info = {"Entertainment": "Concert"}.get(c, c or "Sport")
            out += _items(days, f"vn:{key}-{href[1]}", _text(title[1]), venue, info,
                          f"https://www.{site}/events/{href[1]}", _span(a, b), when)
        except (TypeError, KeyError, ValueError) as ex:
            log.warning("venuesnsw: skipped malformed card %s (%s)", href[1], type(ex).__name__)
    return out


def fetch_venuesnsw(get_text, days, w) -> list[dict]:
    """Accor, Allianz, CommBank and the SCG share one design; one failing site is skipped, all four failing raises."""
    out, errors = [], []
    for site in VENUES_NSW:
        try:
            out += _venuesnsw_page(get_text(f"https://www.{site}/events"), site, days)
        except Exception as e:
            errors.append(e)
            log.warning("venuesnsw: %s failed (%s)", site, clean(str(e)))
    if len(errors) == len(VENUES_NSW):
        raise errors[0]
    return out


# --- Afterpay Arena ------------------------------------------------------------------------------------------------

_AP_START = re.compile(r"(?i)\bstart(?: times?)?:?\s*(\d{1,2}(?::\d\d)?\s*[ap]m)")


def _ap_dates(text: str) -> list[date]:
    """'Wednesday 9 & Thursday 10 December 2026', 'Tuesday 3, Wednesday 4 & Friday 6 August 2027', '25 August - 5 September 2027'."""
    text = re.sub(r"\b(Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\b", "", unescape(text)).replace("&", ",")
    year = int(re.search(r"\b(20\d\d)\s*$", text)[1])
    parts = re.findall(r"\b(\d{1,2})\b(?:\s+([A-Za-z]{3,9}))?", text)
    months = [m for _, m in parts if m]
    if not parts or not months:
        raise ValueError("no date")
    month_of = []  # a bare day takes the next month name written after it
    for i, (_, m) in enumerate(parts):
        month_of.append(m or next(x for _, x in parts[i:] if x))
    ds = [date(year, _month(m), int(d)) for (d, _), m in zip(parts, month_of)]
    return _span(ds[0], ds[-1]) if re.search("[-–]", text) else sorted(ds)


def fetch_afterpay(get_text, days, w) -> list[dict]:
    out = []
    for e in json.loads(get_text(AFTERPAY)):
        try:
            acf = e["acf"]
            m = _AP_START.search(_text(acf.get("event-times") or ""))
            name = _text(e["title"]["rendered"])
            info = "Sport" if re.search(r"(?i)\bufc\b|netball|\bvs?\b", name) else "Concert"
            out += _items(days, f"ap:{e['id']}", name, "Afterpay Arena", info, e["link"], _ap_dates(acf["dates"]),
                          _clock(m[1]) if m else None)
        except (TypeError, KeyError, ValueError, StopIteration, AttributeError) as ex:
            log.warning("afterpay: skipped malformed event %r (%s)", e.get("id") if isinstance(e, dict) else None, type(ex).__name__)
    return out


# --- Sydney Showground ---------------------------------------------------------------------------------------------

_SG_DATE = re.compile(r"\w+day\s+(\d{1,2})(?:\s+([A-Za-z]+))?(?:\s+\S+\s+\w+day\s+(\d{1,2})\s+([A-Za-z]+))?")


def _sg_item(e: dict, days) -> list[dict]:
    # extraField1/2 are UTC midnights of Sydney dates (13:00Z in summer), so they carry no start time; metadata2 gives the date
    m = _SG_DATE.fullmatch(unescape(e["metadata2"]).strip())
    if not m:
        return []  # "Open now", "Opens Thursday 3 December", "Date TBC (...)": exhibitions and unscheduled fixtures
    month2 = m[4] or m[2]
    a = _infer(days, _month(m[2] or month2), int(m[1]))
    b = _infer(days, _month(month2), int(m[3])) if m[3] else a
    if b < a:
        b = b.replace(year=b.year + 1)
    child = e.get("childItems") or {}
    v = child.get("VenueName") or ""
    venue = "Engie Stadium" if "engie stadium" in v.lower() else "Sydney Showground"
    name = _text(e["title"])
    low = name.lower()
    kind = ("Festival" if "festival" in low else "Expo" if "expo" in low else
            "Sport" if re.search(r"\bvs\b", low) else "Concert" if "tour" in low else "Event")
    cap = child.get("Capacity") or 0
    return _items(days, f"sg:{e['id']}", name, venue, kind + (f" · capacity {cap}" if cap > 0 else ""), e["url"], _span(a, b), None)


def fetch_showground(get_text, days, w) -> list[dict]:
    out = []
    for page in range(1, SHOWGROUND_PAGES + 1):
        try:
            data = json.loads(get_text(SHOWGROUND + str(page)))["data"]
        except Exception as e:
            if page == 1:
                raise
            log.warning("showground: page %d failed, keeping earlier events (%s)", page, clean(str(e)))
            break
        if not data:
            break
        for e in data:
            try:
                out += _sg_item(e, days)
            except (TypeError, KeyError, ValueError, AttributeError) as ex:
                log.warning("showground: skipped malformed event (%s)", type(ex).__name__)
    return out
