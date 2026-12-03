"""Sydney Airport late arrivals (keyless JSON, one request per day and terminal group; served about a week ahead)."""
import json
import logging
from datetime import datetime, time as dtime

from taxi.model import SYD
from taxi.net import SourceError, clean

URL = "https://www.sydneyairport.com.au/_a/flights/?date={d}&flightType=arrival&terminalType={t}"
PAGE = "https://www.sydneyairport.com.au/flights"
FROM, TO = "20:00", "23:59"
MIN_FLIGHTS = 5
GROUPS = (("int", "international", "international", "Sydney Airport T1"),
          ("dom", "domestic", "domestic", "Sydney Airport T2/T3"))
log = logging.getLogger(__name__)


def _physical(rows: list[dict]) -> list[dict]:
    """One row per landing: codeshares arrive merged in flightNumbers, but guard against repeated ids or
    the same flight number listed twice at the same time. Cancelled flights are dropped."""
    seen, nums, out = set(), set(), []
    for r in rows:
        key = {(r["scheduledTime"], n) for n in r.get("flightNumbers") or []}
        if (r.get("status") or "").lower() == "cancelled" or r.get("id") in seen or key & nums:
            continue
        seen.add(r.get("id"))
        nums |= key
        out.append(r)
    return out


def fetch_airport(get_text, days, w) -> list[dict]:
    out, failed = [], 0
    for d in days:
        for gid, terminal, label, venue in GROUPS:
            try:
                rows = json.loads(get_text(URL.format(d=d.isoformat(), t=terminal)))["flightData"]
                if not rows:
                    raise ValueError("no flights published yet")
                times = sorted(r["scheduledTime"] for r in _physical(rows) if FROM <= r["scheduledTime"] <= TO)
            except Exception as e:  # a day beyond the published week or a bad reply: skip that day only
                failed += 1
                log.info("airport: %s %s skipped (%s)", terminal, d, clean(str(e) or type(e).__name__))
                continue
            if len(times) >= MIN_FLIGHTS:
                out.append({"id": f"air:{gid}-{d:%Y%m%d}", "name": f"Sydney Airport {label} late arrivals", "venue": venue,
                            "address": "", "lat": None, "lon": None,
                            "start": datetime.combine(d, dtime.fromisoformat(times[0]), tzinfo=SYD), "url": PAGE,
                            "info": f"{len(times)} {label} flights land {times[0]}-{times[-1]} (last {times[-1]})", "timed": True})
    if days and failed == len(days) * len(GROUPS):
        raise SourceError("airport: every day failed")
    return out
