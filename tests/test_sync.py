"""End-to-end test against a local fake Tidepool + Nightscout HTTP server."""
import base64
import datetime as dt
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from tidepoolsync.config import ALL_FEATURES, Config
from tidepoolsync.convert import parse_time
from tidepoolsync.nightscout import NightscoutClient
from tidepoolsync.sync import Syncer
from tidepoolsync.tidepool import TidepoolClient

NS_TOKEN = "tidepoolsync-0123456789abcdef"
TOKEN = "session-abc"

TIDEPOOL_DATA = [
    {"id": "c1", "type": "cbg", "time": "2024-03-01T12:00:00.000Z", "value": 5.55, "units": "mmol/L"},
    {"id": "c2", "type": "cbg", "time": "2024-03-01T12:05:00.000Z", "value": 5.6, "units": "mmol/L"},
    {"id": "c3", "type": "cbg", "time": "2024-03-05T12:00:00.000Z", "value": 7.0, "units": "mmol/L"},
    {"id": "b1", "type": "bolus", "subType": "normal", "normal": 3, "time": "2024-03-01T12:30:00.000Z"},
    {"id": "w1", "type": "wizard", "bolus": "b1", "carbInput": 30, "time": "2024-03-01T12:30:00.000Z"},
    {"id": "ba1", "type": "basal", "deliveryType": "scheduled", "rate": 0.9, "duration": 3600000,
     "time": "2024-03-01T12:00:00.000Z"},
    {"id": "ps1", "type": "pumpSettings", "time": "2024-03-01T00:00:00.000Z", "activeSchedule": "Default",
     "units": {"bg": "mg/dL"}, "basalSchedules": {"Default": [{"start": 0, "rate": 0.9}]},
     "carbRatio": [{"start": 0, "amount": 10}], "insulinSensitivity": [{"start": 0, "amount": 50}],
     "bgTarget": [{"start": 0, "low": 100, "high": 120}]},
    {"id": "ps2", "type": "pumpSettings", "time": "2024-03-05T00:00:00.000Z", "activeSchedule": "Default",
     "units": {"bg": "mg/dL"}, "basalSchedules": {"Default": [{"start": 0, "rate": 0.9}]},
     "carbRatio": [{"start": 0, "amount": 10}], "insulinSensitivity": [{"start": 0, "amount": 50}],
     "bgTarget": [{"start": 0, "low": 100, "high": 120}]},
]


class FakeServer:
    def __init__(self):
        self.entries, self.treatments, self.profiles, self.logins, self.data_calls = [], [], [], 0, []
        self.reject_next_with = None
        self.jwts_issued = 0
        self.valid_jwt = None  # the one JWT Nightscout currently accepts
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, headers=None):
                payload = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _ns_authed(self):
                return (outer.valid_jwt is not None
                        and self.headers.get("Authorization") == "Bearer " + outer.valid_jwt
                        and "token" not in parse_qs(urlparse(self.path).query))

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
                path = urlparse(self.path).path
                if path == "/tp/auth/login":
                    expected = "Basic " + base64.b64encode(b"me@example.com:pw").decode()
                    if self.headers.get("Authorization") != expected:
                        return self._send(401, {})
                    outer.logins += 1
                    return self._send(200, {"userid": "u123"}, {"x-tidepool-session-token": TOKEN})
                if not self._ns_authed():
                    return self._send(401, {})
                docs = json.loads(body)
                if path == "/ns/api/v1/entries":
                    outer.entries.extend(docs)
                elif path == "/ns/api/v1/treatments":
                    for d in docs:  # Nightscout upserts on (created_at, eventType)
                        outer.treatments = [t for t in outer.treatments
                                            if (t["created_at"], t["eventType"]) != (d["created_at"], d["eventType"])]
                        outer.treatments.append(d)
                elif path == "/ns/api/v1/profile":
                    docs.setdefault("_id", "p%d" % len(outer.profiles))
                    outer.profiles.append(docs)
                return self._send(200, docs)

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                if u.path == "/tp/data/u123":
                    if self.headers.get("x-tidepool-session-token") != TOKEN:
                        return self._send(401, {})
                    if outer.reject_next_with:
                        code, outer.reject_next_with = outer.reject_next_with, None
                        return self._send(code, {"code": "data_cant_view"})
                    start, end = parse_time(q["startDate"][0]), parse_time(q["endDate"][0])
                    types = q["type"][0].split(",")
                    outer.data_calls.append((start, end))
                    return self._send(200, [r for r in TIDEPOOL_DATA
                                            if r["type"] in types and start <= parse_time(r["time"]) < end])
                if u.path.startswith("/ns/api/v2/authorization/request/"):
                    if u.path.rsplit("/", 1)[1] != NS_TOKEN:
                        return self._send(401, {"message": "Unauthorized"})
                    outer.jwts_issued += 1
                    outer.valid_jwt = "jwt-%d" % outer.jwts_issued
                    return self._send(200, {"token": outer.valid_jwt, "sub": "tidepoolsync",
                                            "exp": int(dt.datetime.now().timestamp()) + 8 * 3600})
                if u.path == "/ns/api/v1/status.json":
                    return self._send(200, {"settings": {"units": "mg/dl"}})
                if u.path == "/ns/api/v1/profile":
                    return self._send(200, list(outer.profiles))
                if u.path == "/ns/api/v1/verifyauth":
                    return self._send(200, {"message": {"canRead": True, "canWrite": self._ns_authed()}})
                if u.path == "/ns/api/v1/entries.json":
                    assert "find[date][$gte]" in q, q
                    mine = outer.match_entries(q)
                    return self._send(200, sorted(mine, key=lambda e: -e["date"])[:int(q["count"][0])])
                if u.path == "/ns/api/v1/treatments.json":
                    assert "find[created_at][$gte]" in q, q
                    mine = outer.match_treatments(q)
                    return self._send(200, sorted(mine, key=lambda t: t["created_at"],
                                                  reverse=True)[:int(q["count"][0])])
                return self._send(404, {})

            def do_DELETE(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                if not self._ns_authed():
                    return self._send(401, {})
                if u.path == "/ns/api/v1/entries":
                    gone = outer.match_entries(q)
                    outer.entries = [e for e in outer.entries if e not in gone]
                elif u.path == "/ns/api/v1/treatments":
                    gone = outer.match_treatments(q)
                    outer.treatments = [t for t in outer.treatments if t not in gone]
                elif u.path.startswith("/ns/api/v1/profile/"):
                    pid = u.path.rsplit("/", 1)[1]
                    gone = [p for p in outer.profiles if p.get("_id") == pid]
                    outer.profiles = [p for p in outer.profiles if p not in gone]
                else:
                    return self._send(404, {})
                return self._send(200, {"acknowledged": True, "deletedCount": len(gone), "n": len(gone)})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d/" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def match_entries(self, q):
        lo, hi = int(q["find[date][$gte]"][0]), int(q.get("find[date][$lt]", [2 ** 62])[0])
        return [e for e in self.entries if e.get("device") == q["find[device]"][0] and lo <= e["date"] < hi
                and ("find[type]" not in q or e.get("type") == q["find[type]"][0])]

    def match_treatments(self, q):
        if "find[created_at]" in q:
            lo = hi = q["find[created_at]"][0]
            return [t for t in self.treatments if t.get("enteredBy") == q["find[enteredBy]"][0]
                    and t["created_at"] == lo and t.get("eventType") == q["find[eventType]"][0]]
        lo, hi = q["find[created_at][$gte]"][0], q.get("find[created_at][$lt]", ["9999"])[0]
        return [t for t in self.treatments
                if t.get("enteredBy") == q["find[enteredBy]"][0] and lo <= t["created_at"] < hi
                and ("find[eventType]" not in q or t.get("eventType") == q["find[eventType]"][0])]

    def close(self):
        self.httpd.shutdown()


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Config(
            tidepool_email="me@example.com", tidepool_password="pw", tidepool_url=self.server.url + "tp/",
            tidepool_user_id=None, ns_url=self.server.url + "ns/", ns_token=NS_TOKEN,
            ns_skip_tls_verify=False, features=set(ALL_FEATURES), chunk_days=2, lookback_hours=24 * 365 * 20,
            state_file=os.path.join(self.tmp.name, "state.json"),
        )

    def tearDown(self):
        self.server.close()
        self.tmp.cleanup()

    def syncer(self, dry_run=False):
        c = self.config
        tp = TidepoolClient(c.tidepool_url, c.tidepool_email, c.tidepool_password)
        ns = NightscoutClient(c.ns_url, c.ns_token)
        return Syncer(c, tp, ns, dry_run=dry_run)

    def test_backfill_then_rerun_is_idempotent(self):
        start = dt.datetime(2024, 3, 1, tzinfo=dt.timezone.utc)
        end = dt.datetime(2024, 3, 6, tzinfo=dt.timezone.utc)
        totals = self.syncer().run(start, end)

        # 3 chunks of 2 days, one login
        self.assertEqual(len(self.server.data_calls), 3)
        self.assertEqual(self.server.logins, 1)
        self.assertEqual(sorted(e["sgv"] for e in self.server.entries), [100, 101, 126])
        events = sorted(t["eventType"] for t in self.server.treatments)
        self.assertEqual(events, ["Meal Bolus", "Temp Basal"])
        # ps2 is identical to ps1, so only one profile is created
        self.assertEqual(len(self.server.profiles), 1)
        self.assertEqual(self.server.profiles[0]["store"]["Default"]["target_low"][0]["value"], 100)
        self.assertEqual(totals["entries"], 3)

        with open(self.config.state_file) as f:
            state = json.load(f)
        self.assertEqual(parse_time(state["last_sync"]), end)

        # Second run over the same window, from a fresh process: nothing re-sent.
        totals = self.syncer().run(start, end)
        self.assertEqual(len(self.server.entries), 3)
        self.assertEqual(len(self.server.treatments), 2)
        self.assertEqual(len(self.server.profiles), 1)
        self.assertEqual(totals["unchanged"], 5)

    def test_resumes_from_nightscout_without_state_file(self):
        start = dt.datetime(2024, 3, 1, tzinfo=dt.timezone.utc)
        self.syncer().run(start, dt.datetime(2024, 3, 6, tzinfo=dt.timezone.utc))
        os.remove(self.config.state_file)  # e.g. a Heroku dyno restart
        self.config.lookback_hours = 24
        syncer = self.syncer()
        # newest upload is the 2024-03-05 12:00 CGM reading
        resume = syncer.default_start(dt.datetime(2024, 3, 7, tzinfo=dt.timezone.utc))
        self.assertEqual(resume, dt.datetime(2024, 3, 4, 12, tzinfo=dt.timezone.utc))

    def test_fresh_start_uses_initial_days(self):
        now = dt.datetime(2024, 3, 7, tzinfo=dt.timezone.utc)
        self.assertEqual(self.syncer().default_start(now), now - dt.timedelta(days=1))

    def test_check(self):
        from tidepoolsync.setup import check
        self.assertTrue(check(self.config))
        self.config.ns_token = "wrong"
        self.assertFalse(check(self.config))

    def test_token_is_exchanged_for_a_jwt_once(self):
        start = dt.datetime(2024, 3, 1, tzinfo=dt.timezone.utc)
        self.syncer().run(start, start + dt.timedelta(days=6))
        self.assertEqual(self.server.jwts_issued, 1)

    def test_new_jwt_when_nightscout_rejects_the_old_one(self):
        ns = NightscoutClient(self.config.ns_url, NS_TOKEN)
        ns.upload_entries([{"type": "sgv", "sgv": 100, "date": 1}])
        self.server.valid_jwt = "something-else"  # e.g. Nightscout restarted with a new key
        ns.upload_entries([{"type": "sgv", "sgv": 101, "date": 2}])
        self.assertEqual(self.server.jwts_issued, 2)
        self.assertEqual(len(self.server.entries), 2)

    def test_new_jwt_before_expiry(self):
        ns = NightscoutClient(self.config.ns_url, NS_TOKEN)
        ns.status()
        ns._jwt_expires = time.time() + 60  # inside the renewal margin
        ns.verify_auth()
        self.assertEqual(self.server.jwts_issued, 2)

    def test_wrong_token_is_reported(self):
        from tidepoolsync.nightscout import NightscoutError
        with self.assertRaisesRegex(NightscoutError, "rejected NS_TOKEN"):
            NightscoutClient(self.config.ns_url, "wrong").status()

    def test_dry_run_writes_nothing(self):
        start = dt.datetime(2024, 3, 1, tzinfo=dt.timezone.utc)
        self.syncer(dry_run=True).run(start, start + dt.timedelta(days=6))
        self.assertEqual((self.server.entries, self.server.treatments, self.server.profiles), ([], [], []))
        self.assertFalse(os.path.exists(self.config.state_file))


    def test_changed_treatment_replaces_old_copy(self):
        # First run: the carbs reached Tidepool but the bolus hasn't yet.
        meal = {"id": "f9", "type": "food", "nutrition": {"carbohydrate": {"net": 40}},
                "time": "2024-03-02T08:00:00.000Z"}
        bolus = {"id": "b9", "type": "bolus", "subType": "normal", "normal": 4, "time": "2024-03-02T08:00:10.000Z"}
        TIDEPOOL_DATA.append(meal)
        try:
            start, end = dt.datetime(2024, 3, 2, tzinfo=dt.timezone.utc), dt.datetime(2024, 3, 3, tzinfo=dt.timezone.utc)
            self.syncer().run(start, end)
            self.assertIn("Carb Correction", [t["eventType"] for t in self.server.treatments])
            TIDEPOOL_DATA.append(bolus)
            totals = self.syncer().run(start, end)
        finally:
            TIDEPOOL_DATA.remove(meal)
            if bolus in TIDEPOOL_DATA:
                TIDEPOOL_DATA.remove(bolus)
        events = [(t["eventType"], t.get("carbs"), t.get("insulin")) for t in self.server.treatments]
        self.assertEqual(events, [("Meal Bolus", 40, 4)])
        self.assertEqual(totals["removed"], 1)

    def test_relogin_after_403(self):
        start = dt.datetime(2024, 3, 1, tzinfo=dt.timezone.utc)
        syncer = self.syncer()
        syncer.run(start, start + dt.timedelta(days=1))
        self.assertEqual(self.server.logins, 1)
        self.server.reject_next_with = 403  # stale session
        syncer.run(start, start + dt.timedelta(days=1))
        self.assertEqual(self.server.logins, 2)

    def test_wipe(self):
        from tidepoolsync.wipe import Wiper
        start = dt.datetime(2024, 3, 1, tzinfo=dt.timezone.utc)
        self.syncer().run(start, dt.datetime(2024, 3, 6, tzinfo=dt.timezone.utc))
        # someone else's data must survive
        self.server.entries.append({"type": "sgv", "sgv": 99, "date": 1709294400000, "device": "xDrip"})
        self.server.treatments.append({"eventType": "BG Check", "created_at": "2024-03-01T12:00:00.000Z",
                                       "enteredBy": "Loop"})
        ns = NightscoutClient(self.config.ns_url, NS_TOKEN)
        wiper = Wiper(self.config, ns)

        # dry run and a refused confirmation change nothing
        wiper.run(dry_run=True)
        wiper.run(confirm=lambda summary: False)
        self.assertEqual((len(self.server.entries), len(self.server.treatments), len(self.server.profiles)), (4, 3, 1))

        # a date range only touches that range
        n = wiper.run(dt.datetime(2024, 3, 5, tzinfo=dt.timezone.utc), None, confirm=lambda s: True)
        self.assertEqual(n, {"entries": 1, "treatments": 0, "profiles": 0})
        self.assertFalse(os.path.exists(self.config.state_file))

        n = wiper.run(confirm=lambda s: True)
        self.assertEqual(n, {"entries": 2, "treatments": 2, "profiles": 1})
        self.assertEqual([e["device"] for e in self.server.entries], ["xDrip"])
        self.assertEqual([t["enteredBy"] for t in self.server.treatments], ["Loop"])
        self.assertEqual(self.server.profiles, [])


    def test_wipe_selected_kinds(self):
        from tidepoolsync.wipe import Wiper, parse_selection
        self.syncer().run(dt.datetime(2024, 3, 1, tzinfo=dt.timezone.utc),
                          dt.datetime(2024, 3, 6, tzinfo=dt.timezone.utc))
        wiper = Wiper(self.config, NightscoutClient(self.config.ns_url, NS_TOKEN))
        yes = lambda s: True  # noqa: E731

        n = wiper.run(selection=parse_selection("temp basal"), confirm=yes)
        self.assertEqual(n, {"entries": 0, "treatments": 1, "profiles": 0})
        self.assertEqual([t["eventType"] for t in self.server.treatments], ["Meal Bolus"])

        n = wiper.run(selection=parse_selection("cgm, profiles"), confirm=yes)
        self.assertEqual(n, {"entries": 3, "treatments": 0, "profiles": 1})
        self.assertEqual(len(self.server.treatments), 1)

    def test_parse_selection(self):
        from tidepoolsync.wipe import EVENT_TYPES, parse_selection
        everything = parse_selection(None)
        self.assertTrue(everything.everything)
        bg = parse_selection("bg")
        self.assertEqual((bg.entry_types, bg.event_types, bg.profiles), ({"mbg"}, {"BG Check"}, False))
        mixed = parse_selection("basal,Site Change , bolus")
        self.assertEqual(mixed.event_types, {"Temp Basal", "Site Change", "Meal Bolus", "Correction Bolus",
                                             "Combo Bolus"})
        self.assertEqual(parse_selection("treatments").event_types, set(EVENT_TYPES))
        with self.assertRaises(ValueError):
            parse_selection("basl")


if __name__ == "__main__":
    unittest.main()


class ConfigTests(unittest.TestCase):
    def test_old_api_secret_explains_how_to_make_a_token(self):
        from unittest import mock
        from tidepoolsync import config as config_module
        env = {"TIDEPOOL_EMAIL": "me@example.com", "TIDEPOOL_PASSWORD": "pw",
               "NS_URL": "https://ns.example.com", "NS_API_SECRET": "old-secret"}
        with mock.patch.object(config_module, "_load_env", return_value=env):
            with self.assertRaises(SystemExit) as cm:
                Config.from_env()
        self.assertIn("NS_TOKEN", str(cm.exception))
        self.assertIn("no longer used", str(cm.exception))
        env["NS_TOKEN"] = NS_TOKEN
        with mock.patch.object(config_module, "_load_env", return_value=env):
            self.assertEqual(Config.from_env().ns_token, NS_TOKEN)
