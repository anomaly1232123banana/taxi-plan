"""Keyless event feeds: Songkick's Sydney concert list (schema.org JSON-LD) and Austadiums' Sydney sport and stadium list."""
import json
import logging
import re
from datetime import datetime, time as dtime, timedelta
from html import unescape
from urllib.parse import urlsplit

from taxi.drive import nearest_area
from taxi.model import SYD, Candidate
from taxi.net import clean

SONGKICK = "https://www.songkick.com/metro-areas/26794-australia-sydney"
AUSTADIUMS = "https://www.austadiums.com/city/sydney/events"
AUSTADIUMS_HOST = "https://www.austadiums.com"
RANGE_END_HOUR = 3  # include the small hours after the last shift day
SKIP_FROM, SKIP_TO = "03:00", "10:00"  # start times in [03:00, 10:00) are morning shows, not shift crowds
DEAD_STATUS = ("cancelled", "postponed", "movedonline")
log = logging.getLogger(__name__)

_LD = re.compile(r"(?is)<script[^>]+ld\+json[^>]*>(.*?)</script>")
_ARTICLE = re.compile(r"(?is)<article\b[^>]*>(.*?)</article>")
_TAG = re.compile(r"<[^>]+>")


def _window(days) -> tuple[datetime, datetime]:
    return (datetime.combine(min(days), dtime(0, 0), tzinfo=SYD),
            datetime.combine(max(days) + timedelta(days=1), dtime(RANGE_END_HOUR, 0), tzinfo=SYD))


def _local(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d.replace(tzinfo=SYD) if d.tzinfo is None else d.astimezone(SYD)


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(_TAG.sub(" ", html))).strip()


def _ld_events(html: str):
    def walk(o):
        if isinstance(o, list):
            for x in o:
                yield from walk(x)
        elif isinstance(o, dict):
            types = o.get("@type") if isinstance(o.get("@type"), list) else [o.get("@type")]
            if any(isinstance(x, str) and x.endswith("Event") for x in types):
                yield o
            for k in ("@graph", "itemListElement", "item"):
                yield from walk(o.get(k))
    for block in _LD.findall(html):
        try:
            yield from walk(json.loads(block))
        except ValueError:
            continue


def _songkick_item(e: dict) -> dict | None:
    if len(e["startDate"]) <= 10 or any(s in str(e.get("eventStatus", "")).lower() for s in DEAD_STATUS):
        return None  # a date without a time cannot be placed in the shift
    loc = e["location"]
    a = loc.get("address") or {}
    url = e["url"].split("?")[0]
    genres = [g.replace("_", " ") for g in ((e.get("performer") or [{}])[0].get("genre") or [])[:2]]
    geo = loc.get("geo") or {}  # sometimes missing: to_candidates then places the venue by name
    return {"id": "sk:" + (re.search(r"/(\d+)", urlsplit(url).path) or [None, url])[1], "name": e["name"].rsplit(" @ ", 1)[0],
            "venue": loc["name"], "address": ", ".join(dict.fromkeys(x for x in (a.get("streetAddress"), a.get("addressLocality")) if x)),
            "lat": float(geo["latitude"]) if geo else None, "lon": float(geo["longitude"]) if geo else None, "start": _local(e["startDate"]),
            "url": url, "info": " / ".join(["Concert"] + genres), "timed": True}


def fetch_songkick(get_text, days, w) -> list[dict]:
    """Concert listings in date order, paged until past the planning window."""
    last, out = _window(days)[1], []
    for page in range(1, w["events"]["max_pages"] + 1):
        try:
            evs = list(_ld_events(get_text(f"{SONGKICK}?page={page}")))
        except Exception as e:
            if page == 1:
                raise
            log.warning("songkick: page %d failed, keeping %d earlier events (%s)", page, len(out), clean(str(e)))
            break
        starts = []
        for e in evs:
            try:
                starts.append(_local(e["startDate"][:19]))
                it = _songkick_item(e)
            except (KeyError, IndexError, TypeError, ValueError, AttributeError) as ex:
                log.warning("songkick: skipped malformed event (%s)", type(ex).__name__)
                continue
            if it:
                out.append(it)
        if not starts or max(starts) >= last:
            break
    return out


def fetch_austadiums(get_text, days, w) -> list[dict]:
    """Sport fixtures and stadium/arena concerts. Venues have no coordinates here: to_candidates looks them up."""
    out = []
    for block in _ARTICLE.findall(get_text(AUSTADIUMS)):
        href = re.search(r'href="(/(sport|concerts)/event/(\d+))"', block)
        when = re.search(r'(?is)<time datetime="([^"]+)"[^>]*>(.*?)</time>', block)
        name = re.search(r"(?is)<strong>(.*?)</strong>", block)
        venue = re.search(r'(?is)fa-map-marker[^>]*></i>(.*?)</small>', block)
        if not (href and when and name and venue):
            continue
        cat = re.search(r'(?is)sport-event-directory-category"><span>(.*?)</span>|<small>([^<]*(?:concert|festival)[^<]*)</small>', block)
        try:
            start = _local(when[1])
        except ValueError:
            log.warning("austadiums: skipped event with bad time %r", when[1])
            continue
        out.append({"id": f"au:{href[2]}-{href[3]}", "name": _text(name[1]), "venue": _text(venue[1]).split(" · ")[0],
                    "address": "", "lat": None, "lon": None, "start": start, "url": AUSTADIUMS_HOST + href[1],
                    "info": _text(next(g for g in cat.groups() if g)) if cat else href[2].title(),
                    # concert cards show a time only when one is announced; otherwise the datetime is a placeholder
                    "timed": bool(re.search(r"\d:\d\d\s*[AP]M", _text(when[2]), re.I))})
    return out


def _known_venue(w, name: str) -> tuple[str, dict] | None:
    n = name.lower()
    for canon, v in w["events"]["venues"].items():
        for a in [canon] + v.get("aliases", []):
            a = a.lower()
            if n == a or n.startswith(a + ",") or n.endswith(", " + a):  # "Afterpay Arena, formerly known as ..."
                return canon, v
    return None


def to_candidates(items: list[dict], days, t, w) -> list[Candidate]:
    first, last = _window(days)
    skip = [s.lower() for s in w["events"]["skip_words"]]
    out, ids, slot_feed = [], set(), {}
    placed = {i["venue"].lower(): i for i in items if i["lat"] is not None}  # the same venue with coordinates elsewhere
    # a listing with a real start time, then Songkick's, wins over the other feed's copy of the same show
    for it in sorted(items, key=lambda i: (not i["timed"], i["id"].startswith("au:"))):
        s = it["start"]
        if (it["id"] in ids or not first <= s < last or SKIP_FROM <= f"{s:%H:%M}" < SKIP_TO
                or any(x in it["name"].lower() for x in skip)):
            continue
        known = _known_venue(w, it["venue"])
        if known:
            venue, address, lat, lon = known[0], known[1]["address"], known[1]["lat"], known[1]["lon"]
        elif it["venue"].lower() in placed:
            p = placed[it["venue"].lower()]
            venue, address, lat, lon = it["venue"], it["address"] or p["address"], p["lat"], p["lon"]
        else:
            log.info("events: unknown venue %r for %s; add it to weights.json events.venues", it["venue"], it["name"])
            continue
        area = nearest_area(t, lat, lon, w["plan"]["area_max_km"])
        feed, slot = it["id"].split(":")[0], (venue.lower(), s.date())
        if area is None or slot_feed.setdefault(slot, feed) != feed:  # the same show listed by the other feed
            continue
        ids.add(it["id"])
        info = it["info"] + ("" if it["timed"] else " · start time not announced")
        out.append(Candidate(id=it["id"], kind="event", name=it["name"], venue=venue, address=address, area=area,
                             lat=lat, lon=lon, source_url=it["url"], start=s, info=info))
    return out
