"""Personal Garmin export. Runtime dependencies: Python standard library only."""

import argparse
from datetime import date, datetime, timedelta, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

BASE = "https://personal.connectapi.garmin.com"
TOKEN = "/personalapitoken-service/personal-api/personal-api-key/token"
SEARCH = "/activitylist-service/activities/search/activities"
LOG = logging.getLogger("garmin_exporter")


class ExportError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward credentials to a redirect destination.


class Client:
    def __init__(self, key):
        self.key = key
        self.token = None
        self.opener = build_opener(NoRedirect())
        self.last_request = 0

    def request(self, path, query=None, auth=False, binary=False):
        if not auth and self.token is None:
            self.authenticate()
        url = BASE + path + ("?" + urlencode(query) if query else "")
        for attempt in range(5):
            LOG.debug("Request %s attempt %d", "token" if auth else "data", attempt + 1)
            time.sleep(max(0, 0.25 - (time.monotonic() - self.last_request)))
            self.last_request = time.monotonic()
            req = Request(url, method="POST" if auth else "GET", headers={
                "Authorization": ("ApiKey " + self.key) if auth else ("Bearer " + self.token),
                "Accept": "application/octet-stream" if binary else "application/json",
            })
            try:
                with self.opener.open(req, timeout=60) as response:
                    return response.read(), response.status
            except HTTPError as exc:
                if exc.code == 401 and not auth and attempt == 0:
                    self.authenticate()
                    continue
                if (exc.code == 429 or 500 <= exc.code < 600) and attempt < 4:
                    LOG.warning("Garmin HTTP %d; retrying request", exc.code)
                    wait = exc.headers.get("Retry-After", "")
                    # Long server delays fail safely so a scheduler can retry later.
                    if wait.isdigit() and int(wait) > 60:
                        raise ExportError("Garmin requested a long retry delay; retry later.") from None
                    time.sleep(int(wait) if wait.isdigit() else 2 ** attempt)
                    continue
                raise ExportError(f"Garmin HTTP {exc.code}; sync state was not advanced.") from None
            except (URLError, TimeoutError, OSError):
                if attempt < 4:
                    LOG.warning("Network request failed; retrying")
                    time.sleep(2 ** attempt)
                    continue
                raise ExportError("Garmin network request failed; retry the sync.") from None
        raise ExportError("Garmin request retries exhausted.")

    def authenticate(self):
        body, _ = self.request(TOKEN, auth=True)
        payload = json.loads(body)
        token = payload.get("access_token") or payload.get("accessToken")
        if not isinstance(token, str) or not token:
            raise ExportError("Token response has no access_token/accessToken.")
        self.token = token


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)


def write_json(path, value):
    atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def resolve_dates(start, end, state, today):
    end = date.fromisoformat(end) if end else today
    if start:
        start = date.fromisoformat(start)
    elif state.get("through"):
        start = date.fromisoformat(state["through"])
    else:
        raise ExportError("First sync requires --from YYYY-MM-DD.")
    if start > end:
        raise ExportError("--from must be on or before --to.")
    if end > today:
        raise ExportError("--to must not be in the future.")
    return start, end


def days(start, end):
    while start <= end:
        yield start.isoformat()
        start += timedelta(days=1)


def fetch(client, root, run, name, path, query, records, binary=False):
    body, status = client.request(path, query, binary=binary)
    LOG.debug("Fetched endpoint %s: HTTP %d, %d bytes", path.split("/")[1], status, len(body))
    relative = Path("raw") / run / (name + (".bin" if binary else ".json"))
    atomic_write(root / relative, body)
    metadata = {"source": str(relative), "endpoint": path, "query": query,
                "status": status, "fetched_at": datetime.now(timezone.utc).isoformat()}
    if binary:
        records.append(metadata)
        return None
    payload = json.loads(body) if body.strip() else None
    items = payload if isinstance(payload, list) else [payload]
    for item in items:
        records.append({**metadata, "data": item})
    return payload


def sync(client, root, start, end, state, endpoints, download=True):
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    manifest = {"from": start.isoformat(), "to": end.isoformat(), "run": run,
                "complete": False, "days": []}
    manifest_path = root / "raw" / run / "manifest.json"
    LOG.info("Starting sync from %s through %s", start, end)
    write_json(manifest_path, manifest)
    # Each day is a bounded, independently readable AI context chunk.
    for day in days(start, end):
        records = []
        offset = 0
        seen = set()
        while True:
            page = fetch(client, root, run, f"{day}/activities-{offset}", SEARCH,
                         {"startDate": day, "endDate": day, "start": offset,
                          "limit": 99, "excludeChildren": "false"}, records)
            if not isinstance(page, list):
                raise ExportError("Unexpected activity search response; expected a list.")
            for activity in page:
                activity_id = str(activity["activityId"])
                if not activity_id.isdigit() or activity_id in seen:
                    raise ExportError("Invalid or repeated activity ID in pagination.")
                seen.add(activity_id)
                fetch(client, root, run, f"{day}/activity-{activity_id}",
                      f"/activity-service/activity/{activity_id}", {}, records)
                fetch(client, root, run, f"{day}/workouts-{activity_id}",
                      f"/activity-service/activity/{activity_id}/workouts", {}, records)
                if download:
                    fetch(client, root, run, f"{day}/file-{activity_id}",
                          f"/download-service/files/activity/{activity_id}", {}, records, binary=True)
            if len(page) < 99:
                break
            offset += len(page)
        for endpoint in endpoints:
            values = {name: day for name in endpoint["dates"]}
            path = endpoint["path"].format(**values)
            query = {name: day for name in endpoint["query"]}
            fetch(client, root, run, f"{day}/{endpoint['name']}", path, query, records)
        atomic_write(root / "ai" / "days" / (day + ".jsonl"),
                     "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode())
        manifest["days"].append(day)
        write_json(manifest_path, manifest)
        LOG.info("Exported %s (%d records)", day, len(records))
    manifest["complete"] = True
    write_json(manifest_path, manifest)
    # Backfills and disjoint future ranges cannot move the automatic cursor.
    if not state or (start.isoformat() <= state["through"] and end.isoformat() >= state["through"]):
        write_json(root / "state.json", {"through": end.isoformat(), "run": run})
    LOG.info("Sync completed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="start", help="inclusive Garmin local date YYYY-MM-DD")
    parser.add_argument("--to", dest="end", help="inclusive date; defaults to today in TZ")
    parser.add_argument("--no-activity-files", action="store_true", help="skip original binary downloads")
    parser.add_argument("-v", "--verbose", action="store_true", help="enable DEBUG logging")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")
    args = parser.parse_args()
    logging.basicConfig(level="DEBUG" if args.verbose else args.log_level,
                        format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    root = Path("/data")
    root.mkdir(parents=True, exist_ok=True)
    try:
        with (root / ".sync.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ExportError("Another sync is running.") from None
            state_path = root / "state.json"
            state = json.loads(state_path.read_text()) if state_path.exists() else {}
            start, end = resolve_dates(args.start, args.end, state, date.today())
            key = os.environ.get("GARMIN_API_KEY", "").strip()
            if not key:
                raise ExportError("Set GARMIN_API_KEY in .env.")
            endpoints = json.loads(Path("endpoints.json").read_text())
            sync(Client(key), root, start, end, state, endpoints, not args.no_activity_files)
    except (ExportError, ValueError, KeyError, OSError):
        # Never print server bodies, tokens, personal payloads, or local file contents.
        exc = sys.exception()
        LOG.error(str(exc) if isinstance(exc, ExportError) else "Invalid input/state or export I/O failure; sync incomplete.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
