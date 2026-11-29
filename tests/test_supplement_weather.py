"""Scientific/time-boundary and provenance regression tests for supplementation."""
import csv
import hashlib
import importlib.util
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("supplement", Path(__file__).parents[1] / "scripts/supplement_weather.py")
wx = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wx)


class SupplementTests(unittest.TestCase):
    def write(self, root, relative, rows):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        return path

    def regular_samples(self, day, interval=5, value=10):
        start, end = wx.boundaries(day)
        count = int((end - start).total_seconds() / (interval * 60))
        return [(start + timedelta(minutes=interval * index), value) for index in range(count + 1)]

    def hourly_means(self, day, value=100):
        start, end = wx.boundaries(day)
        hours = int((end - start).total_seconds() / 3600)
        return [(start + timedelta(hours=index, minutes=31), value) for index in range(hours + 1)]

    def test_metar_precision_missing_values_duplicates_and_freezing(self):
        text = "\n".join([
            "station,valid,tmpf,metar",
            "HQM,2026-10-01 07:00,M,KHQM RMK T10051020 MADISHF",
            "HQM,2026-10-01 07:00,32,KHQM",  # Rounded duplicate must not overwrite precise T group.
            "HQM,2026-10-01 07:05,32,KHQM",
            "HQM,2026-10-01 07:10,M,KHQM",
            "HQM,2026-10-01 07:15,NaN,KHQM",
            "OTHER,2026-10-01 07:20,80,OTHER RMK T02670200",
        ])
        parsed = wx.parse_hqm(text)
        self.assertEqual([sample[1] for sample in parsed], [-0.5, 0.0])
        self.assertEqual(parsed[0][0].tzinfo, wx.UTC)

    def test_pacific_day_has_correct_dst_duration(self):
        for day, hours in ((date(2026, 3, 8), 23), (date(2026, 11, 1), 25), (date(2026, 10, 1), 24)):
            start, end = wx.boundaries(day)
            self.assertEqual((end - start).total_seconds(), hours * 3600)
            result = wx.solar_daily(self.hourly_means(day), day)
            self.assertTrue(result["complete"])
            self.assertAlmostEqual(result["kwh_m2"], hours * 0.1)

    def test_hour_ending_solar_splits_midnight_and_keeps_zero(self):
        day = date(2026, 10, 1)
        samples = self.hourly_means(day, 0)
        # First measurement contributes the final 31 minutes of its preceding hour;
        # last measurement contributes its first 29 minutes to this local date.
        samples[0] = (samples[0][0], 600)
        samples[-1] = (samples[-1][0], 1200)
        result = wx.solar_daily(samples, day)
        self.assertTrue(result["complete"])
        self.assertEqual(result["kwh_m2"], round(0.6 * 31 / 60 + 1.2 * 29 / 60, 3))
        self.assertEqual(result["coverage"]["covered_hours"], 24)
        zero = wx.solar_daily(self.hourly_means(day, 0), day)
        self.assertTrue(zero["complete"])
        self.assertEqual(zero["kwh_m2"], 0)

    def test_missing_hour_is_not_treated_as_zero_or_scaled_to_full_day(self):
        day = date(2026, 10, 1)
        samples = self.hourly_means(day)
        del samples[12]
        result = wx.solar_daily(samples, day)
        self.assertFalse(result["complete"])
        self.assertIsNone(result["kwh_m2"])
        self.assertEqual(result["partial_kwh_m2"], 2.3)
        self.assertEqual(result["coverage"]["covered_hours"], 23)

    def test_shef_parse_excludes_daily_temperature_rows_and_invalid_solar(self):
        data = "station,utc_valid,RWIRGZZ,TAIRGNZ\nBKBW1,2026-10-01 07:31:00,0,\nBKBW1,2026-10-01 12:00:00,,41\nBKBW1,2026-10-01 12:31:00,2367.8,\nBKBW1,2026-10-01 13:31:00,-1,\nBKBW1,2026-10-01 14:31:00,100,\n"
        self.assertEqual([value for _, value in wx.parse_bkbw1(data)], [0, 100])

    def test_temperature_mean_is_time_weighted_and_long_gap_rejected(self):
        day = date(2026, 10, 1)
        start, _ = wx.boundaries(day)
        irregular = [(start, 0), (start + timedelta(minutes=5), 10), (start + timedelta(minutes=20), 10)]
        self.assertAlmostEqual(wx.sample_daily(irregular, day)["avg"], 8.75)
        sparse = [(start, 10), (start + timedelta(hours=12), 30)]
        self.assertEqual(wx.sample_daily(sparse, day)["coverage"]["fraction"], 0)

    def test_derived_records_preserve_onsite_fields_and_raw_files(self):
        day = date(2026, 10, 1)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = self.write(root, "data/daily/2026-10.csv", [{
                "date_local": str(day), "temperature_avg_c": "9.34", "temperature_high_c": "", "temperature_low_c": "8",
                "rain_total_mm": "7.6", "solar_peak_w_m2": "2367.8", "solar_energy_kwh_m2": "0.115",
            }])
            self.write(root, "data/observations/2026-10.csv", [{
                "timestamp_utc": wx.utc_text(wx.boundaries(day)[0] + timedelta(hours=10)),
                "solar_radiation_w_m2": "2367.8",
            }])
            before = hashlib.sha256(original.read_bytes()).hexdigest()
            output = wx.derive(root, day, day, self.regular_samples(day), self.hourly_means(day))
            row = output["daily"][0]
            self.assertEqual(row["avg_c"], 9.34)
            self.assertEqual(row["high_c"], 10)
            self.assertEqual(row["low_c"], 8)
            self.assertEqual(row["rain_mm"], 7.6)
            self.assertEqual(row["temperature_source"], "mixed")
            self.assertEqual(row["temperature_sources"]["avg_c"], "brambley")
            self.assertEqual(row["temperature_sources"]["high_c"], "hqm")
            self.assertEqual(row["solar_source"], "bkbw1")
            self.assertEqual(row["solar_max_w_m2"], 100)
            self.assertEqual(row["solar_avg_w_m2"], 100)
            self.assertEqual(row["solar_rejection_reason"], "invalid_onsite_solar_reading")
            self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), before)

    def test_contradictory_donor_temperature_fields_are_rejected_not_onsite_values(self):
        day = date(2026, 10, 1)
        cases = [
            # Onsite mean exceeds donor high: retain onsite mean/low; reject high.
            ({"temperature_avg_c": "12.34", "temperature_high_c": "", "temperature_low_c": "8"},
             {"avg_c": 12.34, "high_c": None, "low_c": 8}),
            # Onsite high is below both donor mean and low: reject both donors.
            ({"temperature_avg_c": "", "temperature_high_c": "7", "temperature_low_c": ""},
             {"avg_c": None, "high_c": 7, "low_c": None}),
            # Onsite low is above donor mean: reject donor mean/high, retain low.
            ({"temperature_avg_c": "", "temperature_high_c": "", "temperature_low_c": "12"},
             {"avg_c": None, "high_c": None, "low_c": 12}),
        ]
        for supplied, expected in cases:
            with self.subTest(supplied=supplied), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                original = self.write(root, "data/daily/2026-10.csv", [{"date_local": str(day), **supplied}])
                before = original.read_bytes()
                row = wx.derive(root, day, day, self.regular_samples(day), [])["daily"][0]
                self.assertEqual({field: row[field] for field in expected}, expected)
                self.assertEqual(row["temperature_rejection_reason"], "inconsistent_external_temperature")
                for field, value in expected.items():
                    self.assertEqual(row["temperature_sources"][field], "brambley" if value is not None else None)
                self.assertEqual(original.read_bytes(), before)

    def test_incomplete_donor_leaves_rejected_solar_group_null(self):
        day = date(2026, 10, 1)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write(root, "data/daily/2026-10.csv", [{
                "date_local": str(day), "solar_peak_w_m2": "2367.8", "solar_energy_kwh_m2": "0.115",
            }])
            output = wx.derive(root, day, day, [], self.hourly_means(day)[:-2])
            row = output["daily"][0]
            for field in ("solar_energy_kwh_m2", "solar_avg_w_m2", "solar_max_w_m2", "solar_source"):
                self.assertIsNone(row[field])
            self.assertFalse(output["solar_daily"][0]["complete"])

    def test_valid_onsite_solar_is_retained_without_donor(self):
        day = date(2026, 10, 1)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write(root, "data/daily/2026-10.csv", [{
                "date_local": str(day), "solar_energy_kwh_m2": "2.391", "solar_peak_w_m2": "100",
            }])
            self.write(root, "data/observations/2026-10.csv", [
                {"timestamp_utc": wx.utc_text(stamp), "solar_radiation_w_m2": value}
                for stamp, value in self.regular_samples(day, value=100)
            ])
            row = wx.derive(root, day, day, [], [])["daily"][0]
            self.assertEqual(row["solar_source"], "brambley")
            self.assertEqual(row["solar_energy_kwh_m2"], 2.391)

    def test_failed_refresh_preserves_cached_provider_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "data/supplemental/source_data/hqm/2026-10.csv"
            path.parent.mkdir(parents=True)
            path.write_text("unchanged")
            with patch.object(wx, "request_csv", side_effect=RuntimeError("source unavailable")):
                with self.assertRaises(RuntimeError):
                    wx.cached_source(root, "hqm", "2026-10", date(2026, 10, 1), date(2026, 11, 1), force=True)
            self.assertEqual(path.read_text(), "unchanged")

    def test_month_requires_all_days_and_counts_onsite_and_external_sources(self):
        first, last = date(2026, 10, 1), date(2026, 10, 31)
        samples = {}
        for day in wx.dates(first, last):
            samples.update(self.regular_samples(day))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write(root, "data/daily/2026-10.csv", [{
                "date_local": str(first), "temperature_avg_c": "20", "temperature_high_c": "25", "temperature_low_c": "15",
            }])
            output = wx.derive(root, first, last, sorted(samples.items()), [])
            month = output["monthly_temperature"][0]
            self.assertEqual((month["onsite_days"], month["external_days"]), (1, 30))
            self.assertEqual(month["max_c"], 25)
            self.assertEqual(month["missing_days"], 0)
            self.assertEqual(wx.derive(root, first, last, [], [])["monthly_temperature"], [])


if __name__ == "__main__":
    unittest.main()
