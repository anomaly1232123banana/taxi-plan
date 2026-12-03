import http.client
import socket
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from taxi.net import SourceError, get_text, public_host, url_alive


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
            with self.subTest(outcome=outcome), patch("taxi.net.public_host", return_value=True),                     patch("taxi.net.urllib.request.urlopen", side_effect=outcome) as m:
                if outcome is None:
                    m.side_effect = None
                self.assertEqual(url_alive(url), want)
        with self.subTest(outcome="scheme-less"):
            self.assertFalse(url_alive("www.example.com/x"))
        with self.subTest(outcome="private"), patch("taxi.net.public_host", return_value=False),                 patch("taxi.net.urllib.request.urlopen") as m:
            self.assertFalse(url_alive("http://router.local/reboot"))
            m.assert_not_called()

    def test_public_host(self):
        def resolves(*ips):
            return patch("taxi.net.socket.getaddrinfo", return_value=[(None, None, None, "", (ip, 0)) for ip in ips])
        for ips, want in ((("93.184.216.34",), True), (("10.0.0.5",), False), (("127.0.0.1",), False),
                          (("169.254.169.254",), False), (("192.168.1.1",), False), (("::1",), False),
                          (("fe80::1%3",), False), (("93.184.216.34", "10.0.0.5"), False)):
            with self.subTest(ips=ips), resolves(*ips):
                self.assertEqual(public_host("https://x.example/p"), want)
        with patch("taxi.net.socket.getaddrinfo", side_effect=socket.gaierror("no such host")):
            self.assertFalse(public_host("https://nowhere.example/"))
        self.assertFalse(public_host("https:///no-host"))


if __name__ == "__main__":
    unittest.main()
