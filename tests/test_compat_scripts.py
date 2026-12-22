"""Scripts in the v5 / v6 format in the engine's alerts: the worker bundle runs them (alerts._indicator_plots →
jsworker), their alert conditions and a strategy's fills are outputs, request.security() of another symbol gets that
symbol's bars. Needs node. Run: python3 -m unittest tests/test_compat_scripts.py"""
import math
import os
import shutil
import unittest
from unittest import mock

os.environ.pop("JSRUN_SOCKET", None)

from engine import alerts, jsrunner, market, store  # noqa: E402

jsrunner.SOCKET = None


def _bars(n=300, k=1.0):
    out = []
    for i in range(n):
        c = (100 + 10 * math.sin(i / 7) + i * 0.05) * k
        out.append([1_700_000_000 + i * 3600, c - 0.3, c + 1, c - 1, c, 1.0])
    return out


CODE = """//@version=5
strategy("Cross", overlay = true)
fast = ta.sma(close, 5)
slow = ta.sma(close, 20)
other = request.security("BINANCE:ETHUSDT", timeframe.period, close)
plot(other, "other")
alertcondition(ta.crossover(fast, slow), "Up", "fast crossed above slow")
if ta.crossover(fast, slow)
    strategy.entry("L", strategy.long)
if ta.crossunder(fast, slow)
    strategy.close("L")
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class CompatScripts(unittest.TestCase):
    def test_alert_outputs_and_other_symbol(self):
        bars, eth = _bars(), _bars(k=0.05)
        syms = [{"symbol": "BINANCE:BTCUSDT", "name": "BTCUSDT", "source": "BINANCE"},
                {"symbol": "BINANCE:ETHUSDT", "name": "ETHUSDT", "source": "BINANCE"}]
        asked = []
        def recent(key, tf, limit):
            asked.append((key, tf))
            return eth
        spec = {"type": "custom", "script_id": "s1", "params": {}, "tz": 0}
        with mock.patch.object(store, "get_script", return_value={"code": CODE}), \
                mock.patch.object(market, "symbols", return_value=syms), \
                mock.patch.object(market, "recent_bars", side_effect=recent):
            plots = alerts._indicator_plots({"user_id": "u", "symbol": "BINANCE:BTCUSDT", "tf": "1h", "spec": spec}, bars)
        self.assertEqual(asked, [("BINANCE:ETHUSDT", "1h")])
        self.assertAlmostEqual(plots["other"][-1], eth[-1][4], places=9)   # the other symbol's close, same bar
        ups = [i for i, v in enumerate(plots["up"]) if v]
        fills = [i for i, v in enumerate(plots["order_fills"]) if v]
        self.assertTrue(ups)
        # each crossover's entry fills on the next bar
        self.assertTrue(all(i + 1 in fills for i in ups if i + 1 < len(bars)))

    def test_symbol_as_written(self):
        syms = [{"symbol": "BINANCE:BTCUSDT", "name": "BTCUSDT", "source": "BINANCE"},
                {"symbol": "BYBIT:BTCUSDT", "name": "BTCUSDT", "source": "BYBIT"}]
        with mock.patch.object(market, "symbols", return_value=syms):
            self.assertEqual(alerts.script_symbol("BTCUSDT", "BYBIT:ETHUSDT"), "BYBIT:BTCUSDT")
            self.assertEqual(alerts.script_symbol("binance:btcusdt", "BYBIT:ETHUSDT"), "BINANCE:BTCUSDT")
            self.assertEqual(alerts.script_symbol("BYBIT:BTCUSDT", "BINANCE:X"), "BYBIT:BTCUSDT")
            self.assertIsNone(alerts.script_symbol("NSE:WIPRO", "BINANCE:X"))
