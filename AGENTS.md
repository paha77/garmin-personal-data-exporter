# Agent instructions

## Scope and Git

- Inspect existing code and configuration before planning changes. Keep changes minimal and scoped; avoid unrelated cleanup.
- Preserve uncommitted user work. Do not commit, push, merge, rebase, or change remotes unless explicitly requested.
- Use SSH Git remotes only.
- Ask before assuming a consequential ambiguous requirement. Execute approved work fully, including relevant checks.

## Architecture and execution

- Docker with Compose is the only required host dependency. Keep the project self-contained.
- Use bind mounts only; do not introduce named or anonymous Docker volumes.
- Keep runtime dependencies in Python's standard library unless a change requires an explicitly justified dependency.
- `exporter.py` implements authentication, requests, export and sync state; `endpoints.json` declares health endpoints. Reuse these conventions.
- Use the official Garmin Personal API and verify endpoint/date parameters against its Swagger documentation. Do not introduce unofficial Garmin Connect login flows.
- Preserve existing configuration layers and environment conventions. Update `.env.example` and `README.md` when configuration or usage changes.

## Garmin response formats and diagnostics

- The Personal API token endpoint can return a plain-text JWT. Use `Accept: */*` and support both plain-text tokens and JSON token wrappers; requiring JSON can cause HTTP 406.
- Original activity downloads use `Accept: application/x-zip-compressed`, as specified in Garmin's Swagger. Requesting `application/octet-stream` can cause HTTP 406 (`NotAcceptableException`). Keep the downloaded bytes unchanged.
- Debug logs should identify the method, redacted endpoint, date/pagination parameters and response structure (array counts or object field names), rather than only service names and byte counts.
- HTTP errors may expose bounded, redacted Garmin diagnostic fields (`error`, `message`, `clientMessage`, `error_description`, `errorId`). Preserve the error reference ID; never dump entire error bodies or arbitrary payload fields.
- A successful day without activities does not validate activity details, workouts or downloads. When live validation is authorized, include a day with an activity and use a separate directory under `data/diagnostics/` so the normal sync cursor is unchanged; retain the single-writer lock.

## Privacy and output

- Never hardcode, print, or track secrets. Credentials belong in ignored `.env`; keep tokens in memory.
- Keep all downloaded data, raw responses, AI exports, manifests, locks, sync state and any saved logs under ignored `data/`.
- Git author/committer name and email are the only intended personal metadata in the repository. Use synthetic test fixtures only.
- Keep `.env`, `data/` and local metadata excluded from the Docker build context. Never force-add ignored personal files.
- Logs must exclude credentials, authorization headers, full response bodies, activity IDs and personal metric values, including at DEBUG level. Only the filtered diagnostic error fields described above may be surfaced.
- Preserve raw response bytes. AI records must retain Garmin field names and values and reference their source; do not guess units or convert missing values to zero.

## Sync correctness

- Dates are inclusive Garmin-local calendar dates. Respect `TZ`; require `--from` on the first run and default `--to` to today.
- Incremental sync re-fetches the persisted last day. Advance state only after the entire range succeeds; do not move it backwards or skip gaps for disjoint exports.
- Preserve activity pagination, bounded retries, request pacing, token renewal, atomic file replacement and the single-writer lock.
- Do not silently skip failed endpoints and mark a partial export successful.

## Validation

- Run the narrowest relevant checks and fix only failures caused by the change.
- After functional changes, build and run the synthetic tests in Docker:

  ```sh
  docker compose build
  docker compose run --rm --entrypoint python exporter -m unittest discover -s tests
  ```

- The tests require the writable data bind mount (`TMPDIR=/data`) because the container filesystem is read-only. `.env` must exist for Compose; never populate it with real credentials for synthetic tests.
- Run `git diff --check` and inspect staged files for secrets/personal data before committing. Never claim live Garmin validation from synthetic tests.
