import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from exporter import ExportError, SEARCH, resolve_dates, sync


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
