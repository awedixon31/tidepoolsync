import unittest

from tidepoolsync.convert import (
    Converter, parse_time, profile_signature, pump_settings_to_profile,
)
from tidepoolsync.config import ALL_FEATURES

MMOL = "mmol/L"


def conv(records, features=ALL_FEATURES):
    return Converter(features).convert(records)


class TimeTests(unittest.TestCase):
    def test_parse_variants(self):
        for s in ("2024-03-01T12:00:00Z", "2024-03-01T12:00:00.000Z", "2024-03-01T12:00:00.1234567Z",
                  "2024-03-01T13:00:00+01:00"):
            t = parse_time(s)
            self.assertEqual((t.hour, t.minute), (12, 0), s)


class CgmTests(unittest.TestCase):
    def test_cbg_to_sgv_with_direction(self):
        out = conv([
            {"id": "a", "type": "cbg", "time": "2024-03-01T12:00:00.000Z", "value": 5.55, "units": MMOL,
             "timezoneOffset": -420},
            {"id": "b", "type": "cbg", "time": "2024-03-01T12:05:00.000Z", "value": 6.25, "units": MMOL},
            {"id": "c", "type": "cbg", "time": "2024-03-01T12:10:00.000Z", "value": 6.7, "units": MMOL,
             "trend": "rapidFall"},
        ])
        a, b, c = out.entries["sgv:a"], out.entries["sgv:b"], out.entries["sgv:c"]
        self.assertEqual(a["sgv"], 100)
        self.assertEqual(a["type"], "sgv")
        self.assertEqual(a["date"], 1709294400000)
        self.assertEqual(a["dateString"], "2024-03-01T12:00:00.000Z")
        self.assertEqual(a["utcOffset"], -420)
        self.assertEqual(a["direction"], "NONE")
        self.assertEqual(b["sgv"], 113)
        self.assertEqual(b["delta"], 12.6)
        self.assertEqual(b["direction"], "SingleUp")  # ~2.5 mg/dL/min
        self.assertEqual(c["direction"], "DoubleDown")  # explicit trend wins

    def test_duplicate_ids_collapse(self):
        rec = {"id": "a", "type": "cbg", "time": "2024-03-01T12:00:00Z", "value": 5.5, "units": MMOL}
        self.assertEqual(len(conv([rec, dict(rec)]).entries), 1)

    def test_smbg(self):
        out = conv([{"id": "s", "type": "smbg", "time": "2024-03-01T12:00:00Z", "value": 180, "units": "mg/dL"}])
        self.assertEqual(out.entries["mbg:s"]["mbg"], 180)
        t = out.treatments["smbg:s"]
        self.assertEqual((t["eventType"], t["glucose"], t["glucoseType"], t["units"]),
                         ("BG Check", 180, "Finger", "mg/dl"))


    def test_smbg_copy_of_cgm_is_skipped(self):
        out = conv([
            {"id": "c", "type": "cbg", "time": "2026-02-21T22:00:51Z", "value": 11.71208, "units": MMOL},
            {"id": "s", "type": "smbg", "time": "2026-02-21T22:00:51Z", "value": 11.71208, "units": MMOL},
        ])
        self.assertIn("sgv:c", out.entries)
        self.assertNotIn("mbg:s", out.entries)
        self.assertEqual(out.treatments, {})
        self.assertEqual(out.skipped.get("smbg/cgm-copy"), 1)

    def test_smbg_display_only_flag_is_skipped(self):
        out = conv([{"id": "s", "type": "smbg", "time": "2026-02-21T22:00:51Z", "value": 11.7, "units": MMOL,
                     "payload": {"com.loopkit.GlucoseKit.HKMetadataKey.GlucoseIsDisplayOnly": 1}}])
        self.assertEqual((out.entries, out.treatments), ({}, {}))

    def test_real_fingerstick_near_cgm_is_kept(self):
        out = conv([
            {"id": "c", "type": "cbg", "time": "2024-03-01T12:00:00Z", "value": 150, "units": "mg/dL"},
            {"id": "s", "type": "smbg", "time": "2024-03-01T12:00:30Z", "value": 180, "units": "mg/dL"},
        ])
        self.assertIn("mbg:s", out.entries)
        self.assertIn("smbg:s", out.treatments)


class AppleHealthCopyTests(unittest.TestCase):
    HK = {"name": "com.apple.HealthKit", "type": "service"}
    PUMP = {"name": "com.dekaresearch.twiist", "type": "device"}

    def test_copies_of_pump_data_are_dropped(self):
        out = conv([
            {"id": "b", "type": "bolus", "subType": "normal", "normal": 6.88, "time": "2026-03-27T15:50:16Z",
             "origin": self.PUMP},
            {"id": "bh", "type": "bolus", "subType": "normal", "normal": 6.88, "time": "2026-03-27T15:50:15Z",
             "origin": self.HK},
            {"id": "f", "type": "food", "nutrition": {"carbohydrate": {"net": 30}, "estimatedAbsorptionDuration": 1800},
             "time": "2026-03-27T15:50:09Z", "origin": self.PUMP},
            {"id": "fh", "type": "food", "nutrition": {"carbohydrate": {"net": 30}},
             "time": "2026-03-27T15:50:08Z", "origin": self.HK},
            {"id": "ba", "type": "basal", "deliveryType": "automated", "rate": 1, "duration": 300000,
             "time": "2026-03-27T15:00:00Z", "origin": self.PUMP},
            {"id": "bah", "type": "basal", "deliveryType": "temp", "rate": 1, "duration": 600000,
             "time": "2026-03-27T15:00:00Z", "origin": self.HK},
        ])
        self.assertEqual(sorted(out.treatments), ["basal:ba", "bolus:b"])  # food merged into the bolus
        self.assertEqual((out.treatments["bolus:b"]["eventType"], out.treatments["bolus:b"]["carbs"]), ("Meal Bolus", 30))
        self.assertEqual(out.skipped["bolus/apple-health-copy"], 1)

    def test_apple_health_only_data_is_kept(self):
        out = conv([
            {"id": "bh", "type": "bolus", "subType": "normal", "normal": 2, "time": "2026-03-27T15:50:15Z",
             "origin": self.HK},
            {"id": "b", "type": "bolus", "subType": "normal", "normal": 5, "time": "2026-03-27T15:50:16Z",
             "origin": self.PUMP},
            {"id": "fh", "type": "food", "nutrition": {"carbohydrate": {"net": 20}},
             "time": "2026-03-27T18:00:00Z", "origin": self.HK},
        ])
        self.assertEqual(sorted(out.treatments), ["bolus:b", "bolus:bh", "food:fh"])


class MealPairingTests(unittest.TestCase):
    def test_carbs_and_bolus_become_meal_bolus(self):
        out = conv([
            {"id": "f", "type": "food", "name": "Lunch", "time": "2026-03-23T17:14:41Z",
             "nutrition": {"carbohydrate": {"net": 30}, "estimatedAbsorptionDuration": 1800}},
            {"id": "b", "type": "bolus", "subType": "normal", "normal": 3.57, "time": "2026-03-23T17:14:47Z"},
            {"id": "a", "type": "bolus", "subType": "automated", "normal": 0.4, "time": "2026-03-23T17:15:00Z"},
            {"id": "c", "type": "bolus", "subType": "normal", "normal": 1, "time": "2026-03-23T19:00:00Z"},
        ])
        self.assertNotIn("food:f", out.treatments)
        meal = out.treatments["bolus:b"]
        self.assertEqual((meal["eventType"], meal["carbs"], meal["insulin"], meal["absorptionTime"], meal["notes"]),
                         ("Meal Bolus", 30, 3.57, 30, "Lunch"))
        self.assertEqual(meal["created_at"], "2026-03-23T17:14:47.000Z")
        self.assertTrue(out.treatments["bolus:a"]["automatic"])
        self.assertNotIn("carbs", out.treatments["bolus:a"])
        self.assertEqual(out.treatments["bolus:c"]["eventType"], "Correction Bolus")

    def test_two_close_meals_pair_with_nearest_bolus(self):
        out = conv([
            {"id": "f1", "type": "food", "time": "2026-03-24T02:23:03Z", "nutrition": {"carbohydrate": {"net": 50}}},
            {"id": "b1", "type": "bolus", "subType": "normal", "normal": 7.94, "time": "2026-03-24T02:23:16Z"},
            {"id": "f2", "type": "food", "time": "2026-03-24T02:25:00Z", "nutrition": {"carbohydrate": {"net": 20}}},
            {"id": "b2", "type": "bolus", "subType": "normal", "normal": 2, "time": "2026-03-24T02:25:05Z"},
        ])
        self.assertEqual((out.treatments["bolus:b1"]["carbs"], out.treatments["bolus:b2"]["carbs"]), (50, 20))
        self.assertEqual(len(out.treatments), 2)

    def test_carbs_far_from_bolus_stay_separate(self):
        out = conv([
            {"id": "f", "type": "food", "time": "2026-03-23T17:00:00Z", "nutrition": {"carbohydrate": {"net": 15}}},
            {"id": "b", "type": "bolus", "subType": "normal", "normal": 2, "time": "2026-03-23T17:10:00Z"},
        ])
        self.assertEqual(sorted(d["eventType"] for d in out.treatments.values()), ["Carb Correction", "Correction Bolus"])


class BolusTests(unittest.TestCase):
    def test_meal_bolus_from_wizard(self):
        out = conv([
            {"id": "b1", "type": "bolus", "subType": "normal", "normal": 4.5, "time": "2024-03-01T12:00:00Z"},
            {"id": "w1", "type": "wizard", "bolus": "b1", "carbInput": 45, "bgInput": 8.0,
             "units": {"bg": MMOL, "carb": "grams"}, "insulinOnBoard": 0.5,
             "recommended": {"carb": 4.5, "correction": 0.5}, "time": "2024-03-01T12:00:00Z"},
        ])
        self.assertEqual(len(out.treatments), 1)
        t = out.treatments["bolus:b1"]
        self.assertEqual(t["eventType"], "Meal Bolus")
        self.assertEqual(t["insulin"], 4.5)
        self.assertEqual(t["carbs"], 45)
        self.assertEqual(t["glucose"], 144)
        self.assertIn("IOB 0.50U", t["notes"])

    def test_correction_and_automated(self):
        out = conv([
            {"id": "b1", "type": "bolus", "subType": "normal", "normal": 1.0, "time": "2024-03-01T12:00:00Z"},
            {"id": "b2", "type": "bolus", "subType": "automated", "normal": 0.3, "time": "2024-03-01T13:00:00Z"},
        ])
        self.assertEqual(out.treatments["bolus:b1"]["eventType"], "Correction Bolus")
        self.assertTrue(out.treatments["bolus:b2"]["automatic"])

    def test_extended_bolus(self):
        out = conv([{"id": "b", "type": "bolus", "subType": "dual/square", "normal": 2, "extended": 2,
                     "duration": 7200000, "time": "2024-03-01T12:00:00Z"}])
        t = out.treatments["bolus:b"]
        self.assertEqual(t["eventType"], "Combo Bolus")
        self.assertEqual((t["insulin"], t["duration"], t["splitNow"], t["splitExt"], t["relative"]),
                         (4, 120, 50, 50, 1.0))

    def test_interrupted_bolus_noted(self):
        out = conv([{"id": "b", "type": "bolus", "subType": "normal", "normal": 1, "expectedNormal": 3,
                     "time": "2024-03-01T12:00:00Z"}])
        self.assertIn("Interrupted", out.treatments["bolus:b"]["notes"])

    def test_wizard_without_bolus_keeps_carbs(self):
        out = conv([{"id": "w", "type": "wizard", "carbInput": 20, "time": "2024-03-01T12:00:00Z"}])
        self.assertEqual(out.treatments["wizard:w"]["eventType"], "Carb Correction")
        self.assertEqual(out.treatments["wizard:w"]["carbs"], 20)

    def test_feature_filter(self):
        out = conv([{"id": "b", "type": "bolus", "normal": 1, "time": "2024-03-01T12:00:00Z"}], features={"cgm"})
        self.assertEqual(out.treatments, {})


class OtherTypeTests(unittest.TestCase):
    def test_food(self):
        out = conv([{"id": "f", "type": "food", "time": "2024-03-01T12:00:00Z",
                     "nutrition": {"carbohydrate": {"net": 30, "units": "grams"},
                                   "estimatedAbsorptionDuration": 10800}}])
        t = out.treatments["food:f"]
        self.assertEqual((t["eventType"], t["carbs"], t["absorptionTime"]), ("Carb Correction", 30, 180))

    def test_basal(self):
        out = conv([
            {"id": "1", "type": "basal", "deliveryType": "scheduled", "rate": 0.85, "duration": 1800000,
             "time": "2024-03-01T12:00:00Z", "scheduleName": "Weekday"},
            {"id": "2", "type": "basal", "deliveryType": "suspend", "duration": 600000,
             "time": "2024-03-01T12:30:00Z"},
            {"id": "3", "type": "basal", "deliveryType": "automated", "rate": 1.2, "duration": 300000,
             "time": "2024-03-01T12:40:00Z"},
        ])
        self.assertEqual((out.treatments["basal:1"]["rate"], out.treatments["basal:1"]["duration"]), (0.85, 30))
        self.assertEqual(out.treatments["basal:2"]["rate"], 0)
        self.assertTrue(out.treatments["basal:3"]["automatic"])
        self.assertTrue(all(t["eventType"] == "Temp Basal" for t in out.treatments.values()))

    def test_device_events(self):
        out = conv([
            {"id": "1", "type": "deviceEvent", "subType": "reservoirChange", "time": "2024-03-01T12:00:00Z"},
            {"id": "2", "type": "deviceEvent", "subType": "prime", "primeTarget": "cannula", "volume": 0.3,
             "time": "2024-03-01T12:01:00Z"},
            {"id": "3", "type": "deviceEvent", "subType": "status", "status": "suspended",
             "reason": {"suspended": "manual"}, "duration": 600000, "time": "2024-03-01T12:02:00Z"},
            {"id": "4", "type": "deviceEvent", "subType": "pumpSettingsOverride", "overrideType": "physicalActivity",
             "duration": 3600000, "time": "2024-03-01T12:03:00Z"},
            {"id": "5", "type": "deviceEvent", "subType": "timeChange", "time": "2024-03-01T12:04:00Z"},
        ])
        types = {k: v["eventType"] for k, v in out.treatments.items()}
        self.assertEqual(types, {"event:1": "Insulin Change", "event:2": "Site Change",
                                 "event:3": "Suspend Pump", "event:4": "Temporary Override"})
        self.assertEqual(out.treatments["event:4"]["duration"], 60)
        self.assertEqual(out.skipped, {"deviceEvent/timeChange": 1})

    def test_activity_and_insulin(self):
        out = conv([
            {"id": "a", "type": "physicalActivity", "name": "Run", "duration": {"value": 1800, "units": "seconds"},
             "time": "2024-03-01T12:00:00Z"},
            {"id": "i", "type": "insulin", "dose": {"total": 6, "units": "Units"},
             "formulation": {"name": "Humalog"}, "time": "2024-03-01T13:00:00Z"},
        ])
        self.assertEqual(out.treatments["activity:a"]["duration"], 30)
        self.assertEqual(out.treatments["insulin:i"]["insulin"], 6)
        self.assertIn("Humalog", out.treatments["insulin:i"]["notes"])


SETTINGS = {
    "id": "ps1", "type": "pumpSettings", "time": "2024-03-01T00:00:00Z", "activeSchedule": "Weekday",
    "units": {"bg": MMOL, "carb": "grams"},
    "basalSchedules": {
        "Weekday": [{"start": 0, "rate": 0.8}, {"start": 21600000, "rate": 1.0}],
        "Weekend": [{"start": 0, "rate": 0.7}],
    },
    "carbRatios": {"Weekday": [{"start": 0, "amount": 10}], "Weekend": [{"start": 0, "amount": 12}]},
    "insulinSensitivities": {"Weekday": [{"start": 0, "amount": 2.775}]},
    "bgTargets": {"Weekday": [{"start": 0, "target": 6.105}]},
    "boluses": {"Weekday": {"calculator": {"insulin": {"duration": 300, "units": "minutes"}}}},
}


class ProfileTests(unittest.TestCase):
    def test_profile_mgdl(self):
        p = pump_settings_to_profile(SETTINGS, "mg/dl")
        self.assertEqual(p["defaultProfile"], "Weekday")
        wd = p["store"]["Weekday"]
        self.assertEqual(wd["basal"], [{"time": "00:00", "timeAsSeconds": 0, "value": 0.8},
                                       {"time": "06:00", "timeAsSeconds": 21600, "value": 1.0}])
        self.assertEqual(wd["sens"][0]["value"], 50)
        self.assertEqual((wd["target_low"][0]["value"], wd["target_high"][0]["value"]), (110, 110))
        self.assertEqual(wd["dia"], "5")
        we = p["store"]["Weekend"]
        self.assertEqual(we["carbratio"][0]["value"], 12)
        self.assertEqual(we["sens"][0]["value"], 50)  # falls back to active schedule's ISF
        self.assertEqual(we["dia"], "5")

    def test_profile_mmol_and_signature(self):
        p = pump_settings_to_profile(SETTINGS, "mmol")
        self.assertEqual(p["store"]["Weekday"]["sens"][0]["value"], 2.8)
        q = pump_settings_to_profile(dict(SETTINGS, time="2024-04-01T00:00:00Z", id="ps2"), "mmol")
        self.assertEqual(profile_signature(p), profile_signature(q))


if __name__ == "__main__":
    unittest.main()
