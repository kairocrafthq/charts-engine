"""The collector's gap repair (engine/collector/repair.py): holes found, grouped into requests, filled, the minutes the
source does not have recorded; the modes; the plugins' backfill reaching now before their live bars. Run from the
repo root: python3 -m unittest tests/test_repair.py"""
import os
import threading
import unittest
from unittest import mock

os.environ.setdefault("SECRET_KEY", "unit-test-secret")

from engine.collector import core, repair  # noqa: E402

M = 60
T0 = 1796515200   # a whole day, UTC


class Ranges(unittest.TestCase):
    def test_subtract(self):
        self.assertEqual(repair.subtract([(0, 100)], []), [(0, 100)])
        self.assertEqual(repair.subtract([(0, 100)], [(20, 40), (60, 70)]), [(0, 20), (40, 60), (70, 100)])
        self.assertEqual(repair.subtract([(0, 100)], [(-10, 120)]), [])
        self.assertEqual(repair.subtract([(0, 100), (200, 300)], [(50, 250)]), [(0, 50), (250, 300)])

    def test_windows_group_and_split(self):
        span = 10 * M
        # two small holes within one page: one request
        self.assertEqual(repair.windows([(0, 2 * M), (5 * M, 6 * M)], span), [(0, 6 * M, [(0, 2 * M), (5 * M, 6 * M)])])
        # a hole longer than a page: split
        self.assertEqual([w[:2] for w in repair.windows([(0, 25 * M)], span)], [(0, 10 * M), (10 * M, 20 * M), (20 * M, 25 * M)])
        # far apart: one request each
        self.assertEqual(len(repair.windows([(0, M), (100 * M, 101 * M)], span)), 2)

    def test_unfilled(self):
        holes = [(0, 5 * M)]
        self.assertEqual(repair.unfilled(holes, [0, M, 2 * M, 3 * M, 4 * M]), [])
        self.assertEqual(repair.unfilled(holes, []), [(0, 5 * M)])
        self.assertEqual(repair.unfilled(holes, [0, 3 * M]), [(M, 3 * M), (4 * M, 5 * M)])
        self.assertEqual(repair.minutes([(M, 3 * M), (4 * M, 5 * M)]), 3)

    def test_funding_holes(self):
        h8 = 8 * 3600
        t = [T0 + i * h8 for i in range(10)]
        self.assertEqual(repair.funding_holes(t), [])
        missing = t[:4] + t[5:]
        self.assertEqual(repair.funding_holes(missing), [(t[3] + 60, t[5])])
        # a symbol moved from 8 h to 4 h settlements: shorter steps are not holes
        self.assertEqual(repair.funding_holes(t + [t[-1] + i * 4 * 3600 for i in range(1, 4)]), [])


class FakeSource(repair.Source):
    span = 10 * M

    def __init__(self, have):
        super().__init__()
        self.have, self.asked = set(have), []

    def market(self, sym):
        return "um"

    def has_funding(self, sym):
        return False

    def klines(self, sym, a, b):
        self.count()
        self.asked.append((a, b))
        return [t for t in range(a, b, M) if t in self.have]


class Pass(unittest.TestCase):
    def run_pass(self, holes, have, gone=(), **kw):
        noted = []
        with mock.patch.object(repair, "find", return_value=holes), \
                mock.patch.object(repair, "known", return_value=list(gone)), \
                mock.patch.object(repair, "note", side_effect=lambda m, s, d, r: noted.extend(r)), \
                mock.patch.object(core, "_aggregate") as agg, \
                mock.patch.object(repair.time, "time", return_value=T0 + 86400):
            src = FakeSource(have)
            tot = repair.run("test", src, ["BTCUSDT"], full=True, **kw)
        return tot, src, noted, agg

    def test_fills_and_records_what_the_source_does_not_have(self):
        # holes: 3 minutes (the source has 2 of them) and 2 minutes far later (an outage: none)
        holes = [(T0 + 10 * M, T0 + 13 * M), (T0 + 600 * M, T0 + 602 * M)]
        have = [T0 + 10 * M, T0 + 12 * M]
        tot, src, noted, agg = self.run_pass(holes, have)
        self.assertEqual(src.asked, [(T0 + 10 * M, T0 + 13 * M), (T0 + 600 * M, T0 + 602 * M)])
        self.assertEqual(noted, [(T0 + 11 * M, T0 + 12 * M), (T0 + 600 * M, T0 + 602 * M)])
        self.assertEqual(tot, {"holes": 2, "filled": 2, "unfillable": 3})
        agg.assert_called_once()   # only the window that got bars
        st = repair.status()["test"]
        self.assertEqual((st["state"], st["filled"], st["more"]), ("idle", 2, False))

    def test_known_ranges_are_not_asked_again(self):
        holes = [(T0, T0 + 5 * M)]
        tot, src, noted, _ = self.run_pass(holes, [], gone=[(T0, T0 + 5 * M)])
        self.assertEqual((src.asked, noted, tot["holes"]), ([], [], 0))

    def test_the_newest_minutes_are_left_alone(self):
        now = T0 + 86400
        tot, src, _, _ = self.run_pass([(now - 120, now)], [])
        self.assertEqual(src.asked, [])

    def test_requests_capped_per_pass(self):
        holes = [(T0 + i * 100 * M, T0 + i * 100 * M + M) for i in range(5)]
        with mock.patch.object(repair, "MAX_REQUESTS", 3):
            tot, src, _, _ = self.run_pass(holes, [])
        self.assertEqual(len(src.asked), 3)
        self.assertTrue(repair.status()["test"]["more"])
        self.assertTrue(repair.due("test"))   # the next pass goes on at once

    def test_stopped(self):
        ev = threading.Event()
        ev.set()
        tot, src, _, _ = self.run_pass([(T0, T0 + M)], [], stop=ev)
        self.assertEqual(src.asked, [])


class Modes(unittest.TestCase):
    def test_defaults_and_validation(self):
        self.assertEqual(core.DEFAULTS["repair"], "auto")
        self.assertEqual(repair.mode({}, repair.BINANCE), "auto")
        self.assertEqual(repair.mode({"repair": "manual"}, repair.BINANCE), "manual")
        self.assertEqual(repair.mode({"plugins": {"bybit": {}}}, "bybit"), "auto")
        self.assertEqual(repair.mode({"plugins": {"bybit": {"repair": "manual"}}}, "bybit"), "manual")
        out = core._plugin_settings({}, {"bybit": {"repair": "manual"}})
        self.assertEqual(out["bybit"]["repair"], "manual")
        with self.assertRaises(ValueError):
            core._plugin_settings({}, {"bybit": {"repair": "sometimes"}})

    def test_sources_with_sessions_are_not_repaired(self):
        for pid in ("alpaca", "polygon", "yahoo"):
            self.assertFalse(repair.repairable(pid))
            with self.assertRaises(ValueError):
                core._plugin_settings({}, {pid: {"repair": "auto"}})
        for pid in ("bybit", "okx", "hyperliquid", "ccxt", repair.BINANCE):
            self.assertTrue(repair.repairable(pid))


class PluginBackfill(unittest.TestCase):
    """A plugin's live bars start only once its history has reached now: the catch-up goes on from the newest bar,
    so a live bar written earlier would leave the rest of the history a hole."""

    def test_catch_up_reports_whether_it_reached_now(self):
        from engine.collector.plugins import runner, base

        class P(base.Plugin):
            id, page_minutes = "bybit", 10

            def klines(self, cfg, symbol, start, end):
                return [base.Bar(t, 1, 1, 1, 1, 1) for t in range(start, min(end, start + 600), 60)]

        now = T0 + 86400
        with mock.patch.dict(runner.PLUGINS, {"bybit": P()}), mock.patch.object(runner, "_last", return_value=0), \
                mock.patch.object(core, "_insert"), mock.patch.object(core, "_aggregate"), \
                mock.patch.object(runner.time, "time", return_value=now), mock.patch.object(runner, "MAX_PAGES", 5):
            n, done = runner.catch_up("bybit", {"start": "2026-12-06"}, "BTCUSDT", threading.Event())
            self.assertEqual((n, done), (50, False))
        with mock.patch.dict(runner.PLUGINS, {"bybit": P()}), mock.patch.object(runner, "_last", return_value=now - 600), \
                mock.patch.object(core, "_insert"), mock.patch.object(core, "_aggregate"), \
                mock.patch.object(runner.time, "time", return_value=now):
            n, done = runner.catch_up("bybit", {}, "BTCUSDT", threading.Event())
            self.assertTrue(done)


if __name__ == "__main__":
    unittest.main()
