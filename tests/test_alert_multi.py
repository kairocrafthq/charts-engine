"""Alerts with extra conditions (backend/alerts.py _evaluate, roadmap 29).
Run from the repo root: python3 -m unittest tests/test_alert_multi.py"""
import unittest
from unittest import mock

from engine import alerts

H = 3600
CLOSES = [100, 101, 103, 106, 104, 99, 95, 97, 102, 108]
BARS = [{"time": i * H, "open": c, "high": c + 0.5, "low": c - 0.5, "close": c, "volume": 1} for i, c in enumerate(CLOSES)]


def alert(**spec):
    base = {"id": "a", "user_id": "u", "symbol": "BINANCE:BTCUSDT", "tf": "1h", "kind": "price", "cond": "greater",
            "spec": {"price": 102}, "frequency": "once_per_bar", "last_bar": 0, "last_fired": -1}
    base["spec"] = {**base["spec"], **spec}
    return base


class MultiCondition(unittest.TestCase):
    def times(self, a, plots=None):
        with mock.patch.object(alerts, "_indicator_plots", lambda al, raw: plots), mock.patch("time.time", return_value=1e12):
            fired, _ = alerts._evaluate(a, BARS, {}, None)
        return [t // H for t, _ in fired], list(a["_why"])

    def test_single_condition_unchanged(self):
        got, _ = self.times(alert())
        self.assertEqual(got, [2, 3, 4, 9])

    def test_all(self):
        # close > 102 and close < 105: bars 2 (103) and 4 (104)
        got, why = self.times(alert(also=[{"kind": "price", "cond": "less", "price": 105}]))
        self.assertEqual(got, [2, 4])
        self.assertIn(" and ", why[0])

    def test_any(self):
        # close > 107 or close < 96: bars 6 (95) and 9 (108)
        a = alert(price=107, also=[{"kind": "price", "cond": "less", "price": 96}], join="any")
        got, why = self.times(a)
        self.assertEqual(got, [6, 9])
        self.assertNotIn(" or ", why[0])   # only the condition that held

    def test_indicator_condition(self):
        # price crossing up 100 and the "rsi" plot above 50 (made up: above 50 from bar 7)
        plots = {"rsi": [None] * 7 + [60, 60, 60]}
        a = alert(price=100, also=[{"kind": "indicator", "cond": "greater", "type": "rsi", "plot": "rsi", "target": {"type": "value", "value": 50}}])
        a["cond"] = "crossing_up"
        got, _ = self.times(a, plots)
        self.assertEqual(got, [8])   # bar 1 crosses 100 too, without the RSI

    def test_deleted_script_deactivates(self):
        a = alert(also=[{"kind": "indicator", "cond": "greater", "type": "custom", "script_id": "x", "plot": "p", "target": {"type": "value", "value": 1}}])
        with mock.patch.object(alerts, "_indicator_plots", lambda al, raw: None):
            fired, _ = alerts._evaluate(a, BARS, {}, None)
        self.assertIsNone(fired)



if __name__ == "__main__":
    unittest.main()
