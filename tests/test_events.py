import unittest
from datetime import date, datetime, timedelta

from taxi.model import SYD
from taxi.net import SourceError
from taxi.sources.events import fetch_austadiums, fetch_songkick, same_show, to_candidates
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
        self.assertEqual((items["sk:1003"]["timed"], items["sk:1003"]["start"]),
                         (False, datetime(2026, 11, 24, 12, 0, tzinfo=SYD)))  # date only: kept with a placeholder start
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
            self.assertEqual(len(fetch_songkick(flaky, DAYS, W)), 9)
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
        self.assertEqual(sorted(c.id for c in cs), ["au:concerts-78", "au:sport-501", "sk:1001", "sk:1003", "sk:1007", "sk:1010"])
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
        self.assertEqual((by["sk:1003"].timed, by["sk:1003"].info), (False, "Concert / rock · start time not announced"))
        self.assertTrue(by["sk:1001"].timed)

    def item(self, id_, name, venue, start, **kw):
        return {"id": id_, "name": name, "venue": venue, "address": "", "lat": None, "lon": None, "start": start,
                "url": "https://example.com/" + id_, "info": "Concert", "timed": True} | kw

    def test_same_show_at_two_venues_drops_only_a_venue_whose_own_calendar_lacks_it(self):
        d = datetime(2026, 11, 24, 19, 0, tzinfo=SYD)
        boyz = [self.item("ap:1", "Boyz II Men", "Afterpay Arena", d),
                self.item("sk:1", "Boyz II Men", "TikTok Entertainment Centre", d),
                self.item("tm:1", "BOYZ II MEN - The Hits Tour", "TikTok Entertainment Centre", d + timedelta(minutes=30))]
        other = self.item("icc:conf-20261124", "Big Conference", "ICC Sydney", d, timed=False)  # the ICC/TikTok calendar ran
        with self.assertLogs("taxi.sources.events", "WARNING") as lg:
            cs = to_candidates(boyz + [other], DAYS, TABLE, W)
        self.assertEqual([(c.id, c.venue) for c in cs if c.id != other["id"]], [("ap:1", "Afterpay Arena")])
        self.assertIn("keeping Afterpay Arena", lg.output[0])
        # without that calendar nothing proves either venue wrong: both stay (the web check decides)
        self.assertEqual(len(to_candidates(boyz, DAYS, TABLE, W)), 2)
        # two companies staging the same title: the Capitol has no calendar feed, so its show is kept
        nut = [self.item("oh:nut-20261124", "The Nutcracker", "Sydney Opera House", d),
               self.item("tm:2", "The Nutcracker", "Capitol Theatre", d)]
        self.assertEqual(sorted(c.venue for c in to_candidates(nut, DAYS, TABLE, W)), ["Capitol Theatre", "Sydney Opera House"])
        self.assertTrue(same_show("Hoodoo Gurus", "Hoodoo Gurus: Teenage Kicks"))
        self.assertFalse(same_show("Ebi", "Ebi Live"))  # one short word is too weak to call it the same show
        self.assertFalse(same_show("Sydney FC v Melbourne Victory", "Sydney FC v Perth Glory"))

    def test_known_only_and_road_closure_fallbacks(self):
        d = datetime(2026, 11, 24, 0, 0, tzinfo=SYD)
        arena = W["events"]["venues"]["Afterpay Arena"]
        items = [self.item("mt:1", "Pub Gig", "Tiny Bar", d.replace(hour=20), lat=-33.87, lon=151.2, known_only=True),
                 self.item("mt:2", "Arena Show", "Afterpay Arena", d.replace(hour=20), known_only=True),
                 # closure beside the arena on the same day: the listing already covers it
                 self.item("lt:1-a", "Concerts – Sydney Olympic Park", "", d, lat=arena["lat"] + 0.002, lon=arena["lon"],
                           timed=False, fallback=True),
                 # closure beside a known venue nothing else lists: kept, named by the venue table
                 self.item("lt:2-a", "Festival – Sydney", "", d, lat=W["events"]["venues"]["The Domain"]["lat"],
                           lon=W["events"]["venues"]["The Domain"]["lon"], timed=False, fallback=True),
                 # closure far from any known venue: dropped
                 self.item("lt:3-a", "Christmas Fair – Nowhere", "", d, lat=-33.95, lon=150.95, timed=False, fallback=True)]
        cs = {c.id: c for c in to_candidates(items, DAYS, TABLE, W)}
        self.assertEqual(sorted(cs), ["lt:2-a", "mt:2"])
        self.assertEqual((cs["lt:2-a"].venue, cs["lt:2-a"].start.hour, cs["lt:2-a"].timed), ("The Domain", 12, False))


if __name__ == "__main__":
    unittest.main()
