import json
from io import BytesIO
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from exporter import BASE, TOKEN, Client, ExportError, SEARCH, fetch, resolve_dates, sync


class FakeClient:
    def __init__(self, fail=False):
        self.fail = fail
        self.offsets = []

    def request(self, path, query, binary=False):
        if self.fail:
            raise ExportError("simulated failure")
        if path == SEARCH:
            offset = query["start"]
            self.offsets.append(offset)
            data = [{"activityId": i} for i in range(99)] if offset == 0 else []
        else:
            data = {"testValue": 42}
        return (b"original-file" if binary else json.dumps(data).encode()), 200


class ExportTests(unittest.TestCase):
    def test_plain_text_token(self):
        client = Client("synthetic-key")
        client.request = MagicMock(return_value=(b"synthetic.header.signature\n", 200))
        client.authenticate()
        self.assertEqual(client.token, "synthetic.header.signature")

    def test_invalid_token_response(self):
        for body in (b"not a token", b"<html>Error</html>", b"[]", b"null"):
            with self.subTest(body=body):
                client = Client("synthetic-key")
                client.request = MagicMock(return_value=(body, 200))
                with self.assertRaises(ExportError):
                    client.authenticate()
                self.assertIsNone(client.token)

    @patch("exporter.time.sleep")
    def test_authentication_response_negotiation(self, sleep):
        client = Client("synthetic-key")
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = [b'{"access_token":"synthetic-token"}', b'[]', b'file']
        response.status = 200

        def open_request(request, timeout):
            if request.full_url == BASE + TOKEN:
                self.assertEqual(request.method, "POST")
                self.assertEqual(request.get_header("Authorization"), "ApiKey synthetic-key")
                if request.get_header("Accept") != "*/*":
                    self.fail("Token request restricts the response media type")
            else:
                self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-token")
            return response

        client.opener = MagicMock()
        client.opener.open.side_effect = open_request
        self.assertEqual(client.request(SEARCH), (b'[]', 200))
        self.assertEqual(client.request("/synthetic-download", binary=True), (b'file', 200))
        requests = [call.args[0] for call in client.opener.open.call_args_list]
        self.assertEqual([request.get_header("Accept") for request in requests],
                         ["*/*", "application/json", "application/x-zip-compressed"])

    @patch("exporter.time.sleep")
    def test_http_error_context_and_redaction(self, sleep):
        client = Client("synthetic-key")
        client.token = "synthetic-token"
        body = json.dumps({"error": "NotAcceptableException",
                           "clientMessage": "Failed for 123456789 synthetic-key synthetic-token person@example.com\nretry",
                           "errorId": "synthetic-reference", "privateData": "never-log-this"}).encode()
        client.opener = MagicMock()
        client.opener.open.side_effect = HTTPError(BASE, 406, "Not Acceptable", {}, BytesIO(body))
        with self.assertLogs("garmin_exporter", level="DEBUG") as logs:
            with self.assertRaises(ExportError) as raised:
                client.request("/download-service/files/activity/123456789", binary=True)
        output = str(raised.exception) + " ".join(logs.output)
        for expected in ("HTTP 406", "/download-service/files/activity/{activityId}",
                         "NotAcceptableException", "synthetic-reference"):
            self.assertIn(expected, output)
        for private in ("123456789", "synthetic-key", "synthetic-token", "person@example.com", "never-log-this"):
            self.assertNotIn(private, output)
        self.assertEqual(client.opener.open.call_count, 1)

    def test_response_summary_excludes_values(self):
        client = MagicMock()
        client.request.return_value = (b'{"heartRate":987654,"displayName":"Synthetic Private Name"}', 200)
        with TemporaryDirectory() as directory:
            with self.assertLogs("garmin_exporter", level="DEBUG") as logs:
                fetch(client, Path(directory), "synthetic", "day/summary", "/usersummary-service/usersummary/daily",
                      {"calendarDate": "2026-01-02"}, [])
        output = " ".join(logs.output)
        self.assertIn("calendarDate=2026-01-02", output)
        self.assertIn("fields=heartRate, displayName", output)
        self.assertNotIn("987654", output)
        self.assertNotIn("Synthetic Private Name", output)

    def test_dates(self):
        today = date(2026, 12, 25)
        with self.assertRaises(ExportError):
            resolve_dates(None, None, {}, today)
        self.assertEqual(resolve_dates(None, None, {"through": "2026-12-24"}, today),
                         (date(2026, 12, 24), today))
        for start, end in [("2026-12-26", None), ("2026-12-25", "2026-12-24")]:
            with self.assertRaises(ExportError):
                resolve_dates(start, end, {}, today)

    def test_pagination_raw_ai_and_state(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            client = FakeClient()
            sync(client, root, date(2026, 1, 1), date(2026, 1, 1), {}, [])
            self.assertEqual(client.offsets, [0, 99])
            self.assertEqual(json.loads((root / "state.json").read_text())["through"], "2026-01-01")
            records = [json.loads(line) for line in (root / "ai/days/2026-01-01.jsonl").read_text().splitlines()]
            for record in records:
                self.assertTrue((root / record["source"]).exists())
            self.assertTrue(any((root / r["source"]).read_bytes() == b"original-file" for r in records))
            self.assertEqual(records[0]["data"], {"activityId": 0})

    def test_failure_does_not_advance(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "state.json").write_text('{"through":"2026-01-01"}')
            with self.assertRaises(ExportError):
                sync(FakeClient(fail=True), root, date(2026, 1, 1), date(2026, 1, 2),
                     {"through": "2026-01-01"}, [])
            self.assertEqual(json.loads((root / "state.json").read_text())["through"], "2026-01-01")
            self.assertFalse(json.loads(next((root / "raw").glob("*/manifest.json")).read_text())["complete"])

    def test_disjoint_range_keeps_cursor(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            original = '{"through":"2026-01-01"}'
            (root / "state.json").write_text(original)
            sync(FakeClient(), root, date(2026, 2, 1), date(2026, 2, 1),
                 json.loads(original), [], download=False)
            self.assertEqual((root / "state.json").read_text(), original)

    def test_endpoint_catalog_matches_official_dates(self):
        endpoints = json.loads(Path("endpoints.json").read_text())
        self.assertEqual(len({e["name"] for e in endpoints}), len(endpoints))
        for endpoint in endpoints:
            self.assertNotIn("{", endpoint["path"].format(**{d: "2026-01-01" for d in endpoint["dates"]}))


if __name__ == "__main__":
    unittest.main()
