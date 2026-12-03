import http.client
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from taxi.net import SourceError, get_text, url_alive


class TestNet(unittest.TestCase):
    def test_error_message_hides_query(self):
        err = HTTPError("https://api.example.com/x?apikey=SECRET123", 401, "Unauthorized", {}, None)
        with patch("taxi.net.urllib.request.urlopen", side_effect=err):
            with self.assertRaises(SourceError) as e:
                get_text("https://api.example.com/x?apikey=SECRET123")
        self.assertNotIn("SECRET123", str(e.exception)); self.assertIn("401", str(e.exception))

    def test_url_alive(self):
        url = "https://example.com/x"
        for outcome, want in ((None, True), (HTTPError(url, 403, "Forbidden", {}, None), True),
                              (HTTPError(url, 404, "Not Found", {}, None), False),
                              (HTTPError(url, 410, "Gone", {}, None), False), (URLError("down"), False),
                              (TimeoutError(), False), (ConnectionResetError(), False), (http.client.RemoteDisconnected("x"), False)):
            with self.subTest(outcome=outcome), patch("taxi.net.urllib.request.urlopen", side_effect=outcome) as m:
                if outcome is None:
                    m.side_effect = None
                self.assertEqual(url_alive(url), want)
        with self.subTest(outcome="scheme-less"):
            self.assertFalse(url_alive("www.example.com/x"))


if __name__ == "__main__":
    unittest.main()
