import unittest
from datetime import date, datetime

from taxi.model import SYD
from taxi.net import SourceError
from taxi.sources.tickets import fetch_moshtix, fetch_ticketmaster
from tests.helpers import ROOT, W

DAYS = [date(2026, 12, d) for d in (4, 5, 6, 7, 8, 9, 10)]
LOG = "taxi.sources.tickets"


def fx(name):
    return (ROOT / "tests" / "fixtures" / name).read_text(encoding="utf-8")


class FakeGet:
    def __init__(self, body):
        self.body, self.urls = body, []

    def __call__(self, url):
        self.urls.append(url)
        return self.body


def flaky(page1):
    def get(url):
        if url.endswith("age=1"):
            return page1
        raise SourceError("down: HTTP 429")
    return get


class TestTicketmaster(unittest.TestCase):
    def items(self):
        with self.assertLogs(LOG, "WARNING") as lg:  # the event with no location
            items = fetch_ticketmaster(FakeGet(fx("ticketmaster.html")), DAYS, W)
        self.assertEqual(len(lg.records), 1)
        return {i["id"]: i for i in items}

    def test_parse(self):
        by = self.items()
        self.assertEqual(len(by), 4)  # cancelled, VIC, malformed, and post-window dropped
        i = next(i for i in by.values() if i["name"] == "A Beautiful Noise")
        self.assertEqual((i["venue"], i["address"], i["info"], i["timed"], i["start"]),
                         ("Sydney Lyric", i["address"], "Theatre", True,
                          datetime(2026, 12, 5, 14, 0, tzinfo=SYD)))
        self.assertTrue(i["id"].startswith("tm:") and i["url"].startswith("https://www.ticketmaster.com.au/") and i["address"].endswith("Pyrmont") and "?" not in i["url"])
        self.assertIsInstance(i["lat"], float)
        self.assertNotIn("known_only", i)
        self.assertEqual(set(i), {"id", "name", "venue", "address", "lat", "lon", "start", "url", "info", "timed"})

    def test_time_from_description_and_date_only(self):
        by = {i["name"]: i for i in self.items().values()}
        m = next(i for n, i in by.items() if n.startswith("Ministry"))
        self.assertEqual((m["start"], m["timed"], m["info"]), (datetime(2026, 12, 5, 14, 0, tzinfo=SYD), True, "Concert"))
        h = by["Harry Potter: The Exhibition"]
        self.assertEqual((h["start"], h["timed"]), (datetime(2026, 12, 5, 12, 0, tzinfo=SYD), False))
        self.assertNotIn("LATE0001", " ".join(by[n]["id"] for n in by))
        self.assertFalse(any(i["id"].endswith("CANCELLED1") for i in by.values()))

    def test_paging(self):
        get = FakeGet(fx("ticketmaster.html"))
        with self.assertLogs(LOG, "WARNING"):
            fetch_ticketmaster(get, DAYS, W)
        self.assertEqual(get.urls, ["https://www.ticketmaster.com.au/discover/sydney?page=1"])  # a 20 Dec event: stop
        page1 = fx("ticketmaster.html").replace("2026-12-20", "2026-12-06")
        with self.assertLogs(LOG, "WARNING") as lg:
            self.assertEqual(len(fetch_ticketmaster(flaky(page1), DAYS, W)), 5)
        self.assertIn("page 2 failed", lg.output[-1])
        with self.assertRaises(SourceError):
            fetch_ticketmaster(lambda u: (_ for _ in ()).throw(SourceError("down")), DAYS, W)


class TestMoshtix(unittest.TestCase):
    def items(self):
        return {i["id"]: i for i in fetch_moshtix(FakeGet(fx("moshtix.html")), DAYS, W)}

    def test_parse(self):
        by = self.items()
        # dropped: "Around Australia", VIC, cancelled, before and after the window
        self.assertEqual(sorted(i["name"] for i in by.values()), ["Karnivool", "Zoe Kemp And Friends [FREE ENTRY]"])
        i = by["mt:200826"]
        self.assertEqual((i["venue"], i["address"], i["info"], i["timed"], i["known_only"], i["lat"]),
                         ("Hotel Brunswick, Brunswick Heads", "Mullumbimbi St, Brunswick Heads", "Concert", True, True, None))
        self.assertEqual((i["start"], i["url"]), (datetime(2026, 12, 4, 18, 0, tzinfo=SYD), "https://www.moshtix.com.au/v2/event/karnivool/200826"))

    def test_paging(self):
        get = FakeGet(fx("moshtix.html"))
        fetch_moshtix(get, DAYS, W)
        self.assertEqual(len(get.urls), 1)  # a stale page-1 start does not stop paging, a late one does
        page1 = fx("moshtix.html").replace("2026-12-20", "2026-12-06")
        with self.assertLogs(LOG, "WARNING") as lg:
            self.assertEqual(len(fetch_moshtix(flaky(page1), DAYS, W)), 3)
        self.assertIn("page 2 failed", lg.output[-1])
        with self.assertRaises(SourceError):
            fetch_moshtix(lambda u: (_ for _ in ()).throw(SourceError("down")), DAYS, W)


if __name__ == "__main__":
    unittest.main()
