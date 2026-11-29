#!/usr/bin/env python3
"""Build a provenance-preserving weather supplement without editing station records."""
from __future__ import annotations

import argparse
import calendar
import csv
import io
import json
import math
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("America/Los_Angeles")
UTC = timezone.utc
START_DATE = date(2026, 10, 1)
TEMPERATURE_MIN_COVERAGE = 0.95
MAX_SAMPLE_GAP_SECONDS = 20 * 60
SOLAR_MAX_W_M2 = 1600.0
TEMPERATURE_T_GROUP = re.compile(r"\bT([01])(\d{3})([01])(\d{3})\b")
SOURCES = {
    "brambley": {
        "id": "brambley", "label": "Brambley station", "kind": "onsite_observation",
        "url": "https://github.com/TrentinP/brambley-weather",
    },
    "hqm": {
        "id": "HQM", "label": "Hoquiam Bowerman Airport (HQM)",
        "kind": "nearby_station_observation", "provider": "Iowa Environmental Mesonet / NOAA ASOS",
        "url": "https://mesonet.agron.iastate.edu/sites/site.php?station=HQM&network=WA_ASOS",
        "data_url": "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py",
        "method": "Daily extrema of available five-minute, routine and special METAR temperature samples; time-weighted daily mean. These are sampled extrema, not a replacement for Brambley instrument records.",
        "decoder_reference": "https://www.weather.gov/lot/weather_observations_faq",
        "maximum_interpolated_gap_minutes": 20,
        "minimum_coverage_fraction": TEMPERATURE_MIN_COVERAGE,
    },
    "bkbw1": {
        "id": "BKBW1", "label": "Black Knob RAWS (BKBW1)",
        "kind": "nearby_station_observation", "provider": "NOAA HADS via Iowa Environmental Mesonet",
        "url": "https://mesonet.agron.iastate.edu/sites/site.php?station=BKBW1&network=WA_DCP",
        "data_url": "https://mesonet.agron.iastate.edu/cgi-bin/request/hads.py",
        "variable": "RWIRGZZ", "units": "W/m²", "averaging_period_minutes": 60,
        "method": "Measured hour-ending mean solar irradiance, integrated over Pacific local days. Only fully covered days supply a total. Regional reference; does not measure Brambley's shade or panel output.",
        "variable_reference": "https://hads.ncep.noaa.gov/cgi-bin/hads/interactiveDisplays/displaySHEF.pl?shef_code=RWIRG",
        "interval_reference": "https://fs-prod-nwcg.s3.us-gov-west-1.amazonaws.com/s3fs-public/publication/pms426-3.pdf",
        "minimum_coverage_fraction": 1.0,
    },
}


def number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def timestamp(value: str) -> datetime:
    """IEM exports are explicitly requested in UTC, including naive CSV stamps."""
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def boundaries(day: date) -> tuple[datetime, datetime]:
    return (
        datetime.combine(day, datetime.min.time(), TZ).astimezone(UTC),
        datetime.combine(day + timedelta(days=1), datetime.min.time(), TZ).astimezone(UTC),
    )


def dates(start: date, end: date):
    while start <= end:
        yield start
        start += timedelta(days=1)


def month_ranges(start: date, end: date):
    current = start.replace(day=1)
    while current <= end:
        following = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
        yield current.strftime("%Y-%m"), max(current, start), min(following, end + timedelta(days=1))
        current = following


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def parse_csv(text: str) -> list[dict]:
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    return list(csv.DictReader(io.StringIO("\n".join(lines))))


def parse_hqm(text: str) -> list[tuple[datetime, float]]:
    """Decode precise METAR T groups; IEM's five-minute numeric fields may be M."""
    observations: dict[datetime, tuple[float, int]] = {}
    for row in parse_csv(text):
        if row.get("station") not in ("HQM", "KHQM"):
            continue
        match = TEMPERATURE_T_GROUP.search(row.get("metar", ""))
        if match:
            value = int(match.group(2)) / 10.0 * (-1 if match.group(1) == "1" else 1)
            priority = 2
        else:
            value = number(row.get("tmpc"))
            fahrenheit = number(row.get("tmpf"))
            if value is None and fahrenheit is not None:
                value = (fahrenheit - 32.0) * 5.0 / 9.0
            priority = 1
        if value is None or not -80 <= value <= 60:
            continue
        try:
            stamp = timestamp(row["valid"])
        except (ValueError, KeyError):
            continue
        previous = observations.get(stamp)
        if previous is None or priority > previous[1]:
            observations[stamp] = (value, priority)
    return sorted((stamp, item[0]) for stamp, item in observations.items())


def parse_bkbw1(text: str) -> list[tuple[datetime, float]]:
    observations = {}
    for row in parse_csv(text):
        if row.get("station") != "BKBW1":
            continue
        value = number(row.get("RWIRGZZ"))
        # Rows containing only daily min/max temperatures have no solar interval.
        if value is None or not 0 <= value <= SOLAR_MAX_W_M2:
            continue
        try:
            observations[timestamp(row["utc_valid"])] = value
        except (ValueError, KeyError):
            continue
    return sorted(observations.items())


def coverage(day: date, covered_seconds: float, count: int) -> dict:
    start, end = boundaries(day)
    expected = (end - start).total_seconds()
    return {
        "covered_hours": round(covered_seconds / 3600, 4),
        "expected_hours": expected / 3600,
        "fraction": round(min(covered_seconds / expected, 1), 6),
        "observations": count,
    }


def sample_daily(samples: list[tuple[datetime, float]], day: date) -> dict:
    """Integrate short line segments only; never bridge a long missing period."""
    start, end = boundaries(day)
    values = [value for stamp, value in samples if start <= stamp < end]
    area = covered = 0.0
    for (t0, v0), (t1, v1) in zip(samples, samples[1:]):
        delta = (t1 - t0).total_seconds()
        left, right = max(start, t0), min(end, t1)
        if not 0 < delta <= MAX_SAMPLE_GAP_SECONDS or right <= left:
            continue
        first = v0 + (v1 - v0) * (left - t0).total_seconds() / delta
        last = v0 + (v1 - v0) * (right - t0).total_seconds() / delta
        duration = (right - left).total_seconds()
        area += (first + last) / 2 * duration
        covered += duration
    status = coverage(day, covered, len(values))
    return {
        "avg": area / covered if covered else None,
        "high": max(values) if values else None,
        "low": min(values) if values else None,
        "integral_kwh_m2": area / 3_600_000 if covered else None,
        "coverage": status,
    }


def solar_daily(samples: list[tuple[datetime, float]], day: date) -> dict:
    """RAWS values are means of the preceding hour, including boundary fractions."""
    start, end = boundaries(day)
    cursor = start
    covered = energy = 0.0
    values = []
    for stamp, value in samples:
        left, right = max(start, stamp - timedelta(hours=1)), min(end, stamp)
        # Dedup/trim overlaps so repeated or shifted reports cannot invent energy.
        left = max(left, cursor)
        if right <= left:
            continue
        seconds = (right - left).total_seconds()
        covered += seconds
        energy += value * seconds / 3_600_000
        values.append(value)
        cursor = right
    result_coverage = coverage(day, covered, len(values))
    complete = (end - start).total_seconds() - covered <= 1
    return {
        "kwh_m2": round(energy, 3) if complete else None,
        "partial_kwh_m2": round(energy, 3) if values else None,
        "avg_w_m2": energy * 1000 / result_coverage["expected_hours"] if complete else None,
        "peak_w_m2": max(values) if values else None,
        "complete": complete, "coverage": result_coverage,
        "rejection_reason": None if complete else "incomplete_external_solar_coverage",
    }


DAILY_FIELDS = {
    "avg_c": "temperature_avg_c", "high_c": "temperature_high_c", "low_c": "temperature_low_c",
    "rain_mm": "rain_total_mm", "gust_kn": "peak_gust_kn", "pressure_hpa": "pressure_avg_hpa",
    "humidity_pct": "humidity_avg_pct", "uv_max": "uv_max", "solar_avg_w_m2": "solar_avg_w_m2",
    "solar_max_w_m2": "solar_peak_w_m2", "solar_energy_kwh_m2": "solar_energy_kwh_m2",
    "wind_avg_kn": "wind_avg_kn", "observation_count": "observation_count",
}


def load_onsite(root: Path, start: date, end: date) -> tuple[dict, list, set]:
    records: dict[str, dict] = {}
    for year in range(start.year, end.year + 1):
        for row in read_csv(root / "data/historical/daily" / f"{year}.csv"):
            day = row.get("date", "")
            if start.isoformat() <= day <= end.isoformat():
                records[day] = {"date": day, **{field: number(row.get(field)) for field in DAILY_FIELDS}}
    for ym, _, _ in month_ranges(start, end):
        for row in read_csv(root / "data/daily" / f"{ym}.csv"):
            day = row.get("date_local", "")
            if not start.isoformat() <= day <= end.isoformat():
                continue
            target = records.setdefault(day, {"date": day})
            for field, name in DAILY_FIELDS.items():
                value = number(row.get(name))
                # Match the historical archive's nonblank merge without writing it.
                if value is not None or field not in target:
                    target[field] = value
    samples = {}
    invalid_solar_days = set()
    for ym, _, _ in month_ranges(start - timedelta(days=1), end + timedelta(days=1)):
        for row in read_csv(root / "data/observations" / f"{ym}.csv"):
            try:
                stamp = timestamp(row["timestamp_utc"])
            except (ValueError, KeyError):
                continue
            value = number(row.get("solar_radiation_w_m2"))
            if value is None:
                continue
            if 0 <= value <= SOLAR_MAX_W_M2:
                samples[stamp] = value
            else:
                invalid_solar_days.add(stamp.astimezone(TZ).date().isoformat())
    return records, sorted(samples.items()), invalid_solar_days


def derive(root: Path, start: date, end: date, hqm: list, bkbw1: list) -> dict:
    onsite, onsite_solar, invalid_days = load_onsite(root, start, end)
    daily, sun = [], []
    for day in dates(start, end):
        key = day.isoformat()
        row = {"date": key, **{field: None for field in DAILY_FIELDS}, **onsite.get(key, {})}
        donor = sample_daily(hqm, day)
        temp_sources = {}
        for field, donor_field in (("avg_c", "avg"), ("high_c", "high"), ("low_c", "low")):
            if row[field] is not None:
                temp_sources[field] = "brambley"
            elif donor["coverage"]["fraction"] >= TEMPERATURE_MIN_COVERAGE and donor[donor_field] is not None:
                row[field] = round(donor[donor_field], 2)
                temp_sources[field] = "hqm"
            else:
                temp_sources[field] = None
        # Different stations can have different daily ranges. Do not combine a
        # retained onsite mean/limit with a donor limit that makes the tuple
        # physically inconsistent. Reject only implicated external fields.
        rejected_external = set()
        for lower, upper in (("low_c", "avg_c"), ("avg_c", "high_c"), ("low_c", "high_c")):
            if row[lower] is not None and row[upper] is not None and row[lower] > row[upper]:
                rejected_external.update(field for field in (lower, upper) if temp_sources[field] == "hqm")
        for field in rejected_external:
            row[field] = None
            temp_sources[field] = None
        present_sources = {source for source in temp_sources.values() if source}
        row["temperature_source"] = next(iter(present_sources)) if len(present_sources) == 1 else "mixed" if present_sources else None
        row["temperature_sources"] = temp_sources
        row["temperature_coverage"] = donor["coverage"] if "hqm" in present_sources or rejected_external else None
        row["temperature_rejection_reason"] = (
            "inconsistent_external_temperature" if rejected_external else
            "missing_onsite_temperature" if "hqm" in present_sources else
            "insufficient_external_temperature_coverage" if None in temp_sources.values() else None
        )

        own_solar = sample_daily(onsite_solar, day)
        external_solar = solar_daily(bkbw1, day)
        own_complete = own_solar["coverage"]["fraction"] >= 0.99 and key not in invalid_days
        if own_complete:
            row["solar_source"] = "brambley"
            if row["solar_energy_kwh_m2"] is None:
                row["solar_energy_kwh_m2"] = round(own_solar["integral_kwh_m2"], 3)
            row["solar_coverage"] = own_solar["coverage"]
            row["solar_rejection_reason"] = None
        else:
            reason = ("invalid_onsite_solar_reading" if key in invalid_days else
                      "missing_onsite_solar" if not own_solar["coverage"]["observations"] else
                      "incomplete_onsite_solar_coverage")
            row["solar_source"] = "bkbw1" if external_solar["complete"] else None
            row["solar_rejection_reason"] = reason
            # The original remains unchanged in its canonical file; reject its
            # partial energy and suspect peaks only in this derived product.
            row["solar_energy_kwh_m2"] = external_solar["kwh_m2"]
            row["solar_avg_w_m2"] = round(external_solar["avg_w_m2"], 2) if external_solar["complete"] else None
            row["solar_max_w_m2"] = external_solar["peak_w_m2"] if external_solar["complete"] else None
            row["solar_coverage"] = external_solar["coverage"]
        row["solar_onsite_coverage"] = own_solar["coverage"]
        row["solar_external_rejection_reason"] = external_solar["rejection_reason"] if not own_complete else None
        row["solar_external_partial_kwh_m2"] = external_solar["partial_kwh_m2"] if not external_solar["complete"] else None
        daily.append(row)
        sun.append({
            "date": key, "kwh_m2": row["solar_energy_kwh_m2"],
            "complete": row["solar_source"] is not None,
            "source": row["solar_source"], "coverage": row["solar_coverage"],
            "rejection_reason": row["solar_external_rejection_reason"] if row["solar_source"] is None else None,
            "onsite_rejection_reason": row["solar_rejection_reason"],
        })

    monthly = []
    grouped = defaultdict(list)
    for row in daily:
        grouped[row["date"][:7]].append(row)
    for month, rows in sorted(grouped.items()):
        year, month_number = map(int, month.split("-"))
        expected = calendar.monthrange(year, month_number)[1]
        if len(rows) != expected or any(row["high_c"] is None or row["low_c"] is None for row in rows):
            continue
        high = [row["high_c"] for row in rows]
        low = [row["low_c"] for row in rows]
        external_days = sum("hqm" in row["temperature_sources"].values() for row in rows)
        monthly.append({
            "month": month, "max_c": round(max(high), 2), "avg_high_c": round(sum(high) / expected, 2),
            "min_c": round(min(low), 2), "avg_low_c": round(sum(low) / expected, 2),
            "onsite_days": expected - external_days, "external_days": external_days,
            "missing_days": 0,
            "source_name": "Brambley + Hoquiam Bowerman Airport (HQM)" if external_days else "Brambley station",
        })
    return {
        "schema_version": 1, "start_date": start.isoformat(), "as_of_date": end.isoformat(),
        "generated_at_utc": utc_text(datetime.now(UTC)), "timezone": str(TZ),
        "sources": {key: dict(value) for key, value in SOURCES.items()},
        "daily": daily, "monthly_temperature": monthly, "solar_daily": sun,
    }


def request_csv(source: str, start: date, end_exclusive: date) -> tuple[str, str]:
    start_utc = boundaries(start)[0] - timedelta(hours=1)
    end_utc = boundaries(end_exclusive)[0] + timedelta(hours=1)
    if source == "hqm":
        url = SOURCES[source]["data_url"]
        params = {
            "station": "HQM", "data": ["tmpf", "metar"],
            "year1": start_utc.year, "month1": start_utc.month, "day1": start_utc.day, "hour1": start_utc.hour,
            "year2": end_utc.year, "month2": end_utc.month, "day2": end_utc.day, "hour2": end_utc.hour,
            "tz": "UTC", "format": "onlycomma", "latlon": "no", "elev": "no", "missing": "M",
            "trace": "T", "direct": "no", "report_type": [1, 3, 4],
        }
        required = {"station", "valid", "metar"}
    else:
        url = SOURCES[source]["data_url"]
        params = {
            "network": "WA_DCP", "stations": "BKBW1", "sts": start_utc.strftime("%Y-%m-%dT%H:%MZ"),
            "ets": end_utc.strftime("%Y-%m-%dT%H:%MZ"), "what": "txt", "delim": "comma",
        }
        required = {"station", "utc_valid", "RWIRGZZ"}
    for attempt in range(3):
        try:
            response = requests.get(url, params=params, timeout=(10, 60), headers={"User-Agent": "BrambleyWeatherSupplement/1.0"})
            response.raise_for_status()
            rows = parse_csv(response.text)
            if not rows or not required.issubset(rows[0]):
                raise ValueError(f"{source}: response is not the expected observation CSV")
            parse = parse_hqm if source == "hqm" else parse_bkbw1
            if not parse(response.text):
                raise ValueError(f"{source}: response has no usable observations")
            return response.text, response.url
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("unreachable")


def atomic_text(path: Path, contents: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(contents, encoding="utf-8")
    temp.replace(path)


def cached_source(root: Path, source: str, month: str, start: date, end: date,
                  offline: bool = False, force: bool = False) -> tuple[str, dict]:
    path = root / "data/supplemental/source_data" / source / f"{month}.csv"
    metadata_path = path.with_suffix(".json")
    metadata = json.loads(metadata_path.read_text()) if metadata_path.exists() else {}
    cache_ready = (path.exists() and metadata.get("from_date", "9999") <= start.isoformat()
                   and metadata.get("through_exclusive", "") >= end.isoformat())
    if offline or cache_ready and not force:
        if not path.exists():
            raise RuntimeError(f"No cached {source} observations for {month}")
        return path.read_text(encoding="utf-8"), metadata
    text, url = request_csv(source, start, end)
    metadata = {
        "source": source, "from_date": start.isoformat(), "through_exclusive": end.isoformat(),
        "retrieved_at_utc": utc_text(datetime.now(UTC)), "request_url": url,
    }
    # A failed fetch or invalid CSV never replaces a usable prior cache.
    atomic_text(path, text)
    atomic_text(metadata_path, json.dumps(metadata, indent=2) + "\n")
    return text, metadata


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--through", type=date.fromisoformat, default=datetime.now(TZ).date() - timedelta(days=1))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--offline", action="store_true", help="Rebuild using the saved provider CSVs only")
    parser.add_argument("--force-refetch", action="store_true", help="Refresh completed-month source caches as well")
    args = parser.parse_args()
    if args.start < START_DATE or args.through < args.start or args.through >= datetime.now(TZ).date():
        parser.error("Use completed Pacific local days beginning no earlier than 2026-10-01")
    samples = {"hqm": {}, "bkbw1": {}}
    retrieved = defaultdict(list)
    for source, parse in (("hqm", parse_hqm), ("bkbw1", parse_bkbw1)):
        for month, start, end in month_ranges(args.start, args.through):
            text, metadata = cached_source(args.root, source, month, start, end, args.offline, args.force_refetch)
            parsed = parse(text)
            samples[source].update(parsed)
            retrieved[source].append(metadata)
            print(f"{source}: {month}, {len(parsed)} usable samples")
    payload = derive(args.root, args.start, args.through, sorted(samples["hqm"].items()), sorted(samples["bkbw1"].items()))
    for source, items in retrieved.items():
        payload["sources"][source]["retrieved_at_utc"] = max((item.get("retrieved_at_utc", "") for item in items), default=None)
    payload["units"] = {"temperature": "°C", "solar_irradiance": "W/m²", "solar_energy": "kWh/m²"}
    payload["policy"] = "Original Brambley files are unchanged. Missing temperatures and unusable solar days use the named external station only when coverage permits. Unfilled gaps remain null. Supplemented values do not establish onsite records."
    atomic_text(args.root / "data/supplemental/weather.json", json.dumps(payload, indent=2, allow_nan=False) + "\n")
    temp_count = sum("hqm" in row["temperature_sources"].values() for row in payload["daily"])
    solar_count = sum(row["solar_source"] == "bkbw1" for row in payload["daily"])
    print(f"Supplemented {temp_count} temperature days and {solar_count} solar days; originals unchanged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
