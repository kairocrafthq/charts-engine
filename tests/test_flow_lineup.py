"""flow.columns: derivatives values per bar (open interest et al.), with the Binance tail after the stored data.
The tail's four sources publish a 5-minute point at different moments: its newest row may carry the long / short
ratios but no open interest yet. The open interest of the forming bar is then the previous point's, not nothing
(an open interest alert evaluated on that bar did not fire: TC-ALERT-10, 2026-12-11)."""
import time
import unittest
from unittest import mock

from engine import flow


class LineUp(unittest.TestCase):
    def columns(self, pts, tail, times, cover):
        src = mock.Mock(live="binance-futures")
        with mock.patch.object(flow.datasources, "resolve", return_value=(src, "BTCUSDT")), \
             mock.patch.object(flow, "available", return_value={"metrics"}), \
             mock.patch.object(flow, "series", return_value={"points": pts, "cover": cover}), \
             mock.patch.object(flow, "_tail", return_value=tail):
            return flow.columns("BINANCE:BTCUSDT", "1h", "metrics", [[t] for t in times])

    def test_newest_point_without_open_interest(self):
        t0 = 1_797_000_000 // 3600 * 3600
        tail = [[t0 + 300, 100.0, 5e9, 2.5, 1.7, 2.2],
                [t0 + 600, 0.0, 0.0, 2.6, 1.8, 2.3]]   # ratios published, open interest not yet
        out = self.columns([], tail, [t0], [t0 - 86400, t0 - 3600])
        self.assertEqual(out["oiUsd"][0], 5e9)        # the previous point's
        self.assertEqual(out["oi"][0], 100.0)
        self.assertEqual(out["lsr"][0], 2.3)          # the newest point's

    def test_stale_values_stay_empty(self):
        t0 = 1_797_000_000 // 3600 * 3600
        tail = [[t0 - 4 * 3600, 100.0, 5e9, 2.5, 1.7, 2.2],   # older than the stale window (2 bars)
                [t0 + 600, 0.0, 0.0, 2.6, 1.8, 2.3]]
        out = self.columns([], tail, [t0], [t0 - 86400, t0 - 5 * 3600])
        self.assertIsNone(out["oiUsd"][0])
        self.assertEqual(out["lsr"][0], 2.3)


class TailStart(unittest.TestCase):
    def test_newest_500_when_the_stored_data_ends_long_ago(self):
        src = mock.Mock(live="binance-futures")
        calls = []
        now = int(time.time())
        with mock.patch.object(flow.live, "futures_data", side_effect=lambda ep, sym, start: calls.append(start) or []):
            flow._tails.clear()
            flow._tail("metrics", src, "BTCUSDT", now - 3 * 86400)   # stored data ends 3 days ago (> 500 × 5 min)
            self.assertGreaterEqual(calls[0] // 1000, now - 500 * 300)
            calls.clear()
            flow._tails.clear()
            flow._tail("metrics", src, "BTCUSDT", now - 3600)       # an hour ago: from there
            self.assertEqual(calls[0] // 1000, now - 3600 + 1)


if __name__ == "__main__":
    unittest.main()
