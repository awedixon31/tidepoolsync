"""Command line interface: python -m tidepoolsync [options]"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
import sys
import time
import warnings

# macOS's bundled Python is built against LibreSSL; urllib3 warns about it on every run.
warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")

from . import __version__  # noqa: E402
from .config import Config
from .convert import parse_time
from .nightscout import NightscoutClient
from .setup import check, interactive_setup
from .sync import Syncer, utcnow
from .tidepool import TidepoolClient
from .wipe import Wiper, parse_selection

log = logging.getLogger("tidepoolsync")

# Earliest date used by --all. Tidepool accepts device data going back years.
ALL_DATA_START = "2010-01-01"


def _date(value: str) -> dt.datetime:
    try:
        if len(value) == 10:
            value += "T00:00:00"
        return parse_time(value)
    except ValueError:
        raise argparse.ArgumentTypeError("not a date: %r (use YYYY-MM-DD or ISO 8601)" % value)


def _confirm_wipe(summary: str) -> bool:
    if not sys.stdin.isatty():
        print("Not running interactively: add --yes to confirm the wipe.")
        return False
    return input("Type 'delete' to remove all of the above: ").strip().lower() == "delete"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tidepoolsync", description="Sync Tidepool data to Nightscout.")
    p.add_argument("--since", type=_date, help="sync data from this date (YYYY-MM-DD or ISO 8601, UTC)")
    p.add_argument("--until", type=_date, help="sync data up to this date (default: now)")
    p.add_argument("--all", action="store_true", help="backfill everything since %s" % ALL_DATA_START)
    p.add_argument("--loop", action="store_true", help="keep running, syncing every INTERVAL_SECONDS")
    p.add_argument("--setup", action="store_true", help="interactively create .env, then check the connection")
    p.add_argument("--check", action="store_true", help="test the Tidepool and Nightscout logins, then exit")
    p.add_argument("--dry-run", action="store_true", help="fetch and convert, but do not write to Nightscout")
    p.add_argument("--wipe", nargs="?", const="all", metavar="WHAT",
                   help="delete what tidepoolsync uploaded to Nightscout, then exit. WHAT is a comma separated "
                        "list (default all): cgm, bg, bolus, carbs, basal, overrides, events, "
                        "activity, profiles, entries, treatments, or an event type such as 'Temp Basal'. "
                        "Limit the dates with --since/--until")
    p.add_argument("--yes", action="store_true", help="with --wipe: don't ask for confirmation")
    p.add_argument("--status-page", action="store_true",
                   help="serve a small status page on $PORT (for a Heroku web dyno next to the worker)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    if args.setup:
        interactive_setup()
    config = Config.from_env()
    if args.status_page:
        from .status import serve
        serve(config)
        return 0
    if args.setup or args.check:
        ok = check(config)
        if ok and args.setup:
            print("\nAll set. Start syncing with:  tidepoolsync --loop   (or --all to backfill history first)")
        return 0 if ok else 1
    if args.wipe:
        try:
            selection = parse_selection(args.wipe)
        except ValueError as e:
            p.error("--wipe: %s" % e)
        if args.loop or args.all:
            p.error("--wipe can't be combined with --loop or --all")
        if args.since and args.until and args.since >= args.until:
            p.error("--since must be before --until")
        nightscout = NightscoutClient(config.ns_url, config.ns_api_secret, config.ns_token,
                                      verify=not config.ns_skip_tls_verify)
        confirm = None if args.yes else _confirm_wipe
        Wiper(config, nightscout).run(args.since, args.until, dry_run=args.dry_run, confirm=confirm,
                                      selection=selection)
        return 0
    tidepool = TidepoolClient(config.tidepool_url, config.tidepool_email, config.tidepool_password,
                              config.tidepool_user_id)
    nightscout = NightscoutClient(config.ns_url, config.ns_api_secret, config.ns_token,
                                  verify=not config.ns_skip_tls_verify)
    syncer = Syncer(config, tidepool, nightscout, dry_run=args.dry_run)
    log.info("Enabled features: %s", ", ".join(sorted(config.features)))

    since = _date(ALL_DATA_START) if args.all else args.since
    if since and args.until and since >= args.until:
        p.error("--since must be before --until")

    if not args.loop:
        syncer.run(since, args.until)
        return 0

    first = True
    while True:
        started = time.monotonic()
        try:
            syncer.run(since if first else None, None)
            first = False
        except KeyboardInterrupt:
            raise
        except Exception:
            log.exception("Sync failed; will retry")
        delay = max(30.0, config.interval_seconds - (time.monotonic() - started))
        log.info("Next sync in %d seconds (at %s)", delay,
                 (utcnow() + dt.timedelta(seconds=delay)).strftime("%H:%M:%S UTC"))
        time.sleep(delay)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
