"""Remove everything tidepoolsync uploaded to Nightscout (optionally within a date range)."""
from __future__ import annotations

import collections
import datetime as dt
import logging
import os
from typing import Callable, Dict, List, Optional

from .config import Config
from .convert import epoch_ms, ns_time, parse_time
from .nightscout import NightscoutClient

log = logging.getLogger(__name__)


class Wiper:
    def __init__(self, config: Config, nightscout: NightscoutClient) -> None:
        self.config = config
        self.ns = nightscout

    def _queries(self, since: Optional[dt.datetime], until: Optional[dt.datetime]):
        me = self.config.entered_by
        entries = {"find[device]": me, "find[date][$gte]": epoch_ms(since) if since else 1}
        treatments = {"find[enteredBy]": me, "find[created_at][$gte]": ns_time(since) if since else "2000-01-01"}
        if until:
            entries["find[date][$lt]"] = epoch_ms(until)
            treatments["find[created_at][$lt]"] = ns_time(until)
        return entries, treatments

    def _profiles(self, since: Optional[dt.datetime], until: Optional[dt.datetime]) -> List[dict]:
        found = []
        for p in self.ns.profiles():
            if p.get("enteredBy") != self.config.entered_by or not p.get("_id"):
                continue
            try:
                t = parse_time(p.get("startDate") or p.get("created_at") or "")
            except ValueError:
                t = None
            if t is not None and ((since and t < since) or (until and t >= until)):
                continue
            found.append(p)
        return found

    def find(self, since: Optional[dt.datetime] = None, until: Optional[dt.datetime] = None) -> Dict[str, Dict[str, int]]:
        eq, tq = self._queries(since, until)
        return {
            "entries": dict(collections.Counter(e.get("type", "?") for e in self.ns.find_entries(eq))),
            "treatments": dict(collections.Counter(t.get("eventType", "?") for t in self.ns.find_treatments(tq))),
            "profiles": {"profile": len(self._profiles(since, until))},
        }

    def run(self, since: Optional[dt.datetime] = None, until: Optional[dt.datetime] = None,
            dry_run: bool = False, confirm: Optional[Callable[[str], bool]] = None) -> Dict[str, int]:
        """Delete tidepoolsync's uploads. `confirm` gets a summary and returns True to go ahead."""
        span = "%s to %s" % (since.date() if since else "the beginning", until.date() if until else "now")
        found = self.find(since, until)
        lines = ["Uploaded by %r to %s, %s:" % (self.config.entered_by, self.config.ns_url, span)]
        for kind, counts in found.items():
            total = sum(counts.values())
            detail = ", ".join("%d %s" % (n, k) for k, n in sorted(counts.items(), key=lambda kv: -kv[1]))
            lines.append("  %-10s %6d%s" % (kind, total, "  (%s)" % detail if total and kind != "profiles" else ""))
        summary = "\n".join(lines)
        print(summary)

        if not any(sum(c.values()) for c in found.values()):
            print("Nothing to delete.")
            return {"entries": 0, "treatments": 0, "profiles": 0}
        if dry_run:
            print("Dry run: nothing deleted.")
            return {"entries": 0, "treatments": 0, "profiles": 0}
        if confirm is not None and not confirm(summary):
            print("Cancelled, nothing deleted.")
            return {"entries": 0, "treatments": 0, "profiles": 0}

        eq, tq = self._queries(since, until)
        deleted = {"entries": self.ns.delete_entries(eq), "treatments": self.ns.delete_treatments(tq), "profiles": 0}
        for p in self._profiles(since, until):
            self.ns.delete_profile(p["_id"])
            deleted["profiles"] += 1

        # The state file remembers what was uploaded; forget it so a later sync re-uploads.
        if os.path.exists(self.config.state_file):
            os.remove(self.config.state_file)
        print("Deleted %(entries)d entries, %(treatments)d treatments, %(profiles)d profiles." % deleted)
        print("Reload any open Nightscout pages (reports cache what they already loaded).")
        return deleted
