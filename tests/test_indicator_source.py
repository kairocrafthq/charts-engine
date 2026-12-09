"""Indicators on indicators (roadmap 30) in the engine's alerts: an alert's indicator that reads another one's plot
(params.source 'ind:<id>:<plot>') gets it computed first, on the same bars (alerts._indicator_plots → jsworker).
Needs node. Run: python3 -m unittest tests/test_indicator_source.py"""
import math
import os
import shutil
import unittest

os.environ.pop("JSRUN_SOCKET", None)

from engine import alerts, jsrunner  # noqa: E402

jsrunner.SOCKET = None


def _bars(n=300):
    out = []
    for i in range(n):
        c = 100 + 10 * math.sin(i / 7) + i * 0.05
        out.append([i * 60, c - 0.3, c + 1, c - 1, c, 1.0])
    return out


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class IndicatorSource(unittest.TestCase):
    def test_sma_of_rsi(self):
        bars = _bars()
        rsi = {"type": "rsi", "params": {"length": 14, "source": "close", "ma": 0}, "plot": "rsi"}
        rsi_vals = alerts._indicator_plots({"user_id": "u", "symbol": "S", "tf": "1m", "spec": rsi}, bars)["rsi"]
        spec = {"type": "sma", "params": {"length": 9, "source": "ind:a:rsi"}, "plot": "ma", "src": rsi}
        ma = alerts._indicator_plots({"user_id": "u", "symbol": "S", "tf": "1m", "spec": spec}, bars)["ma"]
        # the SMA of the RSI, by hand
        for i in (50, 150, len(bars) - 1):
            want = sum(rsi_vals[i - 8:i + 1]) / 9
            self.assertAlmostEqual(ma[i], want, places=9)
        self.assertIsNone(ma[20])                    # the RSI starts at 14, its SMA 8 bars later

    def test_without_src_the_source_is_empty(self):
        """params.source names an indicator but the alert carries none: no values (never the close by mistake)."""
        spec = {"type": "sma", "params": {"length": 9, "source": "ind:a:rsi"}, "plot": "ma"}
        ma = alerts._indicator_plots({"user_id": "u", "symbol": "S", "tf": "1m", "spec": spec}, _bars())["ma"]
        self.assertTrue(all(v is None for v in ma))

    @classmethod
    def tearDownClass(cls):
        jsrunner._kill()


if __name__ == "__main__":
    unittest.main()
