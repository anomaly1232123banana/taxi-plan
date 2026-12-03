"""Live Traffic NSW special-event road closures (keyless GeoJSON). A fallback signal: names are often generic ("Race Day")."""
import json
import logging
import re
from datetime import datetime, time as dtime, timedelta

from taxi.model import SYD
from taxi.net import clean
from taxi.sources.events import _text, _window

URL = "https://www.livetraffic.com/traffic/hazards/majorevent.json"
HOME = "https://www.livetraffic.com/"
MAX_DAYS = 2  # longer entries are precinct-wide listings ("Shows at Sydney Olympic Park 1-29 Dec")
REGION = "Sydney"
log = logging.getLogger(__name__)

_CLOCK = r"(\d{1,2})(?::(\d\d))?\s*([ap])m"
_PERIOD = re.compile(r"(?i)^\s*" + _CLOCK + r"\s*$")
_STARTS = re.compile(r"(?i)\b(?:start(?:s|ing)?|begin(?:s|ning)?|kick[- ]?off|commenc\w+)\b[^.<]{0,20}?\b(?:at\s+)?" + _CLOCK)


def _clock(m) -> dtime:
    return dtime(int(m[1]) % 12 + (12 if m[3].lower() == "p" else 0), int(m[2] or 0))


def _points(c):
    if c and isinstance(c[0], (int, float)):
        yield c
    else:
        for x in c or []:
            yield from _points(x)


def _point(geom: dict) -> tuple[float, float]:
    pts = list(_points(geom["coordinates"]))  # representative point: the mean of all vertices
    return sum(p[1] for p in pts) / len(pts), sum(p[0] for p in pts) / len(pts)


def _local_ms(ms) -> datetime:
    return datetime.fromtimestamp(ms / 1000, SYD)  # real zone: DST-correct


def _feature_items(f: dict, wanted: set, first, last) -> list[dict]:
    p = f["properties"]
    roads = [r for r in p.get("roads") or [] if r.get("region") == REGION]
    if not roads or p.get("ended"):
        return []
    a, b = _local_ms(p["start"]), _local_ms(p["end"])
    if (b.date() - a.date()).days + 1 > MAX_DAYS:
        return []
    r = roads[0]
    lat, lon = _point(f["geometry"])
    suburb = (r.get("suburb") or "").strip()
    base = p.get("displayName") or "Special event"
    links = [l.get("linkURL") or "" for l in p.get("webLinks") or []]
    url = next((u.split("?")[0] for u in links if u.startswith(("http://", "https://"))), HOME)
    starts = [_clock(m) for q in p.get("periods") or [] if (m := _PERIOD.match(q.get("startTime") or ""))]
    if not starts and (m := _STARTS.search(_text(p.get("otherAdvice") or ""))):
        starts = [_clock(m)]
    ends = [_clock(m) for q in p.get("periods") or [] if (m := _PERIOD.match(q.get("finishTime") or ""))]
    out, d = [], a.date()
    while d <= b.date():
        noon = datetime.combine(d, dtime(12, 0), tzinfo=SYD)
        spill = d == b.date() and d != a.date() and b.time() < dtime(3, 0)  # tail of the previous night
        if d in wanted and first <= noon < last and not spill:
            until = max(ends) if ends else (b.time() if d == b.date() else None)
            out.append({"id": f"lt:{int(float(f['id']))}-{d:%Y%m%d}", "name": base + (f" – {suburb}" if suburb else ""),
                        "venue": "", "address": ", ".join(x for x in (r.get("mainStreet"), suburb) if x),
                        "lat": lat, "lon": lon,
                        "start": datetime.combine(d, min(starts) if starts else dtime(12, 0), tzinfo=SYD), "url": url,
                        "info": "Road closures for a special event" + (f" · roads closed until {until:%H:%M}" if until else ""),
                        "timed": bool(starts), "fallback": True})
        d += timedelta(days=1)
    return out


def fetch_livetraffic(get_text, days, w) -> list[dict]:
    first, last = _window(days)
    feats = json.loads(get_text(URL))["features"]
    out = []
    for f in feats:
        try:
            out += _feature_items(f, set(days), first, last)
        except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, AttributeError) as e:
            log.warning("livetraffic: skipped malformed feature (%s)", clean(type(e).__name__))
    return out
