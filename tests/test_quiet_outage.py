"""Short outages that loops try again by themselves: the cloud restarting for an update (a 502 for a few seconds) and
the exchange dropping a connection (collector REST: once more after a pause)."""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("ENGINE_DATA_DIR", tempfile.mkdtemp())

from engine import cloudrpc, events, live   # noqa: E402
from engine.collector import core           # noqa: E402


def rpc(transient):
    e = cloudrpc.RPCError("cloud paper.active_papers: 502 Bad Gateway")
    e.transient = transient
    return e


class TestCloudOutage(unittest.TestCase):
    def setUp(self):
        cloudrpc._outage.clear()
        self.logged = []
        self.p = mock.patch.object(events, "log", lambda ev, msg, **k: self.logged.append((ev, k.get("level", "info"))))
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_a_deploy_is_quiet(self):
        self.assertTrue(cloudrpc.quiet_outage("Paper strategies", rpc(True)))
        cloudrpc.outage_over("Paper strategies")
        self.assertEqual(self.logged, [])

    def test_a_long_outage_told_once_then_back(self):
        for _ in range(3):
            cloudrpc.quiet_outage("Alerts", rpc(True))
            cloudrpc._outage["Alerts"]["since"] -= cloudrpc.OUTAGE_GRACE
        cloudrpc.outage_over("Alerts")
        self.assertEqual(self.logged, [("cloud.unreachable", "warn"), ("cloud.back", "info")])

    def test_other_errors_reported(self):
        self.assertFalse(cloudrpc.quiet_outage("Alerts", rpc(False)))
        self.assertFalse(cloudrpc.quiet_outage("Alerts", ValueError("x")))


class TestCollectorRetry(unittest.TestCase):
    def test_reset_tried_once_more(self):
        calls = []

        def get(provider, path, timeout=15):
            calls.append(path)
            if len(calls) == 1:
                raise live.LiveError("/fundingRate: <urlopen error [Errno 104] Connection reset by peer>")
            return [{"ok": 1}]
        with mock.patch.object(live, "_get", get), mock.patch.object(live, "usage", lambda: {}), \
                mock.patch.object(core._stop, "wait", lambda s: False):
            self.assertEqual(core._rest("/fundingRate?symbol=X"), [{"ok": 1}])
        self.assertEqual(len(calls), 2)

    def test_http_errors_not_retried(self):
        calls = []

        def get(provider, path, timeout=15):
            calls.append(path)
            raise live.LiveError("/fundingRate: HTTP 400")
        with mock.patch.object(live, "_get", get), mock.patch.object(live, "usage", lambda: {}):
            with self.assertRaises(live.LiveError):
                core._rest("/fundingRate?symbol=X")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
