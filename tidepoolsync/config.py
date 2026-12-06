"""Configuration loaded from environment variables and an optional .env file."""
from __future__ import annotations

import os
import pathlib
from dataclasses import dataclass, field
from typing import Dict, Optional, Set

ALL_FEATURES = {
    "cgm",        # cbg -> entries (sgv)
    "bg",         # smbg -> entries (mbg) + BG Check treatments
    "bolus",      # bolus + wizard -> Meal/Correction/Combo Bolus treatments
    "carbs",      # food -> Carb Correction treatments
    "basal",      # basal -> Temp Basal treatments
    "insulin",    # insulin (pen / manual injections) -> Correction Bolus
    "events",     # deviceEvent -> Site/Insulin Change, Suspend/Resume, overrides, alarms
    "activity",   # physicalActivity -> Exercise
    "ketones",    # bloodKetone -> Note
    "profile",    # pumpSettings -> Nightscout profile
}


def _parse_dotenv(path: pathlib.Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, val = line.partition("=")
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        values[key.strip()] = val
    return values


def _load_env() -> Dict[str, str]:
    candidates = [
        pathlib.Path.cwd() / ".env",
        pathlib.Path.home() / ".config" / "tidepoolsync" / ".env",
    ]
    file_values: Dict[str, str] = {}
    for path in candidates:
        if path.is_file():
            file_values = _parse_dotenv(path)
            break
    # Real environment variables win over the .env file.
    merged = dict(file_values)
    merged.update(os.environ)
    return merged


def _bool(val: Optional[str], default: bool) -> bool:
    if val is None or val == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    tidepool_email: str
    tidepool_password: str
    tidepool_url: str
    tidepool_user_id: Optional[str]
    ns_url: str
    ns_token: str
    ns_skip_tls_verify: bool
    features: Set[str] = field(default_factory=lambda: set(ALL_FEATURES))
    lookback_hours: float = 24.0
    initial_days: float = 1.0
    chunk_days: float = 7.0
    interval_seconds: float = 300.0
    state_file: str = "tidepoolsync_state.json"
    profile_dia: float = 4.0
    profile_carbs_hr: float = 20.0
    profile_delay: float = 20.0
    profile_timezone: Optional[str] = None
    entered_by: str = "tidepoolsync"

    @classmethod
    def from_env(cls) -> "Config":
        env = _load_env()

        def req(name: str) -> str:
            val = env.get(name)
            if not val:
                raise SystemExit("Missing required setting: %s (set it in the environment or .env)" % name)
            return val

        features_raw = env.get("SYNC_FEATURES", "")
        if features_raw.strip():
            features = {f.strip().lower() for f in features_raw.split(",") if f.strip()}
            unknown = features - ALL_FEATURES
            if unknown:
                raise SystemExit(
                    "Unknown SYNC_FEATURES: %s (valid: %s)" % (", ".join(sorted(unknown)), ", ".join(sorted(ALL_FEATURES)))
                )
        else:
            features = set(ALL_FEATURES)

        token = env.get("NS_TOKEN")
        if not token:
            raise SystemExit(
                "Set NS_TOKEN to a Nightscout access token so tidepoolsync can write to Nightscout.\n"
                "Create one in Nightscout: Admin Tools -> Add new Subject, name it tidepoolsync, give it the "
                "admin role, then copy its access token.%s" % (
                    "\n(NS_API_SECRET is no longer used: a token can be limited and revoked, and keeps your "
                    "API_SECRET out of tidepoolsync's settings. Remove it once NS_TOKEN is set.)"
                    if env.get("NS_API_SECRET") or env.get("API_SECRET") else ""))

        ns_url = req("NS_URL")
        if not ns_url.endswith("/"):
            ns_url += "/"
        tp_url = env.get("TIDEPOOL_URL", "https://api.tidepool.org")
        if not tp_url.endswith("/"):
            tp_url += "/"

        return cls(
            tidepool_email=req("TIDEPOOL_EMAIL"),
            tidepool_password=req("TIDEPOOL_PASSWORD"),
            tidepool_url=tp_url,
            tidepool_user_id=env.get("TIDEPOOL_USER_ID") or None,
            ns_url=ns_url,
            ns_token=token,
            ns_skip_tls_verify=_bool(env.get("NS_SKIP_TLS_VERIFY"), False),
            features=features,
            lookback_hours=float(env.get("LOOKBACK_HOURS", "24")),
            initial_days=float(env.get("INITIAL_DAYS", "1")),
            chunk_days=float(env.get("CHUNK_DAYS", "7")),
            interval_seconds=float(env.get("INTERVAL_SECONDS", "300")),
            state_file=env.get("STATE_FILE", "tidepoolsync_state.json"),
            profile_dia=float(env.get("PROFILE_DIA", "4")),
            profile_carbs_hr=float(env.get("PROFILE_CARBS_HR", "20")),
            profile_delay=float(env.get("PROFILE_DELAY", "20")),
            profile_timezone=env.get("PROFILE_TIMEZONE") or env.get("TZ") or None,
            entered_by=env.get("ENTERED_BY", "tidepoolsync"),
        )
