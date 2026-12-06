import datetime as dt
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from tidepoolsync.status import StatusChecker, make_handler

NOW = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc)


def ago(minutes):
    return lambda: NOW - dt.timedelta(minutes=minutes)


def boom():
    raise OSError("connection refused")


class StatusTests(unittest.TestCase):
    def serve(self, nightscout, tidepool):
        checker = StatusChecker(nightscout, tidepool, stale_minutes=60, stuck_minutes=20, now=lambda: NOW)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(checker))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return "http://127.0.0.1:%d" % server.server_address[1]

    def get(self, url):
        try:
            with urllib.request.urlopen(url) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def check(self, nightscout, tidepool, state, code, *texts):
        url = self.serve(nightscout, tidepool)
        status, body = self.get(url + "/status.json")
        self.assertEqual((status, json.loads(body)["state"]), (code, state))
        page = self.get(url + "/")[1]
        for text in texts:
            self.assertIn(text, page)

    def test_ok(self):
        # normal: Nightscout a few minutes behind Tidepool, which is ~15 min behind the pump
        self.check(ago(18), ago(15), "ok", 200, "Syncing", "Newest in Tidepool", "15 min ago", "18 min ago")

    def test_stuck_when_tidepool_has_newer_data(self):
        # e.g. the worker's Tidepool session was rejected (403) for the last hour
        self.check(ago(75), ago(14), "stuck", 503, "Sync stuck", "Check the worker&#x27;s logs")

    def test_stuck_when_nothing_ever_uploaded(self):
        self.check(lambda: None, ago(10), "stuck", 503, "Sync stuck", "nothing yet")

    def test_waiting_for_pump_data(self):
        # phone out of signal: neither side has anything new, but the sync is fine
        self.check(ago(185), ago(180), "behind", 200, "Waiting for pump data", "3.0 hours ago")

    def test_nothing_recent_in_tidepool(self):
        self.check(ago(30), lambda: None, "behind", 200, "Waiting for pump data", "over 3 hours ago")

    def test_tidepool_unreachable(self):
        self.check(ago(10), boom, "error", 503, "Can&#x27;t reach Tidepool")

    def test_nightscout_unreachable(self):
        self.check(boom, ago(10), "error", 503, "Can&#x27;t reach Nightscout")

    def test_result_is_cached(self):
        calls = []
        checker = StatusChecker(lambda: NOW, lambda: calls.append(1) or NOW, stale_minutes=60, now=lambda: NOW)
        checker.status()
        checker.status()
        self.assertEqual(len(calls), 1)

    def test_refreshes_every_five_minutes(self):
        page = self.get(self.serve(ago(1), ago(1)) + "/")[1]
        self.assertIn('content="300"', page)
        self.assertIn("refreshes every 5 minutes", page)

    def test_security_headers(self):
        with urllib.request.urlopen(self.serve(ago(1), ago(1)) + "/") as r:
            self.assertIn("default-src 'none'", r.headers["Content-Security-Policy"])
            self.assertEqual(r.headers["X-Robots-Tag"], "noindex, nofollow")
            self.assertEqual(r.headers["X-Frame-Options"], "DENY")

    def test_unknown_path(self):
        self.assertEqual(self.get(self.serve(ago(1), ago(1)) + "/nope")[0], 404)


if __name__ == "__main__":
    unittest.main()
