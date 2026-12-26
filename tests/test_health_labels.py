"""The collector's line on the engine's health page (engine/health.py data()): the licence's offline grace and the
exchange's back-off each say what they are. python3 -m unittest discover tests"""
import time
import unittest
from unittest import mock

from engine import health, live
from engine.collector import core
from engine.collector.plugins import runner


class CollectorHealthLabels(unittest.TestCase):
    def line(self, offline_until=0, backoff=0):
        st = {**core._st, "state": "running", "offline_until": offline_until, "error": "",
              "live": {"connections": 1, "last_message": time.time(), "reconnects": 0, "streams": 900}}
        with mock.patch.dict(core._st, st, clear=True), \
             mock.patch.object(core, "settings", return_value={"enabled": True, "live": True}), \
             mock.patch.object(runner, "status", return_value={}), \
             mock.patch.object(live, "usage", return_value={core.PROVIDER: {"until": backoff}}):
            return next(x for x in health.data() if x["id"] == "binance")

    def test_running(self):
        it = self.line()
        self.assertEqual(it["state"], "ok")
        self.assertNotIn("rate limit", it["text"])

    def test_offline_grace_is_not_called_a_rate_limit(self):
        until = time.time() + 6 * 86400
        it = self.line(offline_until=until)
        self.assertEqual(it["state"], "warn")
        self.assertNotIn("rate limit", it["text"])
        self.assertIn("the cloud is not reachable", it["text"])
        self.assertIn(time.strftime("%Y-%m-%d %H:%M", time.localtime(until)), it["text"])   # with its date
        self.assertIn("Websocket open", it["text"])   # the live collecting still shown

    def test_exchange_backoff(self):
        until = time.time() + 300
        it = self.line(backoff=until)
        self.assertEqual(it["state"], "warn")
        self.assertIn(f"rate limit until {time.strftime('%H:%M', time.localtime(until))}", it["text"])


if __name__ == "__main__":
    unittest.main()
