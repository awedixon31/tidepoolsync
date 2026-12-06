"""Tiny status page, meant to run as its own web dyno next to the sync worker.

It doesn't talk to the worker (Heroku dynos share nothing) and writes nothing anywhere. It reads the
newest record in Tidepool and the newest one tidepoolsync put in Nightscout, and compares them:

- Tidepool has data Nightscout doesn't  -> the sync is stuck (check the worker's logs)
- neither has anything recent           -> no new pump data has reached Tidepool
- both recent                           -> all good

Shows only sync health: no glucose values or other health data.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional, Tuple

from .tidepool import TidepoolClient

from . import __version__
from .config import Config
from .convert import parse_time
from .nightscout import NightscoutClient

log = logging.getLogger(__name__)

# Check Tidepool and Nightscout at most this often, however many people view the page. The sync itself
# runs every 5 minutes, so checking more often couldn't show anything new.
CACHE_SECONDS = 300
# How far back to look for the newest Tidepool record. Small, so each check fetches little.
TIDEPOOL_WINDOW_HOURS = 3

# Tidepool record types that always become something in Nightscout, by sync feature.
FEATURE_TYPES = {"cgm": "cbg", "bolus": "bolus", "basal": "basal", "carbs": "food"}


def _ago(minutes: float) -> str:
    if minutes < 1:
        return "just now"
    if minutes < 90:
        return "%d min ago" % round(minutes)
    if minutes < 48 * 60:
        return "%.1f hours ago" % (minutes / 60)
    return "%d days ago" % round(minutes / 1440)


class StatusChecker:
    def __init__(self, latest_nightscout: Callable[[], Optional[dt.datetime]],
                 latest_tidepool: Callable[[], Optional[dt.datetime]], stale_minutes: float,
                 stuck_minutes: float = 20,
                 now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)) -> None:
        self._latest_ns = latest_nightscout
        self._latest_tp = latest_tidepool
        self.stale_minutes = stale_minutes
        self.stuck_minutes = stuck_minutes
        self._now = now
        self._lock = threading.Lock()
        self._cached: Optional[Tuple[float, dict]] = None

    def status(self) -> dict:
        with self._lock:
            if self._cached and time.monotonic() - self._cached[0] < CACHE_SECONDS:
                return self._cached[1]
            result = self._check()
            self._cached = (time.monotonic(), result)
            return result

    def _age(self, t: Optional[dt.datetime], now: dt.datetime) -> Optional[float]:
        return None if t is None else round(max(0.0, (now - t).total_seconds() / 60), 1)

    def _check(self) -> dict:
        now = self._now()
        out = {"checked_at": now.isoformat(timespec="seconds"), "stale_after_minutes": self.stale_minutes,
               "version": __version__, "tidepool_minutes_old": None, "nightscout_minutes_old": None}
        try:
            tp = self._latest_tp()
        except Exception as e:  # bad credentials, Tidepool down, network
            log.warning("Tidepool check failed: %s", e)
            out.update(state="error", message="Can't reach Tidepool",
                       hint="The sync can't read Tidepool either. Check the Tidepool email and password "
                            "config vars, then the worker's logs.")
            return out
        try:
            ns = self._latest_ns()
        except Exception as e:
            log.warning("Nightscout check failed: %s", e)
            out.update(state="error", message="Can't reach Nightscout",
                       hint="Check that Nightscout is up, then the worker's logs.")
            return out
        tp_age, ns_age = self._age(tp, now), self._age(ns, now)
        out.update(tidepool_minutes_old=tp_age, nightscout_minutes_old=ns_age)

        if tp is not None and (ns is None or (tp - ns).total_seconds() / 60 > self.stuck_minutes):
            out.update(state="stuck", message="Sync stuck",
                       hint="Tidepool has data that hasn't reached Nightscout. Check the worker's logs.")
        elif tp is None or tp_age > self.stale_minutes:
            out.update(state="behind", message="Waiting for pump data",
                       hint="The sync is fine, but nothing new has reached Tidepool. Check that your "
                            "phone and pump app are uploading.")
        elif ns is None:
            out.update(state="waiting", message="Nothing uploaded yet", hint="")
        else:
            out.update(state="ok", message="Syncing", hint="")
        return out


SECURITY_HEADERS = {
    # The page loads nothing from anywhere; only its own inline styles are allowed.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    # Keep it out of search engines.
    "X-Robots-Tag": "noindex, nofollow",
}

COLORS = {"ok": "#1f8a4c", "behind": "#b7791f", "waiting": "#4a5568", "stuck": "#c53030", "error": "#c53030"}


def render(status: dict) -> str:
    state = status["state"]
    color = COLORS.get(state, "#4a5568")
    rows = []
    for label, key in (("Tidepool", "tidepool_minutes_old"), ("Nightscout", "nightscout_minutes_old")):
        if key in status and status["state"] != "error":
            age = status.get(key)
            if age is not None:
                when = _ago(age)
            elif label == "Tidepool":
                when = "over %d hours ago" % TIDEPOOL_WINDOW_HOURS
            else:
                when = "nothing yet"
            rows.append("<tr><td>Newest in %s</td><td><strong>%s</strong></td></tr>" % (label, when))
    detail = ("<table>%s</table>" % "".join(rows)) if rows else ""
    if status.get("hint"):
        detail += "<p>%s</p>" % html.escape(status["hint"])
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="{refresh}">
<title>tidepoolsync: {message}</title>
<style>
  body {{ font-family: -apple-system, system-ui, sans-serif; margin: 0; min-height: 100vh; display: grid;
         place-items: center; background: #f7f7f8; color: #1a202c; }}
  main {{ background: #fff; border-radius: 12px; padding: 28px 32px; box-shadow: 0 1px 3px rgba(0,0,0,.08);
         min-width: 280px; }}
  h1 {{ font-size: 15px; font-weight: 600; color: #718096; margin: 0 0 14px; }}
  .state {{ display: flex; align-items: center; gap: 10px; font-size: 24px; font-weight: 600; }}
  .dot {{ width: 14px; height: 14px; border-radius: 50%; background: {color}; }}
  p {{ margin: 14px 0 0; font-size: 15px; max-width: 340px; line-height: 1.4; }}
  table {{ margin-top: 14px; border-collapse: collapse; font-size: 15px; }}
  td {{ padding: 3px 0; }} td + td {{ padding-left: 18px; text-align: right; }}
  small {{ display: block; margin-top: 18px; color: #a0aec0; font-size: 12px; }}
  @media (prefers-color-scheme: dark) {{ body {{ background: #1a202c; color: #edf2f7; }}
         main {{ background: #2d3748; box-shadow: none; }} h1 {{ color: #a0aec0; }} }}
</style>
</head>
<body>
<main>
  <h1>tidepoolsync</h1>
  <div class="state"><span class="dot"></span>{message}</div>
  {detail}
  <small>Checked {checked} UTC · refreshes every {minutes} minutes · v{version}</small>
</main>
</body>
</html>
""".format(message=html.escape(status["message"]), color=color, detail=detail,
           checked=html.escape(status["checked_at"][11:16]), version=html.escape(status["version"]),
           refresh=CACHE_SECONDS, minutes=CACHE_SECONDS // 60)


def make_handler(checker: StatusChecker):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def _send(self, code: int, body: str, content_type: str, head_only: bool = False) -> None:
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            self.end_headers()
            if not head_only:
                self.wfile.write(data)

        def _route(self, head_only: bool) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/":
                self._send(200, render(checker.status()), "text/html; charset=utf-8", head_only)
            elif path == "/status.json":
                s = checker.status()
                # 503 when unhealthy, so uptime monitors can watch this URL
                code = 200 if s["state"] in ("ok", "waiting", "behind") else 503
                self._send(code, json.dumps(s), "application/json", head_only)
            else:
                self._send(404, "Not found", "text/plain", head_only)

        def do_GET(self):
            self._route(False)

        def do_HEAD(self):
            self._route(True)

    return Handler


def serve(config: Config, port: Optional[int] = None) -> None:
    ns = NightscoutClient(config.ns_url, config.ns_api_secret, config.ns_token,
                          verify=not config.ns_skip_tls_verify, timeout=20)
    tp = TidepoolClient(config.tidepool_url, config.tidepool_email, config.tidepool_password,
                        config.tidepool_user_id, timeout=20)
    types = [t for f, t in FEATURE_TYPES.items() if f in config.features] or list(FEATURE_TYPES.values())

    def latest_tidepool() -> Optional[dt.datetime]:
        now = dt.datetime.now(dt.timezone.utc)
        records = tp.get_data(now - dt.timedelta(hours=TIDEPOOL_WINDOW_HOURS), now + dt.timedelta(minutes=5),
                              types=types)
        times = [parse_time(r["time"]) for r in records if r.get("time")]
        return max(times) if times else None

    stale = float(os.environ.get("STATUS_STALE_MINUTES", "60"))
    stuck = float(os.environ.get("STATUS_STUCK_MINUTES", "20"))
    checker = StatusChecker(lambda: ns.latest_upload_time(config.entered_by), latest_tidepool, stale, stuck)
    port = port if port is not None else int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(checker))
    log.info("Status page on port %d", port)
    server.serve_forever()
