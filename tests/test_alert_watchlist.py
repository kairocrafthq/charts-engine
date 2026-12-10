"""Watchlist alerts (backend/alerts.py _run_watchlist_alerts, roadmap 20).
Run from the repo root: python3 -m unittest tests/test_alert_watchlist.py"""
import time
import unittest
from unittest import mock

from engine import alerts

H = 3600
NOW = 1_800_000_000 // H * H


def raw(closes):
    n = len(closes)
    return [[NOW - (n - 1 - i) * H, c, c, c, c, 1] for i, c in enumerate(closes)]


BARS = {"BINANCE:AAAUSDT": raw([1, 2, 3, 4, 5]), "BINANCE:BBBUSDT": raw([5, 4, 3, 2, 1]), "BINANCE:CCCUSDT": raw([1, 1, 1, 1, 9])}


def alert(state=None):
    return {"id": "w", "user_id": "u", "symbol": "BINANCE:*", "tf": "1h", "kind": "watchlist", "cond": "greater",
            "frequency": "once_per_bar", "message": "", "last_bar": NOW - 2 * H, "last_fired": 0,
            "spec": {"watchlist_id": "L", "name": "Majors", "state": state or {},
                     "ind": {"type": "x", "plot": "v", "target": {"type": "value", "value": 3.5}}}}


class WatchlistAlerts(unittest.TestCase):
    def run_pass(self, a):
        alerts._wl_polled.clear()   # each pass as a later one (the per-symbol polling interval has passed)
        calls = []
        wl = [{"id": "L", "name": "Majors", "symbols": list(BARS)}]
        plots = lambda al, rows: {"v": [r[4] for r in rows]}   # the "indicator" is the close
        with mock.patch.object(alerts.store, "list_watchlists", lambda uid: wl), \
                mock.patch.object(alerts.market, "recent_bars", lambda s, tf, n: BARS[s]), \
                mock.patch.object(alerts, "_indicator_plots", plots), \
                mock.patch.object(alerts, "_finish", lambda *x: calls.append(x) or 0), \
                mock.patch("time.time", return_value=NOW + 1800):
            alerts._run_watchlist_alerts([a])
        return calls

    def test_one_fire_per_symbol_that_holds(self):
        calls = self.run_pass(alert())
        self.assertEqual(len(calls), 1)
        a, fired, new_last, deactivate, msg, sym, payload = calls[0]
        got = {f["symbol"]: f["t"] for f in payload["fires"]}
        self.assertEqual(set(got), {"BINANCE:AAAUSDT", "BINANCE:CCCUSDT"})   # BBB falls below 3.5
        self.assertEqual(got["BINANCE:AAAUSDT"], NOW)
        self.assertFalse(deactivate)
        st = a["spec"]["state"]
        self.assertEqual(st["BINANCE:AAAUSDT"], [NOW, NOW])
        self.assertEqual(st["BINANCE:BBBUSDT"][1], -1)
        self.assertIn("AAAUSDT 1h", payload["fires"][0]["msg"])

    def test_same_bar_does_not_fire_again(self):
        first = self.run_pass(alert())[0][0]
        again = self.run_pass(alert(first["spec"]["state"]))
        self.assertEqual(again, [])   # nothing new: no pass recorded

    def test_deleted_watchlist_deactivates(self):
        calls = []
        with mock.patch.object(alerts.store, "list_watchlists", lambda uid: []), \
                mock.patch.object(alerts, "_finish", lambda *x: calls.append(x) or 0):
            alerts._run_watchlist_alerts([alert()])
        self.assertTrue(calls[0][3])


class Throttle(unittest.TestCase):
    def test_symbols_not_polled_again_within_the_interval(self):
        polled = []
        wl = [{"id": "L", "name": "Majors", "symbols": ["BINANCE:A", "BINANCE:B"]}]
        a = {"id": "w1", "user_id": "u", "tf": "1h", "last_bar": 0, "message": "", "symbol": "",
             "spec": {"watchlist_id": "L", "ind": {}, "state": {}}}
        alerts._wl_polled.clear()
        with mock.patch.object(alerts.store, "list_watchlists", lambda uid: wl), \
                mock.patch.object(alerts.market, "recent_bars", lambda s, tf, n: polled.append(s) or []):
            alerts._run_watchlist_alerts([a])
            alerts._run_watchlist_alerts([a])   # 20 s later in real life: within 1h's 2 minutes
        self.assertEqual(polled, ["BINANCE:A", "BINANCE:B"])


if __name__ == "__main__":
    unittest.main()
