import unittest
from datetime import date, datetime
from unittest import mock

from taxi.model import SYD
from taxi.net import SourceError
from taxi.sources import arts
from taxi.sources.arts import _dates, _oh_ld_start, _robots_allow, fetch_icc, fetch_opera_house
from tests.helpers import ROOT

ROBOTS = ("User-agent: *\n# Disallow all\nDisallow: /\nAllow: /$\nAllow: /whats-on\nAllow: /on-the-steps\n"
          "Allow: /the-australian-ballet\nAllow: /sydney-symphony-orchestra\nAllow: /kids-families\nDisallow: /media/newsroom/\n")


def fx(name):
    return (ROOT / "tests" / "fixtures" / name).read_text(encoding="utf-8")


class OhGet:
    """Opera House routes: robots, list pages (page 0 only; later pages are empty), detail pages by path."""
    def __init__(self, robots=ROBOTS):
        self.urls, self.robots = [], robots
        self.detail = {"/on-the-steps/wolf-alice": "arts_oh_detail_wolf.html",
                       "/the-australian-ballet/2026-season/-the-nutcracker": "arts_oh_detail_nut.html",
                       "/sydney-symphony-orchestra/2026-season/harry-potter-philosophers-stone": "arts_oh_detail_ld.html"}

    def __call__(self, url):
        self.urls.append(url)
        path = url.removeprefix(arts.OH)
        if path == "/robots.txt":
            return self.robots
        if path.startswith("/whats-on?page="):
            return fx("arts_oh_list.html") if path.endswith("=0") else "<html></html>"
        return fx(self.detail[path])


DAYS = [date(2026, 12, d) for d in (4, 5, 7)]  # window: 4 Dec 00:00 to 8 Dec 03:00


class TestDates(unittest.TestCase):
    def test_formats(self):
        d = lambda *a: [date(*x) for x in a]
        self.assertEqual(_dates("4 Dec 2026"), d((2026, 12, 4)))
        self.assertEqual(_dates("11 - 12 DECEMBER 2026"), d((2026, 12, 11), (2026, 12, 12)))
        self.assertEqual(_dates("1 &amp; 3 Mar 2027"), d((2027, 3, 1), (2027, 3, 3)))
        self.assertEqual(_dates("6 Nov & 4 Dec 2026"), d((2026, 11, 6), (2026, 12, 4)))
        self.assertEqual(len(_dates("17 Dec 2026 – 3 Jan 2027")), 18)
        self.assertEqual(_dates("30 Dec – 2 Jan 2027")[0], date(2026, 12, 30))
        self.assertEqual(_dates("30 May - 02 June 2027")[-1], date(2027, 6, 2))
        with self.assertRaises(ValueError):
            _dates("Opening soon")

    def test_robots(self):
        self.assertTrue(_robots_allow(ROBOTS, "/whats-on"))
        self.assertTrue(_robots_allow(ROBOTS, "/on-the-steps/wolf-alice"))
        self.assertFalse(_robots_allow(ROBOTS, "/about-us"))
        self.assertFalse(_robots_allow(ROBOTS, "/media/newsroom/x"))


class TestOperaHouse(unittest.TestCase):
    def fetch(self, get=None):
        return {i["id"]: i for i in fetch_opera_house(get or OhGet(), DAYS, {})}

    def test_json_ld_start_is_utc(self):
        self.assertEqual(_oh_ld_start(fx("arts_oh_detail_ld.html")), datetime(2026, 12, 4, 18, 0, tzinfo=SYD))  # "07:00:00" = 6pm Sydney
        self.assertEqual(_oh_ld_start(fx("arts_oh_detail_nut.html")), datetime(2026, 12, 2, 19, 30, tzinfo=SYD))

    def test_big_rooms_only_and_contract(self):
        items = self.fetch()
        # kept rooms only: the Utzon Room card (Slampionship) and "Joan Sutherland Theatre Northern Foyer" are dropped,
        # Messiah (9-13 Dec) and Voices of Angels (10 Dec) are outside the window
        self.assertEqual(sorted({i["name"] for i in items.values()}), ["Harry Potter and the Philosopher’s Stone", "The Nutcracker", "Wolf Alice"])
        w = items["oh:wolf-alice-20261204"]
        self.assertEqual(set(w), {"id", "name", "venue", "address", "lat", "lon", "start", "url", "info", "timed"})
        self.assertEqual((w["venue"], w["info"], w["url"], w["timed"], w["lat"]),
                         ("Sydney Opera House Forecourt", "Concert · Forecourt", "https://www.sydneyoperahouse.com/on-the-steps/wolf-alice", True, None))
        self.assertEqual(w["start"], datetime(2026, 12, 4, 18, 0, tzinfo=SYD))
        self.assertEqual(items["oh:harry-potter-philosophers-stone-20261204"]["venue"], "Sydney Opera House")
        self.assertEqual(items["oh:harry-potter-philosophers-stone-20261204"]["info"], "Concert · Concert Hall")

    def test_multi_day_run_uses_the_per_day_table(self):
        items = self.fetch()
        nut = {k: v for k, v in items.items() if "nutcracker" in k}
        self.assertEqual(sorted(nut), ["oh:-the-nutcracker-20261204", "oh:-the-nutcracker-20261205", "oh:-the-nutcracker-20261207"])
        self.assertEqual([(v["start"].day, v["start"].hour, v["start"].minute, v["timed"]) for v in nut.values()],
                         [(4, 19, 30, True), (5, 19, 30, True), (7, 18, 30, True)])  # 5 Dec has a matinee too: the evening show counts

    def test_json_ld_only_page_times_its_day_and_leaves_the_rest_untimed(self):
        items = self.fetch()
        hp4, hp5 = items["oh:harry-potter-philosophers-stone-20261204"], items["oh:harry-potter-philosophers-stone-20261205"]
        self.assertEqual((hp4["start"], hp4["timed"]), (datetime(2026, 12, 4, 18, 0, tzinfo=SYD), True))
        self.assertEqual((hp5["start"], hp5["timed"]), (datetime(2026, 12, 5, 12, 0, tzinfo=SYD), False))

    def test_pages_until_an_empty_page_and_one_detail_fetch_per_event(self):
        get = OhGet()
        self.fetch(get)
        self.assertEqual(get.urls[:3], [arts.OH + "/robots.txt", arts.OH + "/whats-on?page=0", arts.OH + "/whats-on?page=1"])
        self.assertEqual(len(get.urls), 3 + 3)

    def test_detail_fetch_cap(self):
        get = OhGet()
        with mock.patch.object(arts, "OH_MAX_DETAILS", 1), self.assertLogs("taxi.sources.arts", "WARNING") as lg:
            items = self.fetch(get)
        self.assertEqual(len(get.urls), 3 + 1)
        self.assertIn("cap reached", lg.output[-1])
        self.assertTrue(items["oh:wolf-alice-20261204"]["timed"])
        n = items["oh:-the-nutcracker-20261204"]
        self.assertEqual((n["start"], n["timed"]), (datetime(2026, 12, 4, 12, 0, tzinfo=SYD), False))

    def test_robots_disallowed_event_pages_are_not_fetched(self):
        get = OhGet(ROBOTS.replace("Allow: /on-the-steps\n", ""))
        self.assertFalse([k for k in self.fetch(get) if "wolf" in k])
        self.assertNotIn(arts.OH + "/on-the-steps/wolf-alice", get.urls)

    def test_failures(self):
        with self.assertRaises(SourceError):
            fetch_opera_house(lambda u: (_ for _ in ()).throw(SourceError("down")), DAYS, {})
        with self.assertRaises(SourceError):
            fetch_opera_house(OhGet("User-agent: *\nDisallow: /\n"), DAYS, {})
        get = OhGet()

        def flaky(url):  # detail pages fail: items stay, times unknown
            if "/whats-on" in url or url.endswith("robots.txt"):
                return get(url)
            raise SourceError("HTTP 500")
        with self.assertLogs("taxi.sources.arts", "WARNING"):
            items = {i["id"]: i for i in fetch_opera_house(flaky, DAYS, {})}
        self.assertFalse(items["oh:wolf-alice-20261204"]["timed"])


class TestIcc(unittest.TestCase):
    DAYS = [date(2026, 12, d) for d in (4, 5, 7, 8, 9, 10, 11, 12)]

    def items(self):
        return {i["id"]: i for i in fetch_icc(lambda u: fx("arts_icc.html"), self.DAYS, {})}

    def test_list(self):
        items = self.items()
        # dropped: Boyz II Men (RELOCATED, no new venue given), Crocodile Dundee (CANCELLED), the 20-day exhibition,
        # the card with no date, and everything outside the window (13, 18 and 19 Dec)
        self.assertEqual(sorted(items), ["icc:ebi-live-20261205", "icc:strangers-friends-and-lovers-a-night-out-with-esther-perel-20261211",
                                         "icc:strangers-friends-and-lovers-a-night-out-with-esther-perel-20261212", "icc:the-2-johnnies-20261210"])
        e = items["icc:ebi-live-20261205"]
        self.assertEqual((e["name"], e["venue"], e["info"], e["timed"], e["start"], e["url"]),
                         ("Ebi Live", "TikTok Entertainment Centre", "Concert / Theatre", False, datetime(2026, 12, 5, 12, 0, tzinfo=SYD),
                          "https://tiktokentcent.com/event/ebi-live/"))
        self.assertEqual(set(e), {"id", "name", "venue", "address", "lat", "lon", "start", "url", "info", "timed"})

    def test_multi_day_split_venue_and_rescheduled_name(self):
        items = self.items()
        a, b = (items[f"icc:strangers-friends-and-lovers-a-night-out-with-esther-perel-202612{d}"] for d in (11, 12))
        self.assertEqual((a["venue"], a["start"].day, b["start"].day), ("ICC Sydney", 11, 12))
        self.assertEqual(items["icc:the-2-johnnies-20261210"]["name"], "The 2 Johnnies")  # RESCHEDULED is stripped, the show stays

    def test_pipe_in_a_real_title_is_kept(self):
        days = [date(2026, 12, 18)]
        items = fetch_icc(lambda u: fx("arts_icc.html"), days, {})
        self.assertEqual([i["name"] for i in items], ["HASAN HATES RONNY | RONNY HATES HASAN"])

    def test_page_failure_raises(self):
        with self.assertRaises(SourceError):
            fetch_icc(lambda u: (_ for _ in ()).throw(SourceError("down")), self.DAYS, {})


if __name__ == "__main__":
    unittest.main()
