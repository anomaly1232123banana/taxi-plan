import json
import unittest
from datetime import date, datetime

from taxi.model import SYD
from taxi.net import SourceError
from taxi.sources.airport import fetch_airport
from tests.helpers import ROOT, W

D = date(2026, 12, 4)


def fx(name):
    return (ROOT / "tests" / "fixtures" / name).read_text(encoding="utf-8")


def served(url):
    return fx("air_domestic.json" if "terminalType=domestic" in url else "air_international.json")


class TestAirport(unittest.TestCase):
    def test_counts_dedupes_and_threshold(self):
        items = fetch_airport(served, [D], W)
        self.assertEqual([i["id"] for i in items], ["air:int-20261204"])  # domestic has 2 late arrivals: below 5
        i = items[0]
        # 20:05 20:30 21:10 22:30 23:40 = 5; the repeated NZ101 row and the cancelled 22:00 are not counted
        self.assertEqual(i["info"], "5 international flights land 20:05-23:40 (last 23:40)")
        self.assertEqual((i["venue"], i["start"], i["timed"], i["lat"]), ("Sydney Airport T1", datetime(2026, 12, 4, 20, 5, tzinfo=SYD), True, None))

    def test_failed_day_skipped_and_all_fail_raises(self):
        def get(url):
            if "2026-12-11" in url:
                raise SourceError("www.sydneyairport.com.au: HTTP 400")
            return served(url)
        with self.assertLogs("taxi.sources.airport", "INFO"):
            self.assertEqual(len(fetch_airport(get, [D, date(2026, 12, 11)], W)), 1)
        empty = json.dumps({"flightData": []})  # days beyond the published week come back empty
        with self.assertRaises(SourceError), self.assertLogs("taxi.sources.airport", "INFO"):
            fetch_airport(lambda u: empty, [D], W)


if __name__ == "__main__":
    unittest.main()
