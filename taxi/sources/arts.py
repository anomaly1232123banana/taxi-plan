"""Keyless event feeds for big Sydney venues: Sydney Opera House (list pages + one detail page per event) and
ICC Sydney / TikTok Entertainment Centre (the ICC what's-on list). Same item contract as taxi.sources.events."""
import json
import logging
import os
import re
from datetime import date, datetime, time as dtime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from taxi.model import SYD
from taxi.net import SourceError, clean
from taxi.sources.events import MONTHS, _ld_events, _text, _window, ampm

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
ICC_MAX_DETAILS = 20
# a RELOCATED card never says where the show moved, so it cannot be placed
DEAD_WORDS = ("cancelled", "canceled", "postponed", "relocated")
log = logging.getLogger(__name__)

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
        month = MONTHS[m[2][:3].lower()] if m[2] else month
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
        s = datetime.combine(d, ampm(t), tzinfo=SYD) if t else None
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

_RANGE = re.compile(r"\d\s*[ap]\.?m\s*(?:-|–|—|to)\s*\d", re.I)


def _icc_times(html: str) -> list[dtime]:
    """Start times in the detail page's date header: 'SATURDAY 19 DECEMBER 2026, 3pm and 7:30pm' -> [15:00, 19:30].
    Opening hours ('10am - 5pm') are not a session start, so they give no time."""
    head = re.search(r'(?s)class="event_date">(.*?)</h3>', _COMMENT.sub("", html))
    text = _text(head[1]) if head else ""
    return [] if _RANGE.search(text) else [ampm(m) for m in _TIME.finditer(text)]


def _icc_add_times(get_text, cards: list[dict]) -> None:
    """Times come from the detail page; dates stay the list's (a header once said 2026 for a 2027 show).
    The latest session is the crowd that matters. A multi-day run with several times (one per day?) stays untimed."""
    if len(cards) > ICC_MAX_DETAILS:
        log.warning("icc: detail fetch cap reached, %d events left without times", len(cards) - ICC_MAX_DETAILS)
    for c in cards[:ICC_MAX_DETAILS]:
        try:
            times = _icc_times(get_text(c["url"]))
        except Exception as e:
            log.warning("icc: no detail for %s, times unknown (%s)", c["url"], clean(str(e)))
            continue
        if times and (len(c["run"]) == 1 or len(set(times)) == 1):
            c["time"] = f"{max(times):%H:%M}"


def _remember(cards: dict, page: set, path: Path, today: date) -> dict:
    """The ICC list drops an event once its run has started, so day 2+ of a run vanished. Each scan saves every live
    card's whole run; a saved run comes back when it has started, is not over and its card is gone from the page.
    A card still on the page (cancelled included) is never brought back, nor is one that vanished before it started."""
    try:
        prev = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        prev = {}
    except OSError as e:  # unreadable now (OneDrive lock): keep the file for the next scan
        log.warning("icc: seen list not read (%s)", type(e).__name__)
        return cards
    except ValueError:
        log.warning("icc: seen list is not JSON, starting it again")
        prev = {}
    t = today.isoformat()
    need = {"name", "venue", "url", "info", "run", "time"}
    back = {s: p for s, p in (prev.items() if isinstance(prev, dict) else ())
            if s not in page and isinstance(p, dict) and need <= set(p) and p["run"] and min(p["run"]) <= t <= max(p["run"])}
    if back:
        log.info("icc: started runs kept from earlier scans: %s", ", ".join(sorted(p["name"] for p in back.values())))
    merged = cards | back
    try:
        tmp = path.with_suffix(".tmp")
        path.parent.mkdir(exist_ok=True)
        tmp.write_text(json.dumps({s: c for s, c in merged.items() if max(c["run"]) >= t}, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, path)
    except OSError as e:  # a locked OneDrive file must not lose today's events
        log.warning("icc: seen list not saved (%s)", type(e).__name__)
    return merged


def fetch_icc(get_text, days, w, seen: Path | None = None) -> list[dict]:
    """ICC Sydney and TikTok Entertainment Centre list, with start times from each in-window event's detail page.
    With seen (a JSON file), runs that dropped off the list after starting are kept (see _remember)."""
    first, last = _window(days)
    inside = lambda d: first <= _noon(date.fromisoformat(d)) < last
    cards, page = {}, set()  # live cards by slug; every event slug on the page, cancelled ones included
    for attrs, block in _ARTICLE.findall(get_text(ICC)):
        try:
            href = re.search(r'<a href="(https?://[^"]+)"', block)[1].split("?")[0]
            venue = ICC_VENUES[urlsplit(href).netloc.removeprefix("www.")]
            title = _text(re.search(r'(?s)class="entry-title">(.*?)</h2>', block)[1])
            run = _dates(re.search(r'(?s)class="published">(.*?)</span>', block)[1])
        except (TypeError, ValueError, KeyError):
            continue  # not an event card (no link, no date) or a link to some other organiser
        page.add(_slug(href))
        status = _STATUS.search(title)
        if status and status[1].lower() in DEAD_WORDS:
            continue
        kind = (re.search(r"event-categories-([\w-]+)", attrs) or [0, ""])[1]
        if kind == "exhibitions" and len(run) > MAX_EXHIBITION_DAYS:
            continue
        cards[_slug(href)] = {"name": _STATUS.sub("", title), "venue": venue, "url": href, "info": ICC_INFO.get(kind, "Event"),
                              "run": [d.isoformat() for d in run], "time": None}
    _icc_add_times(get_text, [c for c in cards.values() if any(inside(d) for d in c["run"])])
    if seen is not None:
        try:
            cards = _remember(cards, page, seen, min(days))
        except Exception as e:  # the saved list is a bonus: never lose the live list over it
            log.warning("icc: seen list skipped (%s)", type(e).__name__)
    out = []
    for slug, c in cards.items():
        t = dtime.fromisoformat(c["time"]) if c["time"] else None
        for d in map(date.fromisoformat, filter(inside, c["run"])):
            out.append(_item("icc", slug, d, c["name"], c["venue"], c["info"], c["url"], datetime.combine(d, t, tzinfo=SYD) if t else None))
    return out
