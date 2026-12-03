import logging
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from html import unescape

from taxi.claude import ClaudeError, extract_json
from taxi.estimate import apply_estimate, validate_estimate
from taxi.model import SYD, Candidate, slug

log = logging.getLogger(__name__)

OVERLAP_MIN = 60  # a found event starting this close to a known one in the same area is a duplicate
MAX_STR = 120
EVENT_KINDS = ("event", "race")
DISRUPTION_KINDS = ("trackwork", "strike")
_HM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _s(v) -> bool:
    return isinstance(v, str) and 1 <= len(v) <= MAX_STR


def _url(v) -> bool:
    return isinstance(v, str) and re.match(r"^https?://\S+$", v) is not None


def _day(v, days: set[date]) -> bool:
    try:
        return isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) is not None and date.fromisoformat(v) in days
    except ValueError:
        return False


def _hm(v) -> bool:
    return isinstance(v, str) and _HM.match(v) is not None


_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
NAME_MATCH = 0.6  # share of the event name's words that must appear on its source page
PAGE_MAX = 600_000
EVIDENCE_MAX = 400


READABLE_MIN = 200  # less text than this is a JavaScript shell or an error page: it cannot confirm or contradict anything
FETCH_TRIES = 2
_STRUCTURED = re.compile(r'(?is)<script[^>]+ld\+json[^>]*>(.*?)</script>|\b(?:content|title|alt|datetime)\s*=\s*"([^"]*)"')


def _page_text(html: str) -> str:
    """Visible text plus the places JavaScript-heavy sites still keep facts: JSON-LD, meta tags, datetime attributes."""
    html = html[:PAGE_MAX]
    extra = " ".join(a or b for a, b in _STRUCTURED.findall(html))
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html) + " " + extra)).lower()


def _mentions_date(text: str, d: date) -> bool:
    mon, abbr, day = _MONTHS[d.month - 1], _MONTHS[d.month - 1][:3], d.day
    names = f"(?:{mon}|{abbr})"
    ordinal = r"(?:st|nd|rd|th)?"
    pats = [rf"\b0?{day}{ordinal}\s+(?:of\s+)?{names}\b", rf"\b{names}\.?\s+0?{day}{ordinal}\b",
            rf"\b{d.isoformat()}(?!\d)", rf"\b0?{day}/0?{d.month}\b"]  # ISO may be followed by "T19:00"
    if any(re.search(p, text) for p in pats):
        return True
    for m in re.finditer(rf"\b(\d{{1,2}}){ordinal}\s*[–—-]\s*(\d{{1,2}}){ordinal}\s+(?:of\s+)?{names}\b", text):  # "23-25 November"
        if int(m[1]) <= day <= int(m[2]):
            return True
    return False


def _confirms(text: str, ev: dict) -> bool:
    """text names the event (most of its words) and mentions its date."""
    words = re.findall(r"[a-z0-9]+", ev["name"].lower())
    words = [x for x in words if len(x) >= 4] or words
    found = sum(x in text for x in words)
    return bool(words) and found / len(words) >= NAME_MATCH and _mentions_date(text, date.fromisoformat(ev["date"]))


def page_check(get_text: Callable[[str], str], ev: dict) -> bool | None:
    """True: the event's source page names the event and its date. False: a readable page that does not.
    None: no readable page (fetch kept failing, or a JavaScript shell with no facts in it)."""
    text = None
    for _ in range(FETCH_TRIES):  # one transient failure must not drop a real event
        try:
            text = _page_text(get_text(ev["source_url"]))
            break
        except Exception:
            continue
    if text is None or (len(text) < READABLE_MIN and not _confirms(text, ev)):
        return None
    return _confirms(text, ev)


def verify_event(get_text: Callable[[str], str], ev: dict) -> bool:
    """Keep an event when its page confirms it. When no page can be read, keep it only if the exact quote Claude
    copied from the page names the event and its date; a readable page that disagrees always drops it."""
    r = page_check(get_text, ev)
    if r is None:
        q = ev.get("evidence")
        r = isinstance(q, str) and 0 < len(q) <= EVIDENCE_MAX and _confirms(q.lower(), ev)
        log.info("gap-fill source page unreadable for %s; quoted evidence %s", ev["name"], "accepted" if r else "rejected")
    return r


def gapfill_prompt(venues: list[dict], days: list[date], known: list[str], area_names: list[str],
                   max_searches: int, language: str) -> str:
    return (
        "Find upcoming Sydney events and transport disruptions that matter to a taxi driver.\n\n"
        "Venues and where to see what is on:\n" + "\n".join(f"- {v['name']} | {v['what_on_url']}" for v in venues) + "\n\n"
        "Dates: " + ", ".join(d.isoformat() for d in days) + "\n\n"
        "Already known, skip these (venue | date):\n" + ("\n".join(f"- {k}" for k in known) or "- none") + "\n\n"
        "Allowed area names: " + ", ".join(area_names) + "\n\n"
        "Find (1) events at those venues expecting at least 500 people, (2) race meetings at the Sydney racecourses, "
        "and (3) Sydney train trackwork or transport strikes on those dates.\n"
        "The known events come from free concert and sport listings, which miss a lot, so also use web search (Google) to find "
        "the biggest events in Sydney on those dates at any venue: festivals, big conferences and expos, theatre, comedy, and "
        "stadium or arena events not already known. Expected attendance of 2000 or more is worth listing; use the real venue "
        "address and the closest allowed area.\n"
        "Every item needs a real source_url taken from the page it came from, and that page must itself state the event name and date. "
        "Never guess or infer a date, start time, venue or attendance that no page states; leave the item out when unsure. "
        "Cancelled or postponed events and past dates are not allowed. A few correct items beat many doubtful ones.\n"
        f"Use at most {max_searches} web searches or fetches in total.\n"
        f"Write wait and desc in {language}.\n"
        "Reply with the bare JSON object (no prose, no code fence): "
        "{\"events\": [...], \"disruptions\": [...]}\n"
        "Event: {\"name\", \"venue\", \"address\", \"area\", \"kind\": \"event\" or \"race\", \"date\": \"YYYY-MM-DD\", "
        "\"start\": \"HH:MM\", \"evidence\" (a short exact quote copied from the source page that contains the event name and its date), \"exit\": \"HH:MM\" (local time most of the crowd leaves), \"source_url\", "
        "\"median_age\", \"age_lo\", \"age_hi\", \"size\" (expected attendance), \"pays\" (share whose taxi an employer pays, 0 to 1), "
        "\"spend\" (spending power 0 to 1), \"wait\" (best nearby place for a taxi to wait), "
        "\"desc\" (one plain sentence for a taxi driver)}\n"
        "Disruption: {\"area\" (an allowed area name, or \"ALL\" for a strike only), \"date\", \"from\": \"HH:MM\", \"to\": \"HH:MM\" (same day), "
        "\"what\": \"trackwork\" or \"strike\", \"source_url\"}"
    )


def validate_event(obj: dict, days: set[date], area_names: set[str]) -> dict | None:
    if not isinstance(obj, dict):
        return None
    est = validate_estimate(obj)
    ok = (est is not None and all(_s(obj.get(k)) for k in ("name", "venue", "address")) and isinstance(obj.get("area"), str) and obj["area"] in area_names
          and obj.get("kind") in EVENT_KINDS and _day(obj.get("date"), days) and _hm(obj.get("start"))
          and _url(obj.get("source_url")))
    if not ok:
        return None
    ev = {k: obj[k] for k in ("name", "venue", "address", "area", "kind", "date", "start", "source_url")}
    if isinstance(obj.get("evidence"), str):
        ev["evidence"] = obj["evidence"][:EVIDENCE_MAX]
    return ev | est


def validate_disruption(obj: dict, days: set[date], area_names: set[str]) -> dict | None:
    if not isinstance(obj, dict):
        return None
    ok = (isinstance(obj.get("area"), str) and obj["area"] in area_names | {"ALL"} and _day(obj.get("date"), days) and _hm(obj.get("from"))
          and _hm(obj.get("to")) and obj["from"] <= obj["to"] and obj.get("what") in DISRUPTION_KINDS
          and (obj["area"] != "ALL" or obj["what"] == "strike")  # network-wide trackwork would boost every stop
          and _url(obj.get("source_url")))
    return {k: obj[k] for k in ("area", "date", "from", "to", "what", "source_url")} if ok else None


def event_to_candidate(ev: dict, t: dict) -> Candidate:
    h, m = map(int, ev["start"].split(":"))
    d = date.fromisoformat(ev["date"])
    lat, lon = t["areas"][ev["area"]]
    c = Candidate(id="gf:" + slug(f"{ev['venue']}-{ev['date']}-{ev['name']}")[:80], kind=ev["kind"], name=ev["name"],
                  venue=ev["venue"], address=ev["address"], area=ev["area"], lat=lat, lon=lon, source_url=ev["source_url"],
                  start=datetime(d.year, d.month, d.day, h, m, tzinfo=SYD))
    apply_estimate(c, ev)
    return c


def _overlaps(c: Candidate, others: list[Candidate]) -> bool:
    return any(o.id != c.id and o.area == c.area and o.start and abs(o.start - c.start) <= timedelta(minutes=OVERLAP_MIN)
               for o in others)


def _alive(alive: Callable[[str], bool], url: str) -> bool:
    try:
        return bool(alive(url))
    except Exception:  # a malformed URL from Claude must not stop the scan
        return False


def gapfill(call: Callable[[str], str] | None, venues: list[dict], days: list[date], existing: list[Candidate],
            t: dict, cache: dict, today: date, w: dict, language: str,
            alive: Callable[[str], bool], verify: Callable[[dict], bool] | None = None) -> tuple[list[Candidate], list[dict], str]:
    store = cache["gapfill"]
    disruptions: list[dict] = []
    status = "ok"

    def cached() -> list[Candidate]:
        return [event_to_candidate(v["event"], t) for v in store.values() if v["event"]["date"] >= today.isoformat()]

    if call is None:
        status = "skipped"
    elif cache.get("gapfill_ran") == today.isoformat():
        status = "cached"  # same-day re-run: the search is the costliest Claude call, so reuse today's result
    else:
        names = set(t["areas"])
        pool = existing + cached()
        known = sorted({f"{e.venue} | {e.start:%Y-%m-%d}" for e in pool if e.start})
        cw = w["claude"]
        try:
            obj = extract_json(call(gapfill_prompt(venues, days, known, sorted(names), cw["gapfill_max_searches"], language)))
            if not isinstance(obj, dict):
                raise ClaudeError("gap-fill reply was not an object")
        except ClaudeError as e:
            status, obj = f"error: {e}", {}
        events, dis = obj.get("events"), obj.get("disruptions")
        kept = 0
        for raw in events if isinstance(events, list) else []:
            ev = validate_event(raw, set(days), names)
            if ev is None:
                continue
            c = event_to_candidate(ev, t)
            if _overlaps(c, pool):
                continue
            if kept >= cw["gapfill_max_events"]:
                log.warning("gap-fill event cap reached; dropping the rest")
                break
            if not _alive(alive, ev["source_url"]):
                log.info("gap-fill event dropped, dead link: %s", ev["name"])
                continue
            if verify and not verify(ev):
                log.info("gap-fill event dropped, source page does not confirm name and date: %s", ev["name"])
                continue
            store[c.id] = {"event": ev, "seen": today.isoformat()}
            pool.append(c)
            kept += 1
        if status == "ok":
            cache["gapfill_ran"] = today.isoformat()
            cache["disruptions"] = ([d for d in (validate_disruption(x, set(days), names) for x in dis) if d]
                                    if isinstance(dis, list) else [])
    disruptions = [d for d in cache.get("disruptions", []) if d["date"] >= today.isoformat()]
    return [c for c in cached() if not _overlaps(c, existing)], disruptions, status
