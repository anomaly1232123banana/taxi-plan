import unittest
from datetime import date, datetime

from taxi.model import SYD
from taxi.sources.livetraffic import fetch_livetraffic
from tests.helpers import ROOT, W

DAYS = [date(2026, 12, d) for d in (4, 5, 7, 8, 9, 10)]  # Sunday 6 Dec is not worked


def fx(name):
    return (ROOT / "tests" / "fixtures" / name).read_text(encoding="utf-8")


class TestLiveTraffic(unittest.TestCase):
    def setUp(self):
        self.items = {i["id"]: i for i in fetch_livetraffic(lambda u: fx("lt_majorevent.json"), DAYS, W)}

    def test_ids_filters(self):
        self.assertEqual(sorted(self.items), ["lt:252375-20261205", "lt:294703-20261204", "lt:900001-20261208", "lt:900002-20261209"])
        # excluded: 294701 (29-day precinct entry), 290966 (Southern Highlands), 294711 (Sunday), 294455 (outside window);
        # the Christmas Fair's 6 Dec tail ends 01:00 so it is the night of 5 Dec, not a new day

    def test_untimed_item(self):
        i = self.items["lt:294703-20261204"]
        self.assertEqual((i["name"], i["venue"], i["address"], i["timed"], i["fallback"]),
                         ("Christmas Race Day – Randwick", "", i["address"], False, True))
        self.assertTrue(i["address"].endswith(", Randwick"))
        self.assertEqual(i["start"], datetime(2026, 12, 4, 12, 0, tzinfo=SYD))
        self.assertIn("roads closed until 19:30", i["info"])  # epoch ms converted with the Sydney zone (DST, UTC+11)
        self.assertEqual(i["url"], "https://www.livetraffic.com/")
        self.assertTrue(-34.1 < i["lat"] < -33.5 and 151 < i["lon"] < 151.5)

    def test_timed_from_period_and_advice(self):
        i = self.items["lt:900001-20261208"]
        self.assertEqual((i["timed"], i["start"], i["name"]), (True, datetime(2026, 12, 8, 17, 30, tzinfo=SYD), "Night Market – Newtown"))
        self.assertIn("until 23:00", i["info"])
        self.assertNotIn("?", i["url"])
        j = self.items["lt:900002-20261209"]
        self.assertEqual((j["timed"], j["start"]), (True, datetime(2026, 12, 9, 19, 0, tzinfo=SYD)))

    def test_every_item_is_fallback(self):
        self.assertTrue(all(i["fallback"] for i in self.items.values()))


if __name__ == "__main__":
    unittest.main()
