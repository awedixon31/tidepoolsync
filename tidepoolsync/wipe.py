"""Remove what tidepoolsync uploaded to Nightscout, optionally only some kinds or a date range."""
from __future__ import annotations

import collections
import datetime as dt
import logging
import os
from dataclasses import dataclass
from typing import Callable, Dict, FrozenSet, List, Optional, Tuple

from .config import Config
from .convert import epoch_ms, ns_time, parse_time
from .nightscout import NightscoutClient

log = logging.getLogger(__name__)

# Every treatment eventType tidepoolsync creates (see convert.py).
EVENT_TYPES = (
    "BG Check", "Meal Bolus", "Correction Bolus", "Combo Bolus", "Carb Correction", "Temp Basal",
    "Insulin Change", "Site Change", "Suspend Pump", "Resume Pump", "Temporary Override", "Note", "Exercise",
)

# Short names accepted by --wipe: (entry types, treatment event types, profiles?)
GROUPS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...], bool]] = {
    "all": (("sgv", "mbg"), EVENT_TYPES, True),
    "cgm": (("sgv",), (), False),
    "bg": (("mbg",), ("BG Check",), False),
    "entries": (("sgv", "mbg"), (), False),
    "treatments": ((), EVENT_TYPES, False),
    "bolus": ((), ("Meal Bolus", "Correction Bolus", "Combo Bolus"), False),
    "carbs": ((), ("Carb Correction",), False),
    "basal": ((), ("Temp Basal",), False),
    "overrides": ((), ("Temporary Override",), False),
    "events": ((), ("Insulin Change", "Site Change", "Suspend Pump", "Resume Pump", "Note"), False),
    "activity": ((), ("Exercise",), False),
    "exercise": ((), ("Exercise",), False),
    "profile": ((), (), True),
    "profiles": ((), (), True),
}


@dataclass(frozen=True)
class Selection:
    entry_types: FrozenSet[str]
    event_types: FrozenSet[str]
    profiles: bool

    @property
    def everything(self) -> bool:
        return (self.entry_types == frozenset(GROUPS["all"][0]) and self.event_types == frozenset(EVENT_TYPES)
                and self.profiles)


def parse_selection(spec: Optional[str]) -> Selection:
    """Turn e.g. "cgm, Temp Basal, bg" into a Selection. Raises ValueError for unknown names."""
    entries, events, profiles = set(), set(), False
    by_lower = {e.lower(): e for e in EVENT_TYPES}
    for raw in (spec or "all").split(","):
        name = raw.strip()
        if not name:
            continue
        key = name.lower()
        if key in GROUPS:
            e, t, p = GROUPS[key]
            entries.update(e)
            events.update(t)
            profiles = profiles or p
        elif key in by_lower:
            events.add(by_lower[key])
        else:
            raise ValueError("don't know what to wipe for %r. Use any of: %s, or an event type: %s" % (
                name, ", ".join(GROUPS), ", ".join(EVENT_TYPES)))
    if not (entries or events or profiles):
        raise ValueError("nothing selected to wipe")
    return Selection(frozenset(entries), frozenset(events), profiles)


class Wiper:
    def __init__(self, config: Config, nightscout: NightscoutClient) -> None:
        self.config = config
        self.ns = nightscout

    def _entry_queries(self, sel: Selection, since, until) -> List[dict]:
        base = {"find[device]": self.config.entered_by, "find[date][$gte]": epoch_ms(since) if since else 1}
        if until:
            base["find[date][$lt]"] = epoch_ms(until)
        return [dict(base, **{"find[type]": t}) for t in sorted(sel.entry_types)]

    def _treatment_queries(self, sel: Selection, since, until) -> List[dict]:
        base = {"find[enteredBy]": self.config.entered_by,
                "find[created_at][$gte]": ns_time(since) if since else "2000-01-01"}
        if until:
            base["find[created_at][$lt]"] = ns_time(until)
        if sel.event_types == frozenset(EVENT_TYPES):
            return [base]  # everything tidepoolsync entered, including any event type added later
        return [dict(base, **{"find[eventType]": t}) for t in sorted(sel.event_types)]

    def _profiles(self, sel: Selection, since, until) -> List[dict]:
        if not sel.profiles:
            return []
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

    def find(self, sel: Selection, since: Optional[dt.datetime] = None,
             until: Optional[dt.datetime] = None) -> Dict[str, Dict[str, int]]:
        entries: collections.Counter = collections.Counter()
        for q in self._entry_queries(sel, since, until):
            entries.update(e.get("type", "?") for e in self.ns.find_entries(q))
        treatments: collections.Counter = collections.Counter()
        for q in self._treatment_queries(sel, since, until):
            treatments.update(t.get("eventType", "?") for t in self.ns.find_treatments(q))
        return {"entries": dict(entries), "treatments": dict(treatments),
                "profiles": {"profile": len(self._profiles(sel, since, until))}}

    def run(self, since: Optional[dt.datetime] = None, until: Optional[dt.datetime] = None,
            dry_run: bool = False, confirm: Optional[Callable[[str], bool]] = None,
            selection: Optional[Selection] = None) -> Dict[str, int]:
        """Delete tidepoolsync's uploads. `confirm` gets a summary and returns True to go ahead."""
        sel = selection or parse_selection(None)
        nothing = {"entries": 0, "treatments": 0, "profiles": 0}
        span = "%s to %s" % (since.date() if since else "the beginning", until.date() if until else "now")
        what = "everything" if sel.everything else ", ".join(
            sorted(sel.entry_types) + sorted(sel.event_types) + (["profiles"] if sel.profiles else []))
        found = self.find(sel, since, until)
        lines = ["Uploaded by %r to %s, %s (%s):" % (self.config.entered_by, self.config.ns_url, span, what)]
        for kind, counts in found.items():
            total = sum(counts.values())
            detail = ", ".join("%d %s" % (n, k) for k, n in sorted(counts.items(), key=lambda kv: -kv[1]))
            lines.append("  %-10s %6d%s" % (kind, total, "  (%s)" % detail if total and kind != "profiles" else ""))
        summary = "\n".join(lines)
        print(summary)

        if not any(sum(c.values()) for c in found.values()):
            print("Nothing to delete.")
            return nothing
        if dry_run:
            print("Dry run: nothing deleted.")
            return nothing
        if confirm is not None and not confirm(summary):
            print("Cancelled, nothing deleted.")
            return nothing

        deleted = dict(nothing)
        for q in self._entry_queries(sel, since, until):
            deleted["entries"] += self.ns.delete_entries(q)
        for q in self._treatment_queries(sel, since, until):
            deleted["treatments"] += self.ns.delete_treatments(q)
        for p in self._profiles(sel, since, until):
            self.ns.delete_profile(p["_id"])
            deleted["profiles"] += 1

        # The state file remembers what was uploaded; forget it so a later sync re-uploads.
        if os.path.exists(self.config.state_file):
            os.remove(self.config.state_file)
        print("Deleted %(entries)d entries, %(treatments)d treatments, %(profiles)d profiles." % deleted)
        print("Reload any open Nightscout pages (reports cache what they already loaded).")
        return deleted
