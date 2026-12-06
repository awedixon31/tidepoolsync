"""Sync orchestration: fetch Tidepool data in time windows and push it to Nightscout."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import tempfile
from typing import Dict, List, Optional

from .config import Config
from .convert import Converter, ns_time, parse_time, profile_signature, pump_settings_to_profile
from .nightscout import NightscoutClient
from .tidepool import TidepoolClient

log = logging.getLogger(__name__)


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _hash(doc: dict) -> str:
    return hashlib.sha1(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:16]


class State:
    """Remembers what was uploaded recently so re-fetched windows are not re-sent."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.last_sync: Optional[dt.datetime] = None
        self.uploaded: Dict[str, List[str]] = {}  # key -> [created_at, hash, eventType]
        if os.path.exists(path):
            with open(path) as f:
                data = json.load(f)
            if data.get("last_sync"):
                self.last_sync = parse_time(data["last_sync"])
            self.uploaded = data.get("uploaded", {})

    def save(self) -> None:
        data = {
            "last_sync": self.last_sync.isoformat() if self.last_sync else None,
            "uploaded": self.uploaded,
        }
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tidepoolsync_state")
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def prune(self, before: dt.datetime) -> None:
        cutoff = before.strftime("%Y-%m-%dT%H:%M:%S")
        self.uploaded = {k: v for k, v in self.uploaded.items() if v[0] >= cutoff}


class Syncer:
    def __init__(self, config: Config, tidepool: TidepoolClient, nightscout: NightscoutClient,
                 dry_run: bool = False) -> None:
        self.config = config
        self.tidepool = tidepool
        self.nightscout = nightscout
        self.dry_run = dry_run
        self.state = State(config.state_file)
        self.converter = Converter(config.features, config.entered_by)
        self._ns_units: Optional[str] = None
        self._ns_profiles: Optional[List[dict]] = None

    # ------------------------------------------------------------ helpers

    @property
    def ns_units(self) -> str:
        if self._ns_units is None:
            status = self.nightscout.status()
            self._ns_units = ((status.get("settings") or {}).get("units") or "mg/dl").lower()
            log.info("Nightscout display units: %s", self._ns_units)
        return self._ns_units

    def default_start(self, now: dt.datetime) -> dt.datetime:
        last = self.state.last_sync
        if last is None:
            # No state file (first run, or an ephemeral filesystem such as a Heroku dyno
            # restart): resume from the newest record we previously put in Nightscout.
            last = self.nightscout.latest_upload_time(self.config.entered_by)
            if last is not None:
                log.info("No local state; resuming from last upload found in Nightscout (%s)", last.isoformat())
        if last is not None:
            return min(last, now) - dt.timedelta(hours=self.config.lookback_hours)
        return now - dt.timedelta(days=self.config.initial_days)

    # ------------------------------------------------------------ main

    def run(self, start: Optional[dt.datetime] = None, end: Optional[dt.datetime] = None) -> Dict[str, int]:
        now = utcnow()
        end = end or now
        start = start or self.default_start(now)
        if start >= end:
            log.info("Nothing to do: start %s is not before end %s", start, end)
            return {}

        totals: Dict[str, int] = {"entries": 0, "treatments": 0, "profiles": 0, "unchanged": 0, "removed": 0}
        chunk = dt.timedelta(days=self.config.chunk_days)
        log.info("Syncing Tidepool data from %s to %s", start.isoformat(), end.isoformat())

        cursor = start
        while cursor < end:
            window_end = min(cursor + chunk, end)
            counts = self._sync_window(cursor, window_end)
            for k, v in counts.items():
                totals[k] = totals.get(k, 0) + v
            if not self.dry_run:
                # A backfill of an older range never moves the incremental cursor backwards.
                if self.state.last_sync is None or window_end > self.state.last_sync:
                    self.state.last_sync = window_end
                self.state.prune(now - dt.timedelta(hours=self.config.lookback_hours, days=2))
                self.state.save()
            cursor = window_end

        log.info("Done: %s", ", ".join("%s=%d" % kv for kv in sorted(totals.items())))
        return totals

    def _sync_window(self, start: dt.datetime, end: dt.datetime) -> Dict[str, int]:
        records = self.tidepool.get_data(start, end)
        conv = self.converter.convert(records)
        log.info("%s -> %s: %d Tidepool records (%d entries, %d treatments, %d pump settings)",
                 start.strftime("%Y-%m-%d %H:%M"), end.strftime("%Y-%m-%d %H:%M"), len(records),
                 len(conv.entries), len(conv.treatments), len(conv.pump_settings))
        if conv.skipped:
            log.debug("Skipped records: %s", conv.skipped)

        unchanged = 0
        new_entries: Dict[str, dict] = {}
        for key, doc in conv.entries.items():
            # Glucose readings never change once recorded; ignore recomputed delta/direction.
            if "e:" + key in self.state.uploaded:
                unchanged += 1
            else:
                new_entries[key] = doc

        new_treatments: Dict[str, dict] = {}
        # Nightscout keys treatments on (created_at, eventType). When a treatment we uploaded before
        # now has a different time or type, or no longer exists (e.g. carbs merged into a Meal Bolus),
        # its old copy has to be deleted or Nightscout would count it twice.
        stale: List[tuple] = []
        for key, doc in conv.treatments.items():
            prev = self.state.uploaded.get("t:" + key)
            if prev and prev[1] == _hash(doc):
                unchanged += 1
            else:
                new_treatments[key] = doc
                if prev and len(prev) > 2 and (prev[0], prev[2]) != (doc["created_at"], doc["eventType"]):
                    stale.append((prev[0], prev[2]))
        lo, hi = ns_time(start), ns_time(end)
        for skey, prev in self.state.uploaded.items():
            if (skey.startswith("t:") and len(prev) > 2 and skey[2:] not in conv.treatments
                    and lo <= prev[0] < hi):
                stale.append((prev[0], prev[2]))
        current = {(d["created_at"], d["eventType"]) for d in conv.treatments.values()}
        stale = [s for s in dict.fromkeys(stale) if s not in current]

        if self.dry_run:
            for doc in list(new_entries.values())[:3] + list(new_treatments.values())[:5]:
                log.info("[dry run] would upload %s", json.dumps(doc))
            for created_at, event_type in stale[:5]:
                log.info("[dry run] would remove outdated %s at %s", event_type, created_at)
        else:
            if new_entries:
                self.nightscout.upload_entries(list(new_entries.values()))
                for key, doc in new_entries.items():
                    self.state.uploaded["e:" + key] = [doc["dateString"], ""]
            if new_treatments:
                self.nightscout.upload_treatments(list(new_treatments.values()))
                for key, doc in new_treatments.items():
                    self.state.uploaded["t:" + key] = [doc["created_at"], _hash(doc), doc["eventType"]]
            for created_at, event_type in stale:
                log.info("Removing outdated %s at %s", event_type, created_at)
                self.nightscout.delete_treatment(created_at, event_type, self.config.entered_by)
            for skey in [k for k, v in self.state.uploaded.items()
                         if k.startswith("t:") and k[2:] not in conv.treatments and len(v) > 2
                         and lo <= v[0] < hi]:
                del self.state.uploaded[skey]

        profiles = self._sync_profiles(conv.pump_settings) if conv.pump_settings else 0
        return {"entries": len(new_entries), "treatments": len(new_treatments), "profiles": profiles,
                "unchanged": unchanged, "removed": 0 if self.dry_run else len(stale)}

    # ------------------------------------------------------------ profiles

    def _sync_profiles(self, settings_records: List[dict]) -> int:
        if self._ns_profiles is None:
            self._ns_profiles = self.nightscout.profiles()
        uploaded = 0
        for settings in sorted(settings_records, key=lambda s: s["time"]):
            profile = pump_settings_to_profile(
                settings, self.ns_units, dia=self.config.profile_dia, carbs_hr=self.config.profile_carbs_hr,
                delay=self.config.profile_delay, timezone=self.config.profile_timezone,
                entered_by=self.config.entered_by)
            if profile is None:
                continue
            current = self._profile_in_effect(profile["startDate"])
            if current is not None and profile_signature(current) == profile_signature(profile):
                continue
            log.info("Pump settings changed at %s: uploading profile '%s'", profile["startDate"],
                     profile["defaultProfile"])
            if self.dry_run:
                log.info("[dry run] would upload profile %s", json.dumps(profile))
            else:
                self.nightscout.upload_profile(profile)
            self._ns_profiles.append(profile)
            uploaded += 1
        return uploaded

    def _profile_in_effect(self, at: str) -> Optional[dict]:
        t = parse_time(at)
        best: Optional[dict] = None
        best_t: Optional[dt.datetime] = None
        for p in self._ns_profiles or []:
            try:
                pt = parse_time(p.get("startDate") or "")
            except ValueError:
                continue
            if pt <= t and (best_t is None or pt > best_t):
                best, best_t = p, pt
        return best
