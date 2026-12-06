"""Translate Tidepool data records into Nightscout documents.

Tidepool data model: https://developer.tidepool.org/data-model/
Tidepool stores blood glucose in mmol/L; Nightscout entries are always mg/dL.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

log = logging.getLogger(__name__)

MGDL_PER_MMOLL = 18.01559

# Tidepool cbg "trend" -> Nightscout direction
TREND_TO_DIRECTION = {
    "constant": "Flat",
    "slowRise": "FortyFiveUp",
    "moderateRise": "SingleUp",
    "rapidRise": "DoubleUp",
    "slowFall": "FortyFiveDown",
    "moderateFall": "SingleDown",
    "rapidFall": "DoubleDown",
}


# ---------------------------------------------------------------- helpers

_FRACTION_RE = re.compile(r"\.(\d+)")


def parse_time(value: str) -> dt.datetime:
    """Parse a Tidepool ISO-8601 timestamp into an aware UTC datetime."""
    s = value.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    # Python 3.9's fromisoformat only accepts 3 or 6 fractional digits.
    s = _FRACTION_RE.sub(lambda m: "." + (m.group(1) + "000000")[:6], s, count=1)
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.astimezone(dt.timezone.utc)


def ns_time(t: dt.datetime) -> str:
    t = t.astimezone(dt.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (t.microsecond // 1000)


def epoch_ms(t: dt.datetime) -> int:
    return int(round(t.timestamp() * 1000))


def to_mgdl(value: float, units: Optional[str]) -> float:
    u = (units or "mmol/L").lower()
    if u.startswith("mmol"):
        return value * MGDL_PER_MMOLL
    return value


def to_units(value_mgdl: float, ns_units: str) -> float:
    if ns_units.lower().startswith("mmol"):
        return round(value_mgdl / MGDL_PER_MMOLL, 1)
    return round(value_mgdl)


def _num(v) -> Optional[float]:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return None


def _round(v: Optional[float], places: int = 3) -> Optional[float]:
    return None if v is None else round(v, places)


@dataclass
class Converted:
    """Nightscout documents keyed by a stable id derived from the Tidepool record."""
    entries: Dict[str, dict] = field(default_factory=dict)
    treatments: Dict[str, dict] = field(default_factory=dict)
    pump_settings: List[dict] = field(default_factory=list)
    skipped: Dict[str, int] = field(default_factory=dict)

    def skip(self, kind: str) -> None:
        self.skipped[kind] = self.skipped.get(kind, 0) + 1


# ---------------------------------------------------------------- converter

class Converter:
    def __init__(self, features: Iterable[str], entered_by: str = "tidepoolsync") -> None:
        self.features = set(features)
        self.entered_by = entered_by

    # Common fields -----------------------------------------------------

    def _base_treatment(self, rec: dict, t: dt.datetime, event_type: str) -> dict:
        doc = {
            "eventType": event_type,
            "created_at": ns_time(t),
            "enteredBy": self.entered_by,
            "tidepool_id": rec.get("id"),
        }
        offset = _num(rec.get("timezoneOffset"))
        if offset is not None:
            doc["utcOffset"] = int(offset)
        return doc

    def _entry(self, rec: dict, t: dt.datetime, kind: str, mgdl: float) -> dict:
        doc = {
            "type": kind,
            kind: int(round(mgdl)),
            "date": epoch_ms(t),
            "dateString": ns_time(t),
            "sysTime": ns_time(t),
            "device": self.entered_by,
            "tidepool_id": rec.get("id"),
        }
        offset = _num(rec.get("timezoneOffset"))
        if offset is not None:
            doc["utcOffset"] = int(offset)
        return doc

    # Main entry point --------------------------------------------------

    def convert(self, records: List[dict]) -> Converted:
        out = Converted()
        by_type: Dict[str, List[Tuple[dt.datetime, dict]]] = {}
        seen_ids = set()
        for rec in records:
            rid = rec.get("id")
            if rid and rid in seen_ids:
                continue
            if rid:
                seen_ids.add(rid)
            if not rec.get("time"):
                out.skip("no-time")
                continue
            try:
                t = parse_time(rec["time"])
            except ValueError:
                out.skip("bad-time")
                continue
            by_type.setdefault(rec.get("type", "?"), []).append((t, rec))

        for items in by_type.values():
            items.sort(key=lambda x: x[0])
        _drop_healthkit_copies(by_type, out)

        if "cgm" in self.features:
            self._cgm(by_type.get("cbg", []), out)
        if "bg" in self.features:
            self._smbg(by_type.get("smbg", []), by_type.get("cbg", []), out)
        if "bolus" in self.features:
            self._boluses(by_type.get("bolus", []), by_type.get("wizard", []), out)
        if "carbs" in self.features:
            self._food(by_type.get("food", []), out)
        if "basal" in self.features:
            self._basal(by_type.get("basal", []), out)
        if "insulin" in self.features:
            self._insulin(by_type.get("insulin", []), out)
        if "events" in self.features:
            self._device_events(by_type.get("deviceEvent", []), out)
        if "activity" in self.features:
            self._activity(by_type.get("physicalActivity", []), out)
        if "ketones" in self.features:
            self._ketones(by_type.get("bloodKetone", []), out)
        if "profile" in self.features:
            out.pump_settings = [rec for _, rec in by_type.get("pumpSettings", [])]
        _merge_meals(out)
        return out

    # CGM ---------------------------------------------------------------

    def _cgm(self, items: List[Tuple[dt.datetime, dict]], out: Converted) -> None:
        prev: Optional[Tuple[dt.datetime, float]] = None
        for t, rec in items:
            value = _num(rec.get("value"))
            if value is None:
                out.skip("cbg")
                continue
            mgdl = to_mgdl(value, rec.get("units"))
            doc = self._entry(rec, t, "sgv", mgdl)
            direction = TREND_TO_DIRECTION.get(rec.get("trend") or "")
            if prev is not None:
                minutes = (t - prev[0]).total_seconds() / 60
                if 0 < minutes <= 15:
                    delta = mgdl - prev[1]
                    doc["delta"] = round(delta * 5 / minutes, 1)  # normalised to 5 minutes
                    if direction is None:
                        direction = _direction_from_rate(delta / minutes)
            doc["direction"] = direction or "NONE"
            prev = (t, mgdl)
            out.entries["sgv:%s" % (rec.get("id") or doc["date"])] = doc

    # Fingersticks ------------------------------------------------------

    def _smbg(self, items: List[Tuple[dt.datetime, dict]], cgm: List[Tuple[dt.datetime, dict]],
              out: Converted) -> None:
        # Apps that write CGM readings to Apple Health (twiist, Loop, ...) get them re-imported into
        # Tidepool as smbg by Tidepool Mobile. Those are copies of cbg records, not fingersticks.
        cgm_by_second: Dict[int, List[float]] = {}
        for ct, crec in cgm:
            v = _num(crec.get("value"))
            if v is not None:
                cgm_by_second.setdefault(int(ct.timestamp()), []).append(to_mgdl(v, crec.get("units")))
        for t, rec in items:
            value = _num(rec.get("value"))
            if value is None:
                out.skip("smbg")
                continue
            mgdl = to_mgdl(value, rec.get("units"))
            if _is_display_only(rec) or _matches_cgm(cgm_by_second, t, mgdl):
                out.skip("smbg/cgm-copy")
                continue
            key = rec.get("id") or ns_time(t)
            out.entries["mbg:%s" % key] = self._entry(rec, t, "mbg", mgdl)
            doc = self._base_treatment(rec, t, "BG Check")
            doc.update({"glucose": int(round(mgdl)), "glucoseType": "Finger", "units": "mg/dl"})
            out.treatments["smbg:%s" % key] = doc

    # Boluses -----------------------------------------------------------

    def _boluses(self, boluses: List[Tuple[dt.datetime, dict]], wizards: List[Tuple[dt.datetime, dict]],
                 out: Converted) -> None:
        wizard_by_bolus: Dict[str, dict] = {}
        for _, wiz in wizards:
            ref = wiz.get("bolus")
            if isinstance(ref, dict):
                ref = ref.get("id")
            if isinstance(ref, str):
                wizard_by_bolus[ref] = wiz

        used_wizards = set()
        for t, rec in boluses:
            wiz = wizard_by_bolus.get(rec.get("id") or "")
            if wiz is not None:
                used_wizards.add(wiz.get("id"))
            doc = self._bolus_doc(rec, t, wiz)
            if doc is None:
                out.skip("bolus")
                continue
            out.treatments["bolus:%s" % (rec.get("id") or doc["created_at"])] = doc

        # Wizard entries without a delivered bolus still record carbs eaten.
        for t, wiz in wizards:
            if wiz.get("id") in used_wizards:
                continue
            carbs = _num(wiz.get("carbInput"))
            if not carbs:
                continue
            doc = self._base_treatment(wiz, t, "Carb Correction")
            doc["carbs"] = carbs
            doc["notes"] = "Bolus calculator entry (no bolus delivered)"
            out.treatments["wizard:%s" % (wiz.get("id") or doc["created_at"])] = doc

    def _bolus_doc(self, rec: dict, t: dt.datetime, wiz: Optional[dict]) -> Optional[dict]:
        sub = rec.get("subType", "normal")
        normal = _num(rec.get("normal")) or 0.0
        extended = _num(rec.get("extended")) or 0.0
        duration_ms = _num(rec.get("duration")) or 0.0
        total = normal + extended
        if total <= 0 and not wiz:
            return None

        carbs = _num(wiz.get("carbInput")) if wiz else None
        is_extended = extended > 0 or sub in ("square", "dual/square")

        if is_extended:
            event = "Combo Bolus"
        elif carbs:
            event = "Meal Bolus"
        else:
            event = "Correction Bolus"

        doc = self._base_treatment(rec, t, event)
        doc["insulin"] = _round(total)
        notes = []
        if is_extended:
            minutes = duration_ms / 60000
            doc["duration"] = round(minutes, 1)
            doc["enteredinsulin"] = _round(total)
            if total > 0:
                doc["splitNow"] = round(normal / total * 100)
                doc["splitExt"] = round(extended / total * 100)
            if minutes > 0:
                doc["relative"] = _round(extended / (minutes / 60))
        if sub == "automated":
            doc["automatic"] = True
            notes.append("Automated bolus")
        expected = (_num(rec.get("expectedNormal")) or normal) + (_num(rec.get("expectedExtended")) or extended)
        if expected - total > 0.001:
            notes.append("Interrupted: %.2fU of %.2fU delivered" % (total, expected))

        if wiz:
            if carbs:
                doc["carbs"] = carbs
            bg = _num(wiz.get("bgInput"))
            if bg:
                doc["glucose"] = int(round(to_mgdl(bg, (wiz.get("units") or {}).get("bg"))))
                doc["glucoseType"] = "Finger"
                doc["units"] = "mg/dl"
            rec_ins = wiz.get("recommended") or {}
            rec_total = sum(v for v in (_num(rec_ins.get(k)) for k in ("carb", "correction")) if v)
            if rec_total:
                notes.append("Recommended %.2fU" % rec_total)
            iob = _num(wiz.get("insulinOnBoard"))
            if iob is not None:
                notes.append("IOB %.2fU" % iob)
        if notes:
            doc["notes"] = "; ".join(notes)
        return doc

    # Carbs -------------------------------------------------------------

    def _food(self, items: List[Tuple[dt.datetime, dict]], out: Converted) -> None:
        for t, rec in items:
            carb = ((rec.get("nutrition") or {}).get("carbohydrate") or {})
            carbs = _num(carb.get("net"))
            if not carbs:
                out.skip("food")
                continue
            doc = self._base_treatment(rec, t, "Carb Correction")
            doc["carbs"] = carbs
            nutrition = rec.get("nutrition") or {}
            for key in ("fat", "protein"):
                v = _num((nutrition.get(key) or {}).get("total"))
                if v:
                    doc[key] = v
            absorption = _num(nutrition.get("estimatedAbsorptionDuration"))
            if absorption:
                doc["absorptionTime"] = round(absorption / 60)
            if rec.get("name"):
                doc["notes"] = rec["name"]
            out.treatments["food:%s" % (rec.get("id") or doc["created_at"])] = doc

    # Basal -------------------------------------------------------------

    def _basal(self, items: List[Tuple[dt.datetime, dict]], out: Converted) -> None:
        for t, rec in items:
            delivery = rec.get("deliveryType", "scheduled")
            rate = 0.0 if delivery == "suspend" else _num(rec.get("rate"))
            if rate is None:
                out.skip("basal")
                continue
            duration_ms = _num(rec.get("duration"))
            if duration_ms is None:
                duration_ms = _num(rec.get("expectedDuration")) or 0.0
            doc = self._base_treatment(rec, t, "Temp Basal")
            doc.update({
                "rate": _round(rate),
                "absolute": _round(rate),
                "duration": round(duration_ms / 60000, 2),
                "reason": delivery,
            })
            if delivery == "temp" and _num(rec.get("percent")) is not None:
                doc["percent"] = round((_num(rec.get("percent")) - 1) * 100)
            if delivery == "automated":
                doc["automatic"] = True
            if rec.get("scheduleName"):
                doc["notes"] = rec["scheduleName"]
            out.treatments["basal:%s" % (rec.get("id") or doc["created_at"])] = doc

    # Pen / manual insulin ---------------------------------------------

    def _insulin(self, items: List[Tuple[dt.datetime, dict]], out: Converted) -> None:
        for t, rec in items:
            dose = rec.get("dose") or {}
            total = _num(dose.get("total"))
            if total is None:
                total = (_num(dose.get("food")) or 0) + (_num(dose.get("correction")) or 0) or None
            if not total:
                out.skip("insulin")
                continue
            doc = self._base_treatment(rec, t, "Correction Bolus")
            doc["insulin"] = _round(total)
            formulation = rec.get("formulation") or {}
            name = formulation.get("name") or (formulation.get("simple") or {}).get("actingType")
            doc["notes"] = "Injection" + (" (%s)" % name if name else "")
            out.treatments["insulin:%s" % (rec.get("id") or doc["created_at"])] = doc

    # Device events -----------------------------------------------------

    def _device_events(self, items: List[Tuple[dt.datetime, dict]], out: Converted) -> None:
        for t, rec in items:
            sub = rec.get("subType")
            doc: Optional[dict] = None
            if sub == "reservoirChange":
                doc = self._base_treatment(rec, t, "Insulin Change")
            elif sub == "prime":
                target = rec.get("primeTarget")
                if target == "cannula":
                    doc = self._base_treatment(rec, t, "Site Change")
                else:
                    doc = self._base_treatment(rec, t, "Note")
                    doc["notes"] = "Tubing primed"
                vol = _num(rec.get("volume"))
                if vol:
                    doc["notes"] = (doc.get("notes", "") + " (%.2fU)" % vol).strip()
            elif sub == "status":
                status = rec.get("status")
                if status == "suspended":
                    doc = self._base_treatment(rec, t, "Suspend Pump")
                    d = _num(rec.get("duration"))
                    if d:
                        doc["duration"] = round(d / 60000, 1)
                elif status == "resumed":
                    doc = self._base_treatment(rec, t, "Resume Pump")
                if doc is not None:
                    reason = rec.get("reason") or {}
                    if isinstance(reason, dict) and reason:
                        doc["notes"] = ", ".join("%s: %s" % kv for kv in reason.items())
            elif sub == "alarm":
                doc = self._base_treatment(rec, t, "Note")
                doc["notes"] = "Pump alarm: %s" % (rec.get("alarmType") or "unknown")
            elif sub == "calibration":
                value = _num(rec.get("value"))
                if value is not None:
                    doc = self._base_treatment(rec, t, "BG Check")
                    doc.update({
                        "glucose": int(round(to_mgdl(value, rec.get("units")))),
                        "glucoseType": "Finger",
                        "units": "mg/dl",
                        "notes": "CGM calibration",
                    })
            elif sub == "pumpSettingsOverride":
                doc = self._base_treatment(rec, t, "Temporary Override")
                d = _num(rec.get("duration")) or _num(rec.get("expectedDuration"))
                if d:
                    doc["duration"] = round(d / 60000, 1)
                reason = rec.get("overridePreset") or rec.get("overrideType") or "override"
                doc["reason"] = reason
                doc["notes"] = reason
                target = rec.get("bgTarget") or {}
                low, high = _num(target.get("low")), _num(target.get("high"))
                if low is not None and high is not None:
                    units = (rec.get("units") or {}).get("bg")
                    doc["correctionRange"] = [round(to_mgdl(low, units)), round(to_mgdl(high, units))]
                if _num(rec.get("basalRateScaleFactor")):
                    doc["insulinNeedsScaleFactor"] = _num(rec.get("basalRateScaleFactor"))
            if doc is None:
                out.skip("deviceEvent/%s" % sub)
                continue
            out.treatments["event:%s" % (rec.get("id") or doc["created_at"] + doc["eventType"])] = doc

    # Exercise ----------------------------------------------------------

    def _activity(self, items: List[Tuple[dt.datetime, dict]], out: Converted) -> None:
        for t, rec in items:
            doc = self._base_treatment(rec, t, "Exercise")
            duration = rec.get("duration") or {}
            value = _num(duration.get("value"))
            if value is not None:
                factor = {"seconds": 1 / 60, "minutes": 1, "hours": 60}.get(duration.get("units", "seconds"), 1 / 60)
                doc["duration"] = round(value * factor, 1)
            parts = [p for p in (rec.get("name"), rec.get("activityType"), rec.get("reportedIntensity")) if p]
            if parts:
                doc["notes"] = ", ".join(parts)
            out.treatments["activity:%s" % (rec.get("id") or doc["created_at"])] = doc

    # Ketones -----------------------------------------------------------

    def _ketones(self, items: List[Tuple[dt.datetime, dict]], out: Converted) -> None:
        for t, rec in items:
            value = _num(rec.get("value"))
            if value is None:
                out.skip("bloodKetone")
                continue
            doc = self._base_treatment(rec, t, "Note")
            doc["notes"] = "Blood ketones: %.1f mmol/L" % value
            out.treatments["ketone:%s" % (rec.get("id") or doc["created_at"])] = doc


# Carbs and the bolus taken for them within this many seconds are shown as one Meal Bolus.
MEAL_PAIRING_SECONDS = 180


def _merge_meals(out: "Converted") -> None:
    """Join carbs with the bolus given for them into one Meal Bolus.

    Pumps that don't report bolus calculator records (e.g. twiist) log a meal as separate carb and
    bolus records a few seconds apart. Automated boluses are never paired with carbs.
    """
    carbs = [(k, d) for k, d in out.treatments.items()
             if d["eventType"] == "Carb Correction" and d.get("carbs") and not d.get("insulin")]
    boluses = [(k, d) for k, d in out.treatments.items()
               if d["eventType"] in ("Correction Bolus", "Combo Bolus") and not d.get("carbs")
               and not d.get("automatic") and d.get("insulin")]
    if not carbs or not boluses:
        return
    pairs = []
    for ck, cd in carbs:
        ct = parse_time(cd["created_at"])
        for bk, bd in boluses:
            gap = abs((parse_time(bd["created_at"]) - ct).total_seconds())
            if gap <= MEAL_PAIRING_SECONDS:
                pairs.append((gap, ck, bk))
    used = set()
    for _, ck, bk in sorted(pairs):
        if ck in used or bk in used:
            continue
        used.update((ck, bk))
        meal, bolus = out.treatments.pop(ck), out.treatments[bk]
        if bolus["eventType"] == "Correction Bolus":
            bolus["eventType"] = "Meal Bolus"
        for field_name in ("carbs", "fat", "protein", "absorptionTime"):
            if meal.get(field_name):
                bolus[field_name] = meal[field_name]
        notes = [n for n in (meal.get("notes"), bolus.get("notes")) if n]
        if notes:
            bolus["notes"] = "; ".join(notes)
        bolus["tidepool_food_id"] = meal.get("tidepool_id")


HEALTHKIT = "com.apple.HealthKit"


def _from_healthkit(rec: dict) -> bool:
    return (rec.get("origin") or {}).get("name") == HEALTHKIT


def _amount(rec: dict) -> Optional[float]:
    """The number that identifies a record of this type, for spotting copies."""
    t = rec.get("type")
    if t in ("cbg", "smbg"):
        v = _num(rec.get("value"))
        return None if v is None else to_mgdl(v, rec.get("units"))
    if t == "bolus":
        return (_num(rec.get("normal")) or 0) + (_num(rec.get("extended")) or 0)
    if t == "food":
        return _num(((rec.get("nutrition") or {}).get("carbohydrate") or {}).get("net"))
    if t == "insulin":
        return _num((rec.get("dose") or {}).get("total"))
    return None


def _drop_healthkit_copies(by_type: Dict[str, List[Tuple[dt.datetime, dict]]], out: "Converted") -> None:
    """Drop data Tidepool Mobile imported from Apple Health when the device also uploaded it directly.

    Pump apps (twiist, Loop, ...) write their doses, carbs and glucose to Apple Health; if Tidepool
    Mobile's Apple Health sync is on, Tidepool then holds everything twice.
    """
    for typ, items in by_type.items():
        direct = [(t, rec) for t, rec in items if not _from_healthkit(rec)]
        if not direct or len(direct) == len(items):
            continue
        if typ == "basal":
            # Apple Health splits basal differently, so segments can't be paired up; the pump's own
            # basal records already cover the whole period.
            keep = direct
        else:
            index: Dict[int, List[float]] = {}
            for t, rec in direct:
                a = _amount(rec)
                if a is not None:
                    index.setdefault(int(t.timestamp()), []).append(a)
            keep = []
            for t, rec in items:
                a = _amount(rec) if _from_healthkit(rec) else None
                if a is not None and _matches(index, t, a, 120, 0.01 if typ != "cbg" else 1):
                    continue
                keep.append((t, rec))
        dropped = len(items) - len(keep)
        if dropped:
            out.skipped["%s/apple-health-copy" % typ] = out.skipped.get("%s/apple-health-copy" % typ, 0) + dropped
            by_type[typ] = keep


def _matches(index: Dict[int, List[float]], t: dt.datetime, value: float, seconds: int, tolerance: float) -> bool:
    sec = int(t.timestamp())
    for s in range(sec - seconds, sec + seconds + 1):
        if any(abs(v - value) < tolerance for v in index.get(s, ())):
            return True
    return False


def _is_display_only(rec: dict) -> bool:
    """LoopKit marks CGM samples it writes to HealthKit as display-only."""
    payload = rec.get("payload")
    if not isinstance(payload, dict):
        return False
    return any(str(k).endswith("GlucoseIsDisplayOnly") and v not in (0, False, None, "0", "false")
               for k, v in payload.items())


def _matches_cgm(cgm_by_second: Dict[int, List[float]], t: dt.datetime, mgdl: float) -> bool:
    return _matches(cgm_by_second, t, mgdl, 60, 1)


def _direction_from_rate(mgdl_per_min: float) -> str:
    r = mgdl_per_min
    if r <= -3:
        return "DoubleDown"
    if r <= -2:
        return "SingleDown"
    if r <= -1:
        return "FortyFiveDown"
    if r < 1:
        return "Flat"
    if r < 2:
        return "FortyFiveUp"
    if r < 3:
        return "SingleUp"
    return "DoubleUp"


# ---------------------------------------------------------------- profiles

def _hhmm(start_ms: float) -> Tuple[str, int]:
    secs = int(start_ms // 1000)
    return "%02d:%02d" % (secs // 3600, (secs % 3600) // 60), secs


def _per_schedule(settings: dict, plural: str, singular: str, name: str) -> List[dict]:
    """Pumps report either a per-schedule dict (plural key) or one shared list (singular key)."""
    many = settings.get(plural)
    if isinstance(many, dict) and many:
        if name in many:
            return many[name] or []
        active = settings.get("activeSchedule")
        if active in many:
            return many[active] or []
        return next(iter(many.values())) or []
    one = settings.get(singular)
    return one if isinstance(one, list) else []


def _dia_hours(settings: dict, name: str, default: float) -> float:
    bolus = settings.get("boluses")
    if isinstance(bolus, dict) and bolus:
        bolus = bolus.get(name) or bolus.get(settings.get("activeSchedule")) or next(iter(bolus.values()))
    else:
        bolus = settings.get("bolus")
    insulin = ((bolus or {}).get("calculator") or {}).get("insulin") or {}
    duration = _num(insulin.get("duration"))
    if duration:
        units = (insulin.get("units") or "hours").lower()
        return duration / 60 if units.startswith("min") else duration
    return default


def pump_settings_to_profile(settings: dict, ns_units: str, dia: float = 4.0, carbs_hr: float = 20,
                             delay: float = 20, timezone: Optional[str] = None,
                             entered_by: str = "tidepoolsync") -> Optional[dict]:
    """Build a Nightscout profile document from a Tidepool pumpSettings record."""
    bg_units = (settings.get("units") or {}).get("bg")
    schedules = settings.get("basalSchedules") or {}
    if not isinstance(schedules, dict) or not schedules:
        return None
    t = parse_time(settings["time"])
    profile_units = "mmol" if ns_units.lower().startswith("mmol") else "mg/dl"

    def bg(v: float) -> float:
        return to_units(to_mgdl(v, bg_units), profile_units)

    store = {}
    for name, basal in schedules.items():
        if not basal:
            continue
        entry: dict = {
            "dia": dia_value(_dia_hours(settings, name, dia)),
            "carbs_hr": str(carbs_hr),
            "delay": str(delay),
            "units": profile_units,
            "startDate": "1970-01-01T00:00:00.000Z",
            "basal": [],
            "carbratio": [],
            "sens": [],
            "target_low": [],
            "target_high": [],
        }
        if timezone:
            entry["timezone"] = timezone
        for seg in sorted(basal, key=lambda s: s.get("start", 0)):
            hhmm, secs = _hhmm(seg.get("start", 0))
            entry["basal"].append({"time": hhmm, "timeAsSeconds": secs, "value": _num(seg.get("rate")) or 0})
        for seg in sorted(_per_schedule(settings, "carbRatios", "carbRatio", name), key=lambda s: s.get("start", 0)):
            hhmm, secs = _hhmm(seg.get("start", 0))
            entry["carbratio"].append({"time": hhmm, "timeAsSeconds": secs, "value": _num(seg.get("amount"))})
        for seg in sorted(_per_schedule(settings, "insulinSensitivities", "insulinSensitivity", name),
                          key=lambda s: s.get("start", 0)):
            hhmm, secs = _hhmm(seg.get("start", 0))
            entry["sens"].append({"time": hhmm, "timeAsSeconds": secs, "value": bg(_num(seg.get("amount")) or 0)})
        for seg in sorted(_per_schedule(settings, "bgTargets", "bgTarget", name), key=lambda s: s.get("start", 0)):
            hhmm, secs = _hhmm(seg.get("start", 0))
            low, high = _target_range(seg)
            if low is None:
                continue
            entry["target_low"].append({"time": hhmm, "timeAsSeconds": secs, "value": bg(low)})
            entry["target_high"].append({"time": hhmm, "timeAsSeconds": secs, "value": bg(high)})
        for key in ("carbratio", "sens"):
            entry[key] = [s for s in entry[key] if s["value"]]
        store[name] = entry

    if not store:
        return None
    default = settings.get("activeSchedule")
    if default not in store:
        default = next(iter(store))
    return {
        "defaultProfile": default,
        "store": store,
        "startDate": ns_time(t),
        "mills": epoch_ms(t),
        "units": profile_units,
        "enteredBy": entered_by,
        "created_at": ns_time(t),
        "tidepool_id": settings.get("id"),
    }


def dia_value(hours: float) -> str:
    # Nightscout expects these top-level profile fields as strings.
    return ("%g" % round(hours, 2))


def _target_range(seg: dict) -> Tuple[Optional[float], Optional[float]]:
    low, high = _num(seg.get("low")), _num(seg.get("high"))
    target, rng = _num(seg.get("target")), _num(seg.get("range"))
    if low is not None and high is not None:
        return low, high
    if target is not None:
        if rng is not None:
            return target - rng, target + rng
        if high is not None:
            return target, high
        return target, target
    return low, high if high is not None else low


def profile_signature(profile: dict) -> str:
    """Comparable representation of the parts of a profile that matter."""
    import json
    store = {}
    for name, p in (profile.get("store") or {}).items():
        store[name] = {k: p.get(k) for k in ("basal", "carbratio", "sens", "target_low", "target_high", "dia", "units")}
        for k in ("basal", "carbratio", "sens", "target_low", "target_high"):
            store[name][k] = [(int(s.get("timeAsSeconds", 0)), round(float(s.get("value") or 0), 3)) for s in (p.get(k) or [])]
        store[name]["dia"] = str(p.get("dia"))
    return json.dumps({"default": profile.get("defaultProfile"), "store": store}, sort_keys=True)
