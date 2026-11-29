# Brambley Weather

Weather-data collector and public archive backend for the Brambley Observatory.

## Public measurement standard

- Temperature: °C
- Rainfall: mm
- Pressure: hPa
- Wind: knots
- Solar irradiance: W/m²
- Solar energy: kWh/m²
- Humidity: %
- UV: UV Index
- Wind direction: degrees and compass point

## How it works

A GitHub Actions workflow runs every five minutes and:

1. Calls the Ambient Weather REST API.
2. Selects the configured weather station.
3. Converts Ambient's imperial fields into the Brambley public units.
4. Writes the latest observation to `data/current.json`.
5. Appends new observations to a monthly CSV file in `data/observations/`.
6. Rebuilds daily summary records in `data/daily/`.
7. Integrates solar irradiance observations to estimate daily solar energy in kWh/m².

The collector deliberately preserves only normalized public fields in the repository. Ambient API credentials remain in GitHub Actions secrets.

## Required GitHub secrets

Create these repository secrets:

- `AMBIENT_API_KEY`
- `AMBIENT_APPLICATION_KEY`

Optional:

- `AMBIENT_DEVICE_MAC`

If `AMBIENT_DEVICE_MAC` is omitted and the Ambient account contains exactly one station, the collector uses that station automatically. If multiple stations are present, set the MAC-address secret to select Brambley explicitly.

## Manual testing

The workflow can also be run manually from the Actions tab.

## Historical data

The normalized historical Brambley archive created from the legacy spreadsheet can later be imported with `scripts/import_historical.py`.

## Solar-data caveat

The station's solar sensor provides useful site-specific observational data, but this project does not represent it as a calibrated utility-grade pyranometer or a formal photovoltaic site assessment.

## Temporary supplement for failing sensors

`scripts/supplement_weather.py` builds a **separate, source-labeled supplement** beginning
October 1, 2026. It never edits Brambley's current feed, canonical observations, daily
summaries, historical monthly CSVs, or original solar archive. Those files remain the
record of what the Brambley instruments reported. The website can use
`data/supplemental/weather.json` for completed-day historical displays while keeping
onsite records and climatology separate.

The measured external sources are:

| Variable | Source | Method |
| --- | --- | --- |
| Missing daily temperatures | [Hoquiam Bowerman Airport, HQM](https://mesonet.agron.iastate.edu/sites/site.php?station=HQM&network=WA_ASOS), NOAA ASOS observations archived by Iowa Environmental Mesonet | Five-minute, routine and special METAR reports; precise signed temperature from the METAR T group when present, otherwise the numeric temperature field. Daily highs/lows are **sampled extrema**, not instrument daily extremes. Daily mean is time weighted. |
| Missing or unusable daily solar energy | [Black Knob RAWS, BKBW1](https://mesonet.agron.iastate.edu/sites/site.php?station=BKBW1&network=WA_DCP), NOAA HADS observations archived by Iowa Environmental Mesonet | Measured `RWIRGZZ` irradiance, a mean over the preceding 60 minutes, integrated into daily kWh/m². This is a regional reference, not sunlight measured at Brambley. |

Public source attribution does not include Brambley coordinates, station-to-property
distances, bearings, or maps. No site-specific calibration or bias adjustment is applied.
Solar values from another station cannot account for Brambley's trees, local shading,
roof orientation, or photovoltaic losses.

### Coverage and selection rules

- Preserve every existing finite onsite temperature value. Fill only missing temperature
  fields, recording the source of each field. An external temperature day needs at least
  95% temporal coverage; no interpolation crosses a gap longer than 20 minutes.
  If mixing stations would violate low ≤ mean ≤ high, reject the implicated external
  fields and retain the onsite values. A remaining gap is safer than an inconsistent tuple.
- Preserve usable onsite solar daily totals. For this supplemental view, a valid onsite
  day needs at least 99% temporal coverage from the five-minute records and no irradiance
  outside the broad screening range 0–1600 W/m². These are conservative integrity checks,
  not a guarantee of sensor calibration. A suspicious complete-looking sensor stream
  still needs human review.
- External solar totals require full local-day interval coverage. Missing hours are not
  converted to zero, interpolated, or scaled to a 24-hour total. Partial sums are retained
  only as diagnostics and are not charted as full days. Real measured zero remains valid.
- Interpret RAWS irradiance as **hour-ending means**. Each value contributes mean W/m²
  multiplied by the portion of its preceding hour inside the local day. The request pads
  both boundaries; the calculation handles midnight crossings and 23/25-hour DST days.
- Source days use `America/Los_Angeles`. A donor solar maximum is the **highest hourly mean**,
  not an instantaneous peak. The daily solar mean uses the actual local-day duration.
- Publish derived monthly temperature points only after all calendar days have usable
  highs and lows. Each point states how many days used onsite and external data. A mixed
  month does not establish a Brambley onsite record.
- Work only through yesterday. Current condition cards and intraday station charts keep
  their original onsite feed.

The NOAA [METAR guide](https://www.weather.gov/lot/weather_observations_faq),
[HADS variable description](https://hads.ncep.noaa.gov/cgi-bin/hads/interactiveDisplays/displaySHEF.pl?shef_code=RWIRG),
and [NWCG RAWS standard, PMS 426-3](https://fs-prod-nwcg.s3.us-gov-west-1.amazonaws.com/s3fs-public/publication/pms426-3.pdf)
document the source encodings and solar averaging period. Download endpoints are recorded
in each cache metadata file for reproducibility.

### Running and updating

```sh
python -m unittest discover -s tests -v
python scripts/supplement_weather.py
# Reproduce from the saved provider observations without a network request:
python scripts/supplement_weather.py --offline --through 2026-11-28
# Refresh previously completed months if the provider has corrected its archive:
python scripts/supplement_weather.py --force-refetch
```

Provider CSVs and retrieval metadata are saved below `data/supplemental/source_data/`.
Completed-month downloads are cached; the active month is refreshed when the requested
end date advances. There are bounded timeouts and three attempts. A failed request or
invalid response leaves existing cache bytes and the last published supplement intact.
The displayed `as_of_date` and source retrieval timestamps identify the last successful
update; absence of a new successful update must not imply current data.

The separate **Supplement missing weather records** workflow runs once daily at 19:43 UTC
or on manual dispatch. It shares the weather collector's concurrency group and commits
only supplemental files. It does not contact these external providers on every five-minute
collection cycle and needs no API keys.
