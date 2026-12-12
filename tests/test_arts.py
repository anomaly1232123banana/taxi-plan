import re
import unittest
from datetime import date, datetime, time as dtime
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

    @staticmethod
    def head(text):
        return f'<div class="post_meta"><h3 class="event_date">{text}</h3></div><p>Doors 6.00pm</p>'

    def test_header_times(self):
        self.assertEqual(arts._icc_times(self.head("SATURDAY 19 DECEMBER 2026, 3pm and 7:30pm")), [dtime(15), dtime(19, 30)])
        self.assertEqual(arts._icc_times(self.head("Friday 21 May 2027 8:00pm")), [dtime(20)])
        self.assertEqual(arts._icc_times(self.head("SUNDAY 14 MARCH 2027, 8.00PM")), [dtime(20)])
        self.assertEqual(arts._icc_times(self.head("SATURDAY 3 APRIL 2027")), [])  # "3 AP" is not a time
        self.assertEqual(arts._icc_times("<p>Show Start: 7.30pm</p>"), [])  # only the header counts

    def test_detail_times(self):
        pages = {"https://tiktokentcent.com/event/ebi-live/": self.head("SATURDAY 5 DECEMBER 2026, 2pm & 8:00pm"),
                 "https://iccsydney.com.au/events/strangers-friends-and-lovers-a-night-out-with-esther-perel/":
                     self.head("FRIDAY 11 - SATURDAY 12 DECEMBER 2026, 6pm and 8pm")}

        def get(u):
            if u in pages:
                return pages[u]
            if "the-2-johnnies" in u:
                raise SourceError("HTTP 500")
            return fx("arts_icc.html")
        with self.assertLogs("taxi.sources.arts", "WARNING"):
            items = {i["id"]: i for i in fetch_icc(get, self.DAYS, {})}
        e = items["icc:ebi-live-20261205"]
        self.assertEqual((e["timed"], e["start"]), (True, datetime(2026, 12, 5, 20, 0, tzinfo=SYD)))  # the latest session
        self.assertFalse(items["icc:strangers-friends-and-lovers-a-night-out-with-esther-perel-20261211"]["timed"])  # which day is which?
        self.assertFalse(items["icc:the-2-johnnies-20261210"]["timed"])  # detail failed: still listed, untimed

    def test_opening_hours_are_not_a_start(self):
        self.assertEqual(arts._icc_times(self.head("SATURDAY 6 MARCH 2027, 10am - 5pm")), [])
        self.assertEqual(arts._icc_times(self.head("SATURDAY 6 MARCH 2027, 10am to 5:30pm")), [])


class TestIccSeen(unittest.TestCase):
    """The ICC list drops an event once its run has started; fetch_icc(seen=...) keeps the rest of the run."""
    SLUG = "strangers-friends-and-lovers-a-night-out-with-esther-perel"

    def setUp(self):
        import tempfile
        from pathlib import Path
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "cache" / "icc_seen.json"
        self.full = fx("arts_icc.html")

    def without(self, *slugs, cancel=()):
        """The list page with these cards removed, and these cards marked CANCELLED."""
        html = self.full
        for s in slugs:
            html = re.sub(rf'(?s)<article\b(?:(?!</article>).)*/{s}/(?:(?!</article>).)*</article>', "", html)
        for s in cancel:
            html = re.sub(rf'(/{s}/">[^<]*)</a></h2>', r"\1 | CANCELLED</a></h2>", html)
        return html

    def esther(self, html, *days):
        return sorted(i["id"][-8:] for i in fetch_icc(lambda u: html, [date(2026, 12, d) for d in days], {}, seen=self.path)
                      if self.SLUG in i["id"])

    def test_started_run_comes_back_after_gap_day_reruns(self):
        self.esther(self.full, 4, 5)  # far ahead: the whole run is saved, not only the days in the window
        gone = self.without(self.SLUG)
        self.assertNotEqual(gone, self.full)
        self.assertEqual(self.esther(gone, 11, 12), ["20261211", "20261212"])
        self.assertEqual(self.esther(gone, 12), ["20261212"])
        self.assertEqual(self.esther(gone, 12), ["20261212"])  # a rerun the same day keeps it
        self.assertEqual(self.esther(gone, 14), [])  # over

    def test_cancelled_or_pulled_is_not_brought_back(self):
        self.esther(self.full, 4, 5)
        self.assertEqual(self.esther(self.without(cancel=[self.SLUG]), 11, 12), [])
        self.esther(self.full, 4, 5)
        self.assertEqual(self.esther(self.without(self.SLUG), 10, 11, 12), [])  # vanished before it started

    def test_bad_or_locked_file(self):
        self.path.parent.mkdir()
        self.path.write_text("not json", "utf-8")
        with self.assertLogs("taxi.sources.arts", "WARNING"):
            self.assertEqual(self.esther(self.full, 11, 12), ["20261211", "20261212"])
        saved = self.path.read_text("utf-8")
        self.assertIn(self.SLUG, saved)  # started again
        with mock.patch.object(type(self.path), "read_text", side_effect=PermissionError), \
                self.assertLogs("taxi.sources.arts", "WARNING"):
            self.assertEqual(self.esther(self.without(self.SLUG), 12), [])
        self.assertEqual(self.path.read_text("utf-8"), saved)  # unreadable is not overwritten


if __name__ == "__main__":
    unittest.main()
