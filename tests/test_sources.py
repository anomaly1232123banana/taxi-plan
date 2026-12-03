import json
import unittest
from datetime import date, datetime

from taxi.model import SYD, working_days
from taxi.net import SourceError
from taxi.sources.weather import fetch_rain, rain_hours
from tests.helpers import ROOT, S, W

DAYS = working_days(date(2026, 11, 23))


def read(name):
    return (ROOT / "tests" / "fixtures" / name).read_text(encoding="utf-8")


def row(ship, when, berth="Overseas Passenger Terminal"):
    return ('<table class="cols-6"><tr><td class="views-field views-field-vessel-name">%s</td>'
            '<td class="views-field views-field-departure-time">%s</td>'
            '<td class="views-field views-field-berth">%s</td></tr></table>' % (ship, when, berth))


class TestSources(unittest.TestCase):
    def test_rain_hours(self):
        data = {"hourly": {"time": ["2026-11-23T18:00", "2026-11-23T19:00", "2026-11-23T20:00"],
                           "precipitation_probability": [70, 10, 40], "precipitation": [0.1, 0.6, 0.2]}}
        self.assertEqual(rain_hours(data, W), {"2026-11-23T18", "2026-11-23T19"})
        self.assertEqual(fetch_rain(lambda u: json.dumps(data), W), {"2026-11-23T18", "2026-11-23T19"})


if __name__ == "__main__":
    unittest.main()
