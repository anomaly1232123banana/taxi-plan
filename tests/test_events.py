import unittest
from datetime import date, datetime

from taxi.model import SYD
from taxi.net import SourceError
from taxi.sources.events import fetch_austadiums, fetch_songkick, to_candidates
from tests.helpers import ROOT, TABLE, W

DAYS = [date(2026, 11, d) for d in (23, 24, 25, 26, 27)]


def fx(name):
    return (ROOT / "tests" / "fixtures" / name).read_text(encoding="utf-8")


class FakeGet:
    def __init__(self, body):
        self.body, self.urls = body, []

    def __call__(self, url):
        self.urls.append(url)
        return self.body


class TestEvents(unittest.TestCase):
    def songkick(self):
        with self.assertLogs("taxi.sources.events", "WARNING") as lg:  # the event with no location
            items = fetch_songkick(FakeGet(fx("songkick.html")), DAYS, W)
        self.assertEqual(len(lg.records), 1)
        return items

    def test_songkick_parse(self):
        items = {i["id"]: i for i in self.songkick()}
        self.assertNotIn("sk:1002", items)  # cancelled
        self.assertNotIn("sk:1003", items)  # no start time
        i = items["sk:1007"]
        self.assertEqual((i["name"], i["venue"], i["address"], i["info"]),
                         ("Indie Band", "Oxford Art Factory", "38-46 Oxford St, Sydney", "Concert / indie / pop"))
        self.assertEqual((i["start"], i["url"]), (datetime(2026, 11, 26, 20, 0, tzinfo=SYD), "https://www.songkick.com/concerts/1007-x"))

    def test_songkick_stops_paging_past_window_and_keeps_pages_on_later_failure(self):
        get = FakeGet(fx("songkick.html"))
        with self.assertLogs("taxi.sources.events", "WARNING"):
            fetch_songkick(get, DAYS, W)
        self.assertEqual(get.urls, ["https://www.songkick.com/metro-areas/26794-australia-sydney?page=1"])
        page1 = fx("songkick.html").replace("2026-12-01", "2026-11-27")  # nothing past the window: page 2 is needed

        def flaky(url):
            if url.endswith("page=1"):
                return page1
            raise SourceError("www.songkick.com: HTTP 429")
        with self.assertLogs("taxi.sources.events", "WARNING") as lg:
            self.assertEqual(len(fetch_songkick(flaky, DAYS, W)), 8)
        self.assertIn("page 2 failed", lg.output[-1])
        with self.assertRaises(SourceError):
            fetch_songkick(lambda u: (_ for _ in ()).throw(SourceError("down")), DAYS, W)

    def test_austadiums_parse(self):
        items = fetch_austadiums(lambda u: fx("austadiums.html"), DAYS, W)
        by = {i["id"]: i for i in items}
        s = by["au:sport-501"]
        self.assertEqual((s["name"], s["venue"], s["info"], s["timed"], s["start"]),
                         ("Sydney FC v Melbourne Victory", "Allianz Stadium", "A-League", True, datetime(2026, 11, 26, 19, 40, tzinfo=SYD)))
        self.assertEqual(s["url"], "https://www.austadiums.com/sport/event/501")
        self.assertEqual((by["au:concerts-78"]["info"], by["au:concerts-78"]["timed"]), ("Stadium concert", False))

    def test_to_candidates_filters_dedupes_and_places_venues(self):
        items = self.songkick() + fetch_austadiums(lambda u: fx("austadiums.html"), DAYS, W)
        with self.assertLogs("taxi.sources.events", "INFO") as lg:
            cs = to_candidates(items, DAYS, TABLE, W)
        # dropped: far away (1004), morning (1005), parking/VIP junk (1006), past the window (1009),
        # unknown venue (502), the Austadiums copy of the Songkick show (77), the repeated listing of 501
        # 1010 has no coordinates but its venue does on another listing; 1011's venue cannot be placed
        self.assertEqual(sorted(c.id for c in cs), ["au:concerts-78", "au:sport-501", "sk:1001", "sk:1007", "sk:1010"])
        self.assertIn("Mystery Oval", "\n".join(lg.output))
        self.assertIn("Nowhere Bar", "\n".join(lg.output))
        by = {c.id: c for c in cs}
        rock = by["sk:1001"]  # Songkick's messy venue name and coordinates are replaced by the venue table's
        self.assertEqual((rock.venue, rock.address, rock.area, rock.lat), ("Afterpay Arena", W["events"]["venues"]["Afterpay Arena"]["address"],
                                                                          "Olympic Park", W["events"]["venues"]["Afterpay Arena"]["lat"]))
        self.assertEqual((rock.start, rock.info), (datetime(2026, 11, 25, 19, 30, tzinfo=SYD), "Concert / rock"))
        self.assertEqual(by["au:sport-501"].area, "CBD")  # Moore Park is closest to CBD in the test table
        self.assertEqual(by["au:concerts-78"].info, "Stadium concert · start time not announced")
        self.assertEqual(by["sk:1007"].address, "38-46 Oxford St, Sydney")
        self.assertEqual((by["sk:1010"].lat, by["sk:1010"].address, by["sk:1010"].area), (by["sk:1007"].lat, "Sydney", "CBD"))


if __name__ == "__main__":
    unittest.main()
