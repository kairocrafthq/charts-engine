"""The collector while ClickHouse does not answer: quiet right after a start (an update restarts ClickHouse too), one
readable warning if it lasts, a 'resumed' event when it answers again."""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("ENGINE_DATA_DIR", tempfile.mkdtemp())

from engine import ch, events          # noqa: E402
from engine.collector import core      # noqa: E402


class TestClickHouseDown(unittest.TestCase):
    def setUp(self):
        core._down.update(since=0.0, told=False)
        self.logged = []
        self.p = mock.patch.object(events, "log", lambda ev, msg, **k: self.logged.append((ev, msg, k.get("level", "info"))))
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_quiet_right_after_a_start(self):
        with mock.patch.object(core, "_STARTED", core.time.time()):
            self.assertTrue(core._ch_down(ch.CHError("Connection error: [Errno 111] Connection refused")))
            core._ch_up()
        self.assertEqual(self.logged, [])

    def test_told_once_then_resumed(self):
        with mock.patch.object(core, "_STARTED", core.time.time() - 3600):
            for _ in range(3):
                core._ch_down(ch.CHError("Connection error: [Errno 111] Connection refused"))
            core._ch_up()
        self.assertEqual([e for e, *_ in self.logged], ["collector.error", "collector.resumed"])
        self.assertIn("ClickHouse does not answer", self.logged[0][1])
        self.assertIn("Connection refused", self.logged[0][1])
        self.assertNotIn("Connection error:", self.logged[0][1])

    def test_other_errors_are_not_swallowed(self):
        self.assertFalse(core._ch_down(ch.CHError("Code: 60. Table x does not exist")))
        self.assertFalse(core._ch_down(ValueError("boom")))


if __name__ == "__main__":
    unittest.main()
