"""engine/events.py: the JSON log line, secrets masked, the kept events within LOG_RETENTION_DAYS."""
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from engine import config, events


class Events(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(config, "ENGINE_DATA_DIR", Path(self.dir.name))
        self.p.start()
        events._mem.clear()
        events._loaded = False

    def tearDown(self):
        self.p.stop()
        self.dir.cleanup()

    def test_json_line_and_kept(self):
        err = io.StringIO()
        with redirect_stderr(err):
            events.log("licence.renewed", "Licence renewed", plan="premium")
        line = json.loads(err.getvalue())
        self.assertEqual((line["svc"], line["event"], line["level"], line["plan"]), ("engine", "licence.renewed", "info", "premium"))
        self.assertEqual(events.recent()[0]["msg"], "Licence renewed")
        self.assertTrue((Path(self.dir.name) / "activity.jsonl").exists())

    def test_not_kept(self):
        with redirect_stderr(io.StringIO()):
            events.log("http", "GET /api/x 200", keep=False)
        self.assertEqual(events.recent(), [])

    def test_secrets_masked(self):
        err = io.StringIO()
        with redirect_stderr(err):
            events.log("x", "Bearer abc.def-123 failed for https://bob:hunter2@ch.example:8443/?password=s3cret and "
                            "eyJhbGciOiJFZERTQSJ9.eyJzdWIiOiJlbmdpbmUifQ.c2lnbmF0dXJl, mail alice@example.com",
                       token="t0ken", api_key="k", nested={"secret": "s", "ok": "fine"})
        out = err.getvalue()
        for leaked in ("abc.def-123", "hunter2", "s3cret", "eyJhbGci", "t0ken", "alice@"):
            self.assertNotIn(leaked, out)
        self.assertIn("a…@example.com", out)
        self.assertIn('"ok":"fine"', out)
        self.assertNotIn("hunter2", json.dumps(events.recent()))

    def test_retention(self):
        path = Path(self.dir.name) / "activity.jsonl"
        old = time.time() - (events.RETENTION_DAYS + 1) * 86400
        path.write_text(json.dumps({"t": old, "level": "info", "event": "old", "msg": "old"}) + "\n"
                        + json.dumps({"t": time.time(), "level": "warn", "event": "new", "msg": "new"}) + "\n")
        self.assertEqual([e["event"] for e in events.recent()], ["new"])   # older ones are not loaded
        self.assertEqual(events.prune(), 1)
        self.assertEqual([json.loads(x)["event"] for x in path.read_text().splitlines()], ["new"])

    def test_level_filter_and_scrub(self):
        with redirect_stderr(io.StringIO()):
            events.log("a", "info one")
            events.log("b", "warn one", level="warn")
            events.log("c", "error one", level="error")
        self.assertEqual([e["event"] for e in events.recent(level="warn")], ["c", "b"])
        self.assertEqual(events.scrub({"password": "x", "has_password": True, "url": "http://u:p@h"}),
                         {"password": "[redacted]", "has_password": True, "url": "http://u:[redacted]@h"})


if __name__ == "__main__":
    unittest.main()
