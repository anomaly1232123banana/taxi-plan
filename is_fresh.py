"""Exit 0 if site/plan.json was generated today (Sydney) and is healthy, else 1. Same test as the freshness workflow."""
import json
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

syd = ZoneInfo("Australia/Sydney")
try:
    plan = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "site/plan.json", encoding="utf-8"))
    made = datetime.fromisoformat(plan["generated_at"]).astimezone(syd).date()
    ok = made == datetime.now(syd).date() and plan["status"] in ("ok", "partial")
except (OSError, ValueError, KeyError):
    ok = False  # unreadable plan counts as stale, so the scan runs
sys.exit(0 if ok else 1)
