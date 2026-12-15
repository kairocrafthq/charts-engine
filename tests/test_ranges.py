"""A time range of the collector's tables deleted or filled (engine/collector/ranges.py). ClickHouse and Vision are
stand-ins: the statements sent and the files loaded are checked. Run from charts-engine/:
python3 -m unittest tests/test_ranges.py"""
import time
import unittest
from unittest import mock

from engine.collector import core, ranges


class FakeCH:
    def __init__(self, present=()):
        self.sql = []
        self.present = set(present)   # (symbol, day) every table has

    def query(self, sql, params=None, timeout=None):
        self.sql.append((sql, params))
        if "system.tables" in sql:   # the collector's tables (its mark), and another ingestion's of the same name
            from engine.collector import schema
            return [{"name": n, "comment": schema.MARK} for n in schema.TABLES if n != "klines_1s"] + \
                [{"name": "klines_1s", "comment": ""}]
        if "count()" in sql:
            return [{"n": 7}]
        if "DISTINCT symbol" in sql:
            return [{"symbol": "BTCUSDT"}, {"symbol": "ETHUSDT"}]
        if "GROUP BY symbol, d" in sql:
            return [{"symbol": s, "d": d} for s, d in self.present]
        return []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def insert(self, table, rows):
        self.sql.append((f"INSERT {table}", rows))


def wait(state=("done", "error", "cancelled")):
    for _ in range(200):
        j = ranges.status()
        if j and j["state"] in state:
            return j
        time.sleep(0.02)
    raise AssertionError(ranges.status())


class Base(unittest.TestCase):
    def setUp(self):
        ranges._job["v"] = None
        self.ch = FakeCH()
        # never the exchange from a test: the universe (exchangeInfo) is a stand-in too
        self.p = [mock.patch.object(core, "_client", lambda: self.ch), mock.patch.object(core, "_foreign", return_value=None),
                  mock.patch.object(core, "universe", return_value=["BTCUSDT", "ETHUSDT"]),
                  mock.patch.object(core.live, "symbols", side_effect=AssertionError("no exchange in tests")),
                  mock.patch.object(core, "_err"), mock.patch("engine.market.invalidate_symbols")]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        ranges._job["v"] = None


class Checks(Base):
    def test_refused(self):
        with self.assertRaisesRegex(ValueError, "at least one table"):
            ranges.delete("um", [], [], "2026-01-01", "2026-01-02", False)
        with self.assertRaisesRegex(ValueError, "Not a table"):
            ranges.delete("um", ["collector_files"], [], "2026-01-01", "2026-01-02", False)
        with self.assertRaisesRegex(ValueError, "To is before from"):
            ranges.fill("um", ["funding_rates"], [], "2026-01-05", "2026-01-02")
        with self.assertRaisesRegex(ValueError, "live streams only"):
            ranges.fill("um", ["liquidations_1m"], [], "2026-01-01", "2026-01-02")
        with self.assertRaisesRegex(ValueError, "at most 20"):
            ranges.fill("um", ["footprint_1m"], [], "2026-01-01", "2026-01-02")
        with self.assertRaisesRegex(ValueError, "um market only"):
            ranges.fill("um", ["funding_rates"], ["BTCUSD_PERP"], "2026-01-01", "2026-01-02")

    def test_tables(self):
        names = {t["table"]: t for t in ranges.tables("um")}
        self.assertNotIn("collector_files", names)
        self.assertFalse(names["liquidations_1m"]["fill"])
        self.assertEqual(names["backtest_1h_klines"]["from"], "1m bars")
        self.assertNotIn("klines_1s", names)   # another ingestion's table of that name: never offered
        with self.assertRaisesRegex(ValueError, "Not a table"):
            ranges.delete("um", ["klines_1s"], [], "2026-01-01", "2026-01-02", False)


class Delete(Base):
    def test_left_empty_tells_the_repair(self):
        with mock.patch("engine.collector.repair.note") as note:
            ranges.delete("um", ["backtest_1m_klines", "klines_1m_flow"], [], "2026-01-01", "2026-01-02", False)
            j = wait()
        self.assertEqual(j["state"], "done", j)
        dels = [s for s, _ in self.ch.sql if s.startswith("DELETE FROM")]
        self.assertEqual(len(dels), 2)
        self.assertIn("timestamp >= toDateTime({a:String}) AND timestamp < toDateTime({b:String})", dels[0])
        self.assertNotIn("symbol IN", dels[0])
        params = next(p for s, p in self.ch.sql if s.startswith("DELETE FROM"))
        self.assertEqual((params["a"], params["b"]), ("2026-01-01 00:00:00", "2026-01-03 00:00:00"))   # `to` included
        self.assertEqual(j["rows_deleted"], 14)
        # the 1m bars' symbols: their minutes are gone on purpose (the flow table is not repaired)
        self.assertEqual(sorted(c.args[1] for c in note.call_args_list), ["BTCUSDT", "ETHUSDT"])
        self.assertTrue(all(c.args[2] == "klines" for c in note.call_args_list))

    def test_symbols_and_funding_column(self):
        ranges.delete("um", ["funding_rates"], ["btcusdt"], "2026-01-01", "2026-01-01", False)
        wait()
        d = next((s, p) for s, p in self.ch.sql if s.startswith("DELETE FROM"))
        self.assertIn("funding_time >=", d[0])
        self.assertIn("symbol IN {syms:Array(String)}", d[0])
        self.assertEqual(d[1]["syms"], ["BTCUSDT"])

    def test_refill_fills_again(self):
        with mock.patch.object(ranges, "_fill_job") as fj:
            ranges.delete("um", ["futures_metrics_5m", "liquidations_1m"], [], "2026-01-01", "2026-01-02", True)
            wait()
        fj.assert_called_once()
        self.assertEqual(fj.call_args.args[1], ["futures_metrics_5m"])   # liquidations cannot be filled

    def test_one_at_a_time(self):
        ranges._job["v"] = {"state": "loading"}
        with self.assertRaisesRegex(ValueError, "Another"):
            ranges.fill("um", ["funding_rates"], ["BTCUSDT"], "2026-01-01", "2026-01-02")


class Fill(Base):
    def test_only_the_missing_days_into_the_chosen_tables(self):
        self.ch.present = {("BTCUSDT", "2026-01-01")}
        files = {"BTCUSDT": [{"key": "m/BTCUSDT-metrics-2026-01-01.zip", "etag": "e", "period": "daily", "start": "2026-01-01"},
                             {"key": "m/BTCUSDT-metrics-2026-01-02.zip", "etag": "e", "period": "daily", "start": "2026-01-02"}],
                 "ETHUSDT": [{"key": "m/ETHUSDT-metrics-2026-01-01.zip", "etag": "e", "period": "daily", "start": "2026-01-01"},
                             {"key": "m/ETHUSDT-metrics-2026-01-02.zip", "etag": "e", "period": "daily", "start": "2026-01-02"}]}
        loaded = []
        with mock.patch.object(core.vision, "files", side_effect=lambda ds, sym, a, b, m: files[sym]), \
                mock.patch.object(core, "_load_file", side_effect=lambda ds, sym, f, only=None: loaded.append((sym, f["start"], only))):
            ranges.fill("um", ["futures_metrics_5m"], ["BTCUSDT", "ETHUSDT"], "2026-01-01", "2026-01-02")
            j = wait()
        self.assertEqual(j["state"], "done", j)
        self.assertEqual(sorted(loaded), [("BTCUSDT", "2026-01-02", {"futures_metrics_5m"}),
                                          ("ETHUSDT", "2026-01-01", {"futures_metrics_5m"}),
                                          ("ETHUSDT", "2026-01-02", {"futures_metrics_5m"})])
        self.assertEqual((j["files"], j["files_done"]), (3, 3))

    def test_aggregates_from_the_1m_bars(self):
        with mock.patch.object(core, "_aggregate") as agg, mock.patch.object(core.vision, "files", return_value=[]):
            ranges.fill("um", ["backtest_1h_klines"], [], "2026-01-01", "2026-01-02")
            wait()
        agg.assert_called_once_with(None, "2026-01-01 00:00:00", "2026-01-03 00:00:00", "um", tables={"backtest_1h_klines"})

    def test_filled_minutes_may_be_repaired_again(self):
        with mock.patch.object(core.vision, "files", return_value=[]):
            ranges.fill("um", ["backtest_1m_klines"], [], "2026-01-01", "2026-01-01")
            wait()
        gaps = [s for s, _ in self.ch.sql if "collector_gaps" in s and s.startswith("DELETE")]
        self.assertEqual(len(gaps), 1)


class Pushback(unittest.TestCase):
    def test_halved_then_back(self):
        from engine.collector import vision
        vision._slow.update(level=0, at=0.0)
        self.assertEqual(vision.allowed(8), 8)
        vision._pushed_back()
        vision._pushed_back()
        self.assertEqual(vision.allowed(8), 2)
        vision._slow["at"] -= vision.COOL + 1
        self.assertEqual(vision.allowed(8), 4)
        vision._slow.update(level=0, at=0.0)

    def test_retry_after_429(self):
        import io
        import urllib.error
        from engine.collector import vision
        calls = []

        def op(req, timeout):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "0"}, io.BytesIO())
            return io.BytesIO(b"ok")
        with mock.patch("urllib.request.urlopen", op), mock.patch.object(vision.time, "sleep"):
            self.assertEqual(vision._get("https://x/f"), b"ok")
        self.assertEqual(len(calls), 2)
        vision._slow.update(level=0, at=0.0)
