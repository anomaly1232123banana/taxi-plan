"""Keyless event feeds: Songkick's Sydney concert list (schema.org JSON-LD) and Austadiums' Sydney sport and stadium list."""
import json
import logging
import re
from datetime import datetime, time as dtime, timedelta
from html import unescape
from urllib.parse import urlsplit

from taxi.drive import haversine_km, nearest_area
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


MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def ampm(m) -> dtime:
    """Clock time from a match whose groups are hour, optional minutes and "a"/"p"."""
    return dtime(int(m[1]) % 12 + (12 if m[3].lower() == "p" else 0), int(m[2] or 0))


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
    if any(s in str(e.get("eventStatus", "")).lower() for s in DEAD_STATUS):
        return None
    timed = len(e["startDate"]) > 10  # date-only listings (often festivals) are kept with a placeholder start
    loc = e["location"]
    a = loc.get("address") or {}
    url = e["url"].split("?")[0]
    genres = [g.replace("_", " ") for g in ((e.get("performer") or [{}])[0].get("genre") or [])[:2]]
    geo = loc.get("geo") or {}  # sometimes missing: to_candidates then places the venue by name
    return {"id": "sk:" + (re.search(r"/(\d+)", urlsplit(url).path) or [None, url])[1], "name": e["name"].rsplit(" @ ", 1)[0],
            "venue": loc["name"], "address": ", ".join(dict.fromkeys(x for x in (a.get("streetAddress"), a.get("addressLocality")) if x)),
            "lat": float(geo["latitude"]) if geo else None, "lon": float(geo["longitude"]) if geo else None,
            "start": _local(e["startDate"]) if timed else _local(e["startDate"][:10] + "T12:00"),
            "url": url, "info": " / ".join(["Concert"] + genres), "timed": timed}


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


FEED_RANK = {"vn": 0, "ap": 0, "sg": 0, "oh": 0, "icc": 0, "tm": 1, "sk": 2, "mt": 3, "au": 4, "lt": 9}
# venues with their own calendar feed: a show that calendar does not list is not on there
VENUE_FEED = {"Accor Stadium": "vn", "Allianz Stadium": "vn", "CommBank Stadium": "vn", "Sydney Cricket Ground": "vn",
              "Afterpay Arena": "ap", "Sydney Showground": "sg", "Engie Stadium": "sg", "Sydney Opera House": "oh",
              "Sydney Opera House Forecourt": "oh", "ICC Sydney": "icc", "TikTok Entertainment Centre": "icc"}
KNOWN_ONLY = ("tm",)  # Ticketmaster's value is the big venues; its pub gigs and pop-up exhibitions are noise
FALLBACK_KM = 1.5  # a road-closure point this close to a known venue is that venue's event
UNTIMED_HOUR = 12  # placeholder start for date-only listings (shift start); the estimate supplies the exit


def _feed(it: dict) -> str:
    return it["id"].split(":")[0]


def _known_venue(w, name: str) -> tuple[str, dict] | None:
    n = name.lower()
    for canon, v in w["events"]["venues"].items():
        for a in [canon] + v.get("aliases", []):
            a = a.lower()
            if n == a or n.startswith(a + ",") or n.endswith(", " + a):  # "Afterpay Arena, formerly known as ..."
                return canon, v
    return None


def _nearest_venue(w, lat: float, lon: float) -> tuple[str, dict] | None:
    km, canon, v = min((haversine_km(lat, lon, v["lat"], v["lon"]), c, v) for c, v in w["events"]["venues"].items())
    return (canon, v) if km <= FALLBACK_KM else None


def _words(name: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", name.lower())


def same_show(a: str, b: str) -> bool:
    """One name is the other plus a tour title: "Boyz II Men" / "Boyz II Men - The Hits Tour"."""
    short, long_ = sorted((_words(a), _words(b)), key=len)
    big_enough = len(short) >= 2 or (len(short) == 1 and len(short[0]) >= 5)
    return big_enough and long_[:len(short)] == short


def _place(it: dict, w, placed: dict):
    """(venue, address, lat, lon) from the venue table, the same venue placed by another listing, or None."""
    known = _known_venue(w, it["venue"]) if it["venue"] else None
    if known:
        return known[0], known[1]["address"], known[1]["lat"], known[1]["lon"]
    if it.get("fallback") and it["lat"] is not None:  # a road closure: its point says which venue
        near = _nearest_venue(w, it["lat"], it["lon"])
        return (near[0], near[1]["address"], near[1]["lat"], near[1]["lon"]) if near else None
    if it.get("known_only") or _feed(it) in KNOWN_ONLY or not it["venue"]:
        return None
    if it["venue"].lower() in placed:
        p = placed[it["venue"].lower()]
        return it["venue"], it["address"] or p["address"], p["lat"], p["lon"]
    return None


def _settle_venues(rows: list[tuple], ran: set[str]) -> list[tuple]:
    """The same show on the same date at two venues. A venue whose own calendar ran but does not list it is a stale
    listing (a relocated concert) and is dropped; otherwise both are kept: two companies can stage the same title."""
    groups: list[list[tuple]] = []
    for r in rows:
        for g in groups:
            if g[0][0]["start"].date() == r[0]["start"].date() and same_show(g[0][0]["name"], r[0]["name"]):
                g.append(r)
                break
        else:
            groups.append([r])
    out = []
    for g in groups:
        venues = {r[1][0] for r in g}
        stale = {v for v in venues if VENUE_FEED.get(v) in ran and all(_feed(r[0]) != VENUE_FEED[v] for r in g if r[1][0] == v)}
        if len(venues) > 1 and stale and stale != venues:
            log.warning("events: %s listed at %s; not in the calendar of %s, keeping %s", g[0][0]["name"],
                        ", ".join(sorted(venues)), ", ".join(sorted(stale)), ", ".join(sorted(venues - stale)))
            g = [r for r in g if r[1][0] not in stale]
        out += g
    return out


def to_candidates(items: list[dict], days, t, w) -> list[Candidate]:
    first, last = _window(days)
    skip = [s.lower() for s in w["events"]["skip_words"]]
    placed = {i["venue"].lower(): i for i in items if i["lat"] is not None and i["venue"] and not i.get("fallback")}
    rows, unknown = [], set()
    for it in items:
        if not it["timed"]:
            it = it | {"start": it["start"].replace(hour=UNTIMED_HOUR, minute=0, second=0, microsecond=0)}
        s = it["start"]
        if not first <= s < last or SKIP_FROM <= f"{s:%H:%M}" < SKIP_TO or any(x in it["name"].lower() for x in skip):
            continue
        where = _place(it, w, placed)
        if where is None:
            if it["venue"] and not it.get("known_only") and _feed(it) not in KNOWN_ONLY:
                unknown.add(it["venue"])
            continue
        area = nearest_area(t, where[2], where[3], w["plan"]["area_max_km"])
        if area is not None:
            rows.append((it, where, area))
    for v in sorted(unknown):
        log.info("events: unknown venue %r; add it to weights.json events.venues", v)
    regular = _settle_venues([r for r in rows if not r[0].get("fallback")], {_feed(i) for i in items})
    # a listing with a real start time, then the more trusted feed, wins over another feed's copy of the same show
    regular.sort(key=lambda r: (not r[0]["timed"], FEED_RANK.get(_feed(r[0]), 5), r[0]["id"]))
    out, ids, slot_feed = [], set(), {}
    for it, (venue, address, lat, lon), area in regular + [r for r in rows if r[0].get("fallback")]:
        s, feed = it["start"], _feed(it)
        if it["id"] in ids:
            continue
        if it.get("fallback") and any(c.start.date() == s.date() and haversine_km(lat, lon, c.lat, c.lon) <= FALLBACK_KM
                                      for c in out):
            continue  # road closures for an event a listing already has
        if slot_feed.setdefault((venue.lower(), s.date()), feed) != feed:  # the same show listed by another feed
            continue
        ids.add(it["id"])
        info = it["info"] + ("" if it["timed"] else " · start time not announced")
        out.append(Candidate(id=it["id"], kind="event", name=it["name"], venue=venue, address=address, area=area,
                             lat=lat, lon=lon, source_url=it["url"], start=s, info=info, timed=it["timed"]))
    return out
