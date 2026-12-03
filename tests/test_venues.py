import json
import unittest
from datetime import date, datetime

from taxi.model import SYD
from taxi.net import SourceError
from taxi.sources.venues import fetch_afterpay, fetch_showground, fetch_venuesnsw
from tests.helpers import ROOT, W

DAYS = [date(2026, 12, d) for d in (4, 5, 7, 8, 9, 10)]


def fx(name):
    return (ROOT / "tests" / "fixtures" / name).read_text(encoding="utf-8")


def at(*a):
    return datetime(*a, tzinfo=SYD)


class TestVenues(unittest.TestCase):
    def nsw(self, days=DAYS):
        return fetch_venuesnsw(lambda u: fx("venues_nsw.html"), days, W)

    def test_venuesnsw_parse_year_multiday_and_long_runs(self):
        by = {i["id"]: i for i in self.nsw()}
        # Harry Styles Dec 12/13 are outside the window; the Sheffield Shield run Thu Dec 3 - Sun Dec 6 splits per day
        s = by["vn:scg-sheffield_shield_26_nsw_v_western_australia-20261204"]
        self.assertEqual((s["venue"], s["start"], s["timed"], s["info"]), ("Sydney Cricket Ground", at(2026, 12, 4, 10, 30), True, "Sheffield Shield"))
        self.assertEqual(s["url"], "https://www.sydneycricketground.com.au/events/sheffield_shield_26_nsw_v_western_australia")
        self.assertNotIn("vn:scg-sheffield_shield_26_nsw_v_western_australia-20261203", by)  # before the window
        self.assertIn("vn:allianz-n2026_27_a_league_men_mw7_sydney_fc_v_victory-20261206", {i["id"] for i in self.nsw([date(2026, 12, 6)])})
        self.assertFalse([i for i in by if "afl_round_18" in i])  # a 7-day TBC window is not a crowd peak
        self.assertEqual({i["venue"] for i in by.values()}, {"Sydney Cricket Ground", "Accor Stadium", "Allianz Stadium", "CommBank Stadium"})

    def test_venuesnsw_concert_info_and_year_rollover(self):
        got = fetch_venuesnsw(lambda u: fx("venues_nsw.html"), [date(2026, 12, 12), date(2026, 12, 13)], W)
        h = {i["id"]: i for i in got if "harry_styles" in i["id"] and i["id"].startswith("vn:accor")}
        self.assertEqual(len(h), 2)
        i = h["vn:accor-harry_styles_together_together_tour_2026-20261212"]
        self.assertEqual((i["name"], i["info"], i["start"], i["lat"], i["address"]), ("Harry Styles: Together, Together Tour 2026", "Concert", at(2026, 12, 12, 17, 0), None, ""))
        got = fetch_venuesnsw(lambda u: fx("venues_nsw.html"), [date(2026, 12, 30), date(2027, 1, 4), date(2027, 1, 5), date(2027, 1, 6)], W)
        test = sorted(i["start"] for i in got if "new_year_s_test" in i["id"] and i["id"].startswith("vn:scg"))
        self.assertEqual(test, [at(2027, 1, 4, 10, 30), at(2027, 1, 5, 10, 30), at(2027, 1, 6, 10, 30)])
        self.assertEqual({i["name"] for i in got if "new_year_s_test" in i["id"]}, {"New Year's Pink Test: Australia v New Zealand Day 1-3"})  # entity decoded

    def test_venuesnsw_one_site_failing_is_survivable_all_failing_raises(self):
        def flaky(url):
            if "allianz" in url:
                raise SourceError("www.allianzstadium.com.au: HTTP 500")
            return fx("venues_nsw.html")
        with self.assertLogs("taxi.sources.venues", "WARNING") as lg:
            got = fetch_venuesnsw(flaky, DAYS, W)
        self.assertIn("allianzstadium.com.au failed", lg.output[0])
        self.assertTrue(got and not any(i["venue"] == "Allianz Stadium" for i in got))
        with self.assertRaises(SourceError):
            fetch_venuesnsw(lambda u: (_ for _ in ()).throw(SourceError("down")), DAYS, W)

    def test_afterpay_times_multiday_entities_and_long_runs(self):
        with self.assertLogs("taxi.sources.venues", "WARNING") as lg:  # "dates": "TBC"
            items = fetch_afterpay(lambda u: fx("venues_afterpay.json"), DAYS, W)
        self.assertEqual(len(lg.records), 1)
        by = {i["id"]: i for i in items}
        self.assertEqual(sorted(by), ["ap:52624-20261205", "ap:52884-20261204", "ap:53054-20261209", "ap:53054-20261210"])
        self.assertEqual((by["ap:52884-20261204"]["timed"], by["ap:52884-20261204"]["start"]), (False, at(2026, 12, 4, 12, 0)))  # only doors/box office listed
        g = by["ap:52624-20261205"]
        self.assertEqual((g["start"], g["timed"], g["venue"], g["url"]), (at(2026, 12, 5, 20, 0), True, "Afterpay Arena", "https://afterpayarena.com.au/event/gabriel-iglesias"))
        self.assertEqual(by["ap:53054-20261210"]["start"], at(2026, 12, 10, 19, 0))
        with self.assertLogs("taxi.sources.venues", "WARNING"):
            ents = fetch_afterpay(lambda u: fx("venues_afterpay.json"), [date(2027, 3, 25)], W)
        self.assertEqual([i["name"] for i in ents], ["Brooks & Dunn"])
        with self.assertLogs("taxi.sources.venues", "WARNING"):  # Netball World Cup runs 12 days
            self.assertFalse([i for i in fetch_afterpay(lambda u: fx("venues_afterpay.json"), [date(2027, 8, 30)], W)])
        with self.assertRaises(ValueError):
            fetch_afterpay(lambda u: "not json", DAYS, W)

    def test_showground_dates_venues_capacity_and_untimed(self):
        page = fx("venues_showground.json")

        def get(url):
            return page if url.endswith("page=1") else json.dumps({"data": []})
        items = fetch_showground(get, DAYS, W)
        by = {i["id"]: i for i in items}
        self.assertEqual(sorted(by), ["sg:30260-20261205", "sg:30260-20261206", "sg:30674-20261205"])  # the window spans min..max day
        o = by["sg:30260-20261205"]
        self.assertEqual((o["venue"], o["info"], o["timed"], o["start"]), ("Sydney Showground", "Expo · capacity 7000", False, at(2026, 12, 5, 12, 0)))
        self.assertEqual((by["sg:30674-20261205"]["venue"], by["sg:30674-20261205"]["info"]), ("Sydney Showground", "Festival"))
        self.assertTrue(all("?" not in i["url"] for i in items))  # tracking query dropped
        self.assertFalse([i for i in items if i["name"].startswith(("Top Secret", "Guns"))])  # exhibition run / out of window

    def test_showground_engie_range_and_paging(self):
        urls = []

        def get(url):
            urls.append(url)
            return fx("venues_showground.json")
        items = fetch_showground(get, [date(2026, 12, 14)], W)
        self.assertEqual(len(urls), 6)  # capped
        g = [i for i in items if i["name"].startswith("Guns")]
        self.assertEqual((g[0]["venue"], g[0]["info"]), ("Engie Stadium", "Concert · capacity 46500"))
        r = fetch_showground(lambda u: fx("venues_showground.json"), [date(2027, 5, 15), date(2027, 5, 16)], W)
        self.assertEqual(sorted(i["start"].day for i in r if i["name"] == "Wekfest Australia"), [15, 15, 15, 15, 15, 15, 16, 16, 16, 16, 16, 16])
        with self.assertRaises(SourceError):
            fetch_showground(lambda u: (_ for _ in ()).throw(SourceError("down")), DAYS, W)


if __name__ == "__main__":
    unittest.main()
