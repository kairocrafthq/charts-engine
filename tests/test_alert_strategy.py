"""Strategy alerts (engine/alerts.py _run_strategy_alerts): a failing backtester call is logged and skips that alert
only; it must not raise (an exception there escaped run_once and skipped every other alert of the pass).
Run from the repo root: python3 -m unittest tests/test_alert_strategy.py"""
import unittest
from unittest import mock

from engine import alerts

STRATEGY = {"tf": "1h", "long": {"entry": [], "stop": None, "tp": None}, "short": None}


def alert(i="s1"):
    return {"id": i, "user_id": "u", "symbol": "BINANCE:BTCUSDT", "tf": "1h", "kind": "strategy", "message": "",
            "frequency": "once_per_bar", "last_bar": 0, "last_fired": 0,
            "spec": {"strategy_id": "S", "symbols": ["BINANCE:BTCUSDT"], "events": ["entry", "exit"]}}


class StrategyAlerts(unittest.TestCase):
    def setUp(self):
        alerts._strategy_eval.clear()

    def patched(self, bt):
        logged, finished = [], []
        stg = {"name": "Trend", "spec": {"strategy": STRATEGY, "size": 1000}}
        return logged, finished, [
            mock.patch.object(alerts.screener, "get_strategy", lambda uid, sid: stg),
            mock.patch.object(alerts.screener, "_source", lambda name: {"name": name}),
            mock.patch.object(alerts.screener, "source_cfg", lambda src: src),
            mock.patch.object(alerts.screener, "bt", bt),
            mock.patch.object(alerts.events, "log", lambda *a, **k: logged.append((a, k))),
            mock.patch.object(alerts, "_finish", lambda *a: finished.append(a) or 1)]

    def run_with(self, bt, lst):
        logged, finished, patches = self.patched(bt)
        for p in patches:
            p.start()
        try:
            n = alerts._run_strategy_alerts(lst)
        finally:
            for p in patches:
                p.stop()
        return n, logged, finished

    def test_a_failing_backtester_is_logged_not_raised(self):
        def down(*a, **k):
            raise RuntimeError("backtester not reachable")
        n, logged, finished = self.run_with(down, [alert("s1"), alert("s2")])
        self.assertEqual(n, 0)
        self.assertEqual(finished, [])
        self.assertEqual([a[0] for a, k in logged], ["alerts.error", "alerts.error"])   # both alerts tried, both logged
        self.assertIn("backtester not reachable", logged[0][0][1])
        self.assertEqual(logged[0][1].get("alert"), "s1")

    def test_an_entry_fires(self):
        res = {"symbols": {"BTCUSDT": {"status": "ok", "last_ts": 1000, "resume": 1, "trades": [],
                                       "open": {"side": 1, "entry_ts": 900, "entry_px": 100.0, "stop": 95.0, "tp": 110.0}}}}
        n, logged, finished = self.run_with(lambda *a, **k: res, [alert()])
        self.assertEqual(n, 1)
        self.assertEqual(logged, [])
        fired, msg = finished[0][1], finished[0][4]
        self.assertEqual(fired, [(900, 100.0)])
        self.assertIn("Long entry BTCUSDT at 100", msg)


if __name__ == "__main__":
    unittest.main()
