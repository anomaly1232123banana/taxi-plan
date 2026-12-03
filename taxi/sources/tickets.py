"""Keyless ticketing feeds: Ticketmaster AU's Sydney discover pages and Moshtix's NSW search (both schema.org JSON-LD)."""
import logging
import re
from datetime import datetime, time as dtime
from html import unescape
from urllib.parse import urlsplit

from taxi.model import SYD
from taxi.net import clean
from taxi.sources.events import DEAD_STATUS, _ld_events, _local, _window

TICKETMASTER = "https://www.ticketmaster.com.au/discover/sydney?page={}"
MOSHTIX = "https://www.moshtix.com.au/v2/search?StateId=2&Page={}"
TM_MAX_PAGES = 12
MOSHTIX_EXTRA_PAGES = 3  # Moshtix is mostly pubs, so a shift window spans more pages than on other feeds
log = logging.getLogger(__name__)

_CATEGORY = {"MusicEvent": "Concert", "TheaterEvent": "Theatre", "SportsEvent": "Sport", "ComedyEvent": "Comedy",
             "Festival": "Festival", "DanceEvent": "Dance", "ExhibitionEvent": "Exhibition"}
_CLOCK = re.compile(r"(\d{1,2}):(\d\d)\s*([ap])m", re.I)
_NOT_A_VENUE = ("various venues", "multiple venues", "around australia")


def _start(e: dict) -> tuple[datetime, bool]:
    s = e["startDate"]
    if len(s) > 10 and not s[11:].startswith("00:00:00"):
        return _local(s), True
    day = datetime.fromisoformat(s[:10]).date()
    m = _CLOCK.search(str(e.get("description", "")))  # Ticketmaster: "Friday 4 Dec 2026, 9:30 pm"
    if m:
        return datetime.combine(day, dtime(int(m[1]) % 12 + 12 * (m[3].lower() == "p"), int(m[2])), tzinfo=SYD), True
    return datetime.combine(day, dtime(12, 0), tzinfo=SYD), False


def _item(e: dict, prefix: str, id_re: str, known_only: bool) -> dict | None:
    if any(s in str(e.get("eventStatus", "")).lower() for s in DEAD_STATUS):
        return None
    loc = e["location"]
    a = loc.get("address") or {}
    if a.get("addressRegion") and a["addressRegion"].strip().upper() not in ("NSW", "NEW SOUTH WALES"):
        return None
    venue = unescape(loc["name"]).strip()
    if not venue or any(x in venue.lower() for x in _NOT_A_VENUE):
        return None
    url = e["url"].split("?")[0]
    geo = loc.get("geo") or {}
    try:
        lat, lon = float(geo["latitude"]), float(geo["longitude"])
    except (KeyError, TypeError, ValueError):
        lat = lon = None
    start, timed = _start(e)
    kind = e["@type"][0] if isinstance(e["@type"], list) else e["@type"]
    it = {"id": prefix + ":" + re.search(id_re, urlsplit(url).path)[1], "name": unescape(e["name"]).rsplit(" @ ", 1)[0].strip(),
          "venue": venue, "address": ", ".join(dict.fromkeys(x for x in (a.get("streetAddress"), a.get("addressLocality")) if x)),
          "lat": lat, "lon": lon, "start": start, "url": url, "info": _CATEGORY.get(kind, "Event"), "timed": timed}
    if known_only:
        it["known_only"] = True
    return it


def _fetch(get_text, days, template, pages, name, prefix, id_re, known_only) -> list[dict]:
    last, out = _window(days)[1], []
    for page in range(1, pages + 1):
        try:
            evs = list(_ld_events(get_text(template.format(page))))
        except Exception as e:
            if page == 1:
                raise
            log.warning("%s: page %d failed, keeping %d earlier events (%s)", name, page, len(out), clean(str(e)))
            break
        starts = []
        for e in evs:
            try:
                starts.append(_local(e["startDate"][:19]))
                it = _item(e, prefix, id_re, known_only)
            except (KeyError, IndexError, TypeError, ValueError, AttributeError) as ex:
                log.warning("%s: skipped malformed event (%s)", name, type(ex).__name__)
                continue
            if it and _window(days)[0] <= it["start"] < last:
                out.append(it)
        if not starts or max(starts) >= last:  # pages are date-sorted (Moshtix page 1 only has stale entries up front)
            break
    return out


def fetch_ticketmaster(get_text, days, w) -> list[dict]:
    # the id is the last URL segment: some listings link to a re-listed Moshtix event page
    return _fetch(get_text, days, TICKETMASTER, TM_MAX_PAGES, "ticketmaster", "tm", r"/([^/]+)$", False)


def fetch_moshtix(get_text, days, w) -> list[dict]:
    return _fetch(get_text, days, MOSHTIX, w["events"]["max_pages"] + MOSHTIX_EXTRA_PAGES, "moshtix", "mt", r"/(\d+)$", True)
