# Garmin Personal Data Exporter

Export your activities and health data using the official [Garmin Personal API](https://developer.garmin.com/gc-developer-program/personal/personal-api). Docker with Compose is the only host dependency; the script uses Python's standard library inside the container.

## Setup and usage

Create a Personal API key in Garmin Connect Web as described in Garmin's documentation. Copy the example and edit `.env` locally:

```sh
cp .env.example .env
chmod 600 .env
mkdir -p data
docker compose build
```

Set `GARMIN_API_KEY` and set `TZ` to the timezone used by your Garmin account (an IANA timezone name). Neither the key nor access tokens are written to exported files; tokens stay in memory and renew on an expired-token response.

```sh
# First run: choose how far back to fetch.
docker compose run --rm exporter --from 2026-01-01

# Inclusive date range.
docker compose run --rm exporter --from 2026-01-01 --to 2026-01-31

# Incremental sync, ending today in TZ.
docker compose run --rm exporter

# Verbose/debug logging (equivalent options).
docker compose run --rm exporter --verbose
docker compose run --rm exporter --log-level DEBUG

# Other log levels: INFO (default), WARNING, ERROR.
docker compose run --rm exporter --no-activity-files
```

Garmin's filters use inclusive local calendar dates, not precise timestamps. Omitting `--to` requests today's data available at execution time. The current day remains partial. Omitting `--from` starts at the persisted last successful date, including that day again so updated data replaces the previous AI snapshot. The first run requires `--from`; no arbitrary historical start is assumed. Future end dates are rejected.

The cursor advances only after the entire requested range succeeds. A historical backfill never moves it backwards; a disjoint later range never skips the intervening unsynced days. Failed runs keep raw responses and an incomplete manifest, and can be retried. Earlier days already written to AI files remain usable. A file lock prevents concurrent exporters using the same data directory. No API filter guarantees recovery of late uploads older than the last sync day: periodically backfill older dates if needed.

## Exported data

All output is in the ignored `data/` directory, bind-mounted to `/data`. Compose declares no named or anonymous volumes.

| Location | Contents |
| --- | --- |
| `raw/<run>/YYYY-MM-DD/*.json` | Exact JSON response bodies, without reformatting |
| `raw/<run>/YYYY-MM-DD/file-*.bin` | Original activity downloads, bytes unchanged; Garmin may return FIT or a container such as ZIP |
| `raw/<run>/manifest.json` | Requested range, completed days and success flag |
| `ai/days/YYYY-MM-DD.jsonl` | Current daily snapshot, one JSON object per line, with provenance |
| `state.json` | Last successful sync date and run identifier |

Activity search is paginated, includes child activities, and fetches each activity's details, workouts and original file. `--no-activity-files` skips binary downloads. The health catalog in `endpoints.json` includes daily summaries, sleep, heart rate, SpO2, Body Battery, HRV, steps, stress, hydration, weight and goals, VO2 max, Fitness Age, nutrition, heart-rate zones, menstrual data and wellness activities. Requests use single-day windows, within the documented range limits. Heart-rate zones are current configuration and Fitness Age may represent the latest available value as of the requested day.

An unavailable endpoint or HTTP error fails the run rather than silently presenting missing data as a successful sync. Empty successful responses are retained. Accounts/devices may not provide every metric. Requests are paced and rate limits/transient errors receive bounded retries. A requested retry delay over 60 seconds stops the run for a later retry. The full catalog makes historical exports request-heavy.

## Reading the data with agents

Read this guide, then select only the relevant daily JSONL files. Each line contains `endpoint`, `query`, `fetched_at`, `status`, `source` (relative to `data/`) and `data`. Top-level response arrays become separate lines; nested structures are preserved. Binary-file records contain provenance without `data`. This gives agents small date-addressable contexts and a direct route back to the exact source response.

Field names, units, timestamps and nulls retain Garmin's meanings; there are no guessed conversions or lossy summaries. Consult the [official Swagger field documentation](https://developer.garmin.com/gc-developer-program/personal/swagger-docs/) for units before aggregating. A calendar date is in the account's local timezone; `fetched_at` is UTC. Null/missing values are not zero. Multiple endpoints can describe the same measurements: do not sum overlapping summaries or interpret current configuration as historical measurements. AI snapshots replace prior snapshots for the requested days; raw runs remain historical evidence. The exporter does not send anything to an AI service.

## Privacy and validation

`.env`, data, state and Python caches are ignored. The Docker context allows only source, endpoint definitions and synthetic tests. New output uses restrictive permissions. Logs go to stderr with timestamps. Debug output shows request methods, endpoint paths, date/pagination parameters, the requested response format, HTTP status, and response structure (array counts or object field names). Activity IDs are redacted; successful response bodies, authorization headers, tokens and personal metric values are excluded. HTTP failures include Garmin's diagnostic message/error fields and error reference ID, with credentials, activity IDs, email addresses and numeric values filtered. Invalid JSON errors identify the endpoint; the raw response remains under `data/`. Do not force-add ignored files. Keep any credentials or real personal test data out of source; Git author/committer name and email are the only intended personal metadata in the repository. No commits are made by the setup.

```sh
docker compose run --rm --entrypoint python exporter -m unittest discover -s tests
```

Tests use synthetic data and no Garmin credentials. Live access requires your API key and has not been validated by these tests. The implementation follows Garmin's public Swagger and [authentication FAQ](https://developer.garmin.com/gc-developer-program/personal/personal-faq/).
