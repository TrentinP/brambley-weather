# Brambley Weather Data Schema

## `current.json`

Latest normalized station observation for the website.

## `observations/YYYY-MM.csv`

Five-minute station observations. Public canonical units are SI except wind, which is intentionally retained in knots.

## `daily/YYYY-MM.csv`

Daily summaries rebuilt automatically from observations.

`solar_energy_kwh_m2` is calculated by trapezoidal integration of measured solar irradiance. Gaps longer than 20 minutes are not bridged, preventing a single stale observation from being treated as continuous sunshine.

## Solar and light

`solar_radiation_w_m2` is retained as measured by the station.

Lux is intentionally not fabricated from W/m². A universal conversion is not physically valid because illuminance depends on the spectral distribution of the light. If the connected Ambient station exposes a genuine lux field, that field can be added after the first API response identifies it.

## `supplemental/weather.json` (schema version 1)

This is a derived historical view beginning October 1, 2026, not a replacement for any
canonical station file. No Brambley coordinates or station-to-property distance is stored.

- `start_date`, `as_of_date`: inclusive range of completed Pacific local dates.
- `generated_at_utc`, `timezone`, `units`: generation time and interpretation of dates/values.
- `sources`: metadata keyed by `brambley`, `hqm`, `bkbw1`, with source ID, label, URL,
  method, kind, and external-source retrieval time. Source metadata describes known
  sampling limits; a source label is not a claim that its data were observed at Brambley.
- `daily`: rows with the existing historical daily field names (`date`, `avg_c`, `high_c`,
  `low_c`, `rain_mm`, `gust_kn`, `pressure_hpa`, `humidity_pct`, `uv_max`, `solar_avg_w_m2`,
  `solar_max_w_m2`, `solar_energy_kwh_m2`, `wind_avg_kn`, `observation_count`) and provenance.
  Only missing temperature fields and invalid/incomplete/missing solar groups can change.
  Rain, wind and other fields keep their original values. `observation_count` remains the
  onsite count; it is never relabeled as a donor count.
- `temperature_sources`: map from each temperature field to its actual source, or null.
  `temperature_source` summarizes the group as one source, `mixed`, or null.
- `temperature_coverage`: external temperature temporal coverage when external fields are
  used. `temperature_rejection_reason` explains why onsite data were supplemented or why
  the donor could not fill a gap. `inconsistent_external_temperature` means that an external
  field would violate low ≤ mean ≤ high when combined with retained onsite fields; only
  the implicated external fields are null, and their source entries are null.
- `solar_source`, `solar_coverage`, `solar_onsite_coverage`: selected solar source and its
  coverage, plus the independently calculated onsite coverage.
- `solar_rejection_reason`: why the onsite day was rejected. `solar_external_rejection_reason`
  explains any remaining donor gap. `solar_external_partial_kwh_m2` is a diagnostic partial
  integral, never a complete-day total. Rejected solar fields remain null if no donor qualifies.
- `monthly_temperature`: complete calendar months with `max_c`, `avg_high_c`, `min_c`,
  `avg_low_c`, `onsite_days`, `external_days`, `missing_days`, and `source_name`. Months with
  any unavailable daily high or low are omitted. External extrema are sampled observations.
- `solar_daily`: one row per requested local date with `date`, `kwh_m2`, `complete`,
  `source`, `coverage`, `rejection_reason`, and `onsite_rejection_reason`. Missing days are
  explicit nulls so charts can show gaps. This `complete` flag validates temporal coverage;
  it is stronger than the legacy solar archive's flag, which merely indicated a past date.

Coverage objects contain `covered_hours`, `expected_hours`, `fraction`, and `observations`.
`expected_hours` is 23, 24, or 25 as appropriate. For BKBW1, observations count contributing
hour-ending intervals, including intervals clipped at a local midnight. External solar
`solar_max_w_m2` is the highest **hourly mean**, not an instantaneous peak.

`supplemental/source_data/{hqm,bkbw1}/YYYY-MM.csv` preserves provider responses. The paired
JSON file states requested local date bounds, retrieval time, and the exact source request
URL. Provider windows are padded for boundary integration; output still uses only the
requested completed days. There are no exact Brambley coordinates in these requests.
