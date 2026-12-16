"""The collector's Vision parsers (backend/collector/vision.py): files with and without a header row, millisecond and
microsecond times, the metrics' text times, funding settlement times rounded to the minute. Run from the repo root:
python3 -m unittest tests/test_collector.py"""
import io
import os
import unittest
import zipfile

os.environ.setdefault("SECRET_KEY", "unit-test-secret")

from engine.collector import vision  # noqa: E402

K_HEAD = "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore\n"
K_ROW_MS = "1796515200000,43061.50,43105.50,42984.90,43082.60,215.655,1796515259999,9281044.0678,9838,94.064,4049320.7902,0\n"
K_ROW_US = "1796515260000000,43082.70,43150.00,43082.70,43127.40,263.686,1796515319999999,11369223.104,10747,156.279,6739050.4336,0\n"


def z(text: str) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as f:
        f.writestr("x.csv", text)
    return b.getvalue()


class Parsers(unittest.TestCase):
    def test_klines_header_ms_and_us(self):
        r = vision.parse("klines", "BTCUSDT", z(K_HEAD + K_ROW_MS + K_ROW_US))
        k, f = r["backtest_1m_klines"], r["klines_1m_flow"]
        self.assertEqual([x["timestamp"] for x in k], ["2026-12-06 00:00:00", "2026-12-06 00:01:00"])
        self.assertEqual((k[0]["open"], k[0]["close"], k[0]["volume"]), (43061.5, 43082.6, 215.655))
        self.assertEqual((f[1]["trades"], f[1]["taker_buy_volume"]), (10747, 156.279))

    def test_klines_without_header(self):
        r = vision.parse("klines", "BTCUSDT", z(K_ROW_MS))
        self.assertEqual(len(r["backtest_1m_klines"]), 1)

    def test_metrics(self):
        text = ("create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
                "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio\n"
                "2026-12-06 00:55:00,BTCUSDT,114850.361,4959557857.83,3.619,2.123,3.045,0.710\n"
                "2026-12-06 01:00:00,BTCUSDT,114860,4960000000,3.6,2.1,3.0,\n")
        m = vision.parse("metrics", "BTCUSDT", z(text))["futures_metrics_5m"]
        self.assertEqual(m[0], {"symbol": "BTCUSDT", "timestamp": "2026-12-06 00:55:00", "oi": 114850.361, "oi_usd": 4959557857.83,
                                "top_account_lsr": 3.619, "top_position_lsr": 2.123, "global_lsr": 3.045, "taker_buy_sell_ratio": 0.71})
        self.assertEqual(m[1]["taker_buy_sell_ratio"], 0.0)   # an empty field: 0 (missing)

    def test_funding_minute(self):
        f = vision.parse("funding", "BTCUSDT", z("calc_time,funding_interval_hours,last_funding_rate\n1793520000003,8,0.0001\n"))
        self.assertEqual(f["funding_rates"][0]["funding_time"], "2026-11-01 08:00:00")

    def test_months(self):
        self.assertEqual(vision._months("2025-11-20", "2026-02-03"), ["2025-11", "2025-12", "2026-01", "2026-02"])


class TradesCsv(unittest.TestCase):
    """aggTrades are streamed into ClickHouse as CSV: the header row (newer files) dropped, the chunks join exactly."""
    HEAD = "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker\n"
    ROWS = "".join(f"{i},0.1{i % 7},{i}.5,{i},{i},1796601600{i:03d},{'true' if i % 2 else 'false'}\n" for i in range(500))

    def _zip(self, text):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("a.csv", text)
        return b.getvalue()

    def test_header_dropped_and_chunks_join(self):
        for text in (self.HEAD + self.ROWS, self.ROWS):
            got = b"".join(vision.csv_chunks(self._zip(text), size=97)).decode()
            self.assertEqual(got, self.ROWS)

    def test_trades_dataset_is_daily(self):
        self.assertEqual(vision.PERIODS["trades"], ("daily",))
        self.assertIn("aggTrades", vision.PATHS["trades"][0])


if __name__ == "__main__":
    unittest.main()


class NonAsciiSymbols(unittest.TestCase):
    """Symbols with Chinese names (Binance lists some, e.g. 我踏马来了USDT): their URLs are percent-encoded, so the
    files download instead of failing on every retry (urllib refuses a non-ASCII URL)."""

    def test_ascii_url(self):
        from engine.live import ascii_url
        u = "https://data.binance.vision/data/futures/um/daily/metrics/我踏马来了USDT/我踏马来了USDT-metrics-2026-05-06.zip"
        e = ascii_url(u)
        self.assertTrue(e.isascii())
        self.assertIn("/metrics/%E6%88%91%E8%B8%8F%E9%A9%AC%E6%9D%A5%E4%BA%86USDT/", e)
        # an ASCII URL and one already encoded stay as they are (no double encoding; the query kept)
        for same in ["https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=1m&limit=1000",
                     "https://s3.example/data.binance.vision?prefix=data%2Fx%2F&marker="]:
            self.assertEqual(ascii_url(same), same)
        self.assertEqual(ascii_url("https://x/klines?symbol=币安人生USDT&limit=1"),
                         "https://x/klines?symbol=%E5%B8%81%E5%AE%89%E4%BA%BA%E7%94%9FUSDT&limit=1")

    def test_vision_download_requests_the_encoded_url(self):
        from unittest import mock
        seen = []

        class R:
            def __init__(self, body): self.body = body
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return self.body

        def fake(req, timeout=0):
            seen.append(req.full_url)
            return R(b"abc" if not req.full_url.endswith(".CHECKSUM") else
                     b"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad  x.zip")

        with mock.patch.object(vision.urllib.request, "urlopen", fake):
            self.assertEqual(vision.download("data/futures/um/daily/metrics/我踏马来了USDT/我踏马来了USDT-metrics-2026-05-06.zip"), b"abc")
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(u.isascii() for u in seen), seen)


class Markets(unittest.TestCase):
    """Phase 4: COIN-M and options next to USDT-M (a symbol's market from its name; their Vision folders)."""

    def test_market_of(self):
        from engine.collector import core
        self.assertEqual([core.market_of(x) for x in ("BTCUSDT", "1000PEPEUSDT", "BTCUSD_PERP", "ETHUSD_251226", "BTCBVOLUSDT")],
                         ["um", "um", "cm", "cm", "options"])

    def test_pairs_per_market(self):
        from engine.collector import core
        s = {**core.DEFAULTS, "datasets": ["klines", "funding", "trades"], "trades_symbols": ["BTCUSDT", "BTCUSD_PERP"],
             "markets": ["um", "cm", "options"]}
        p = core._pairs(s, ["BTCUSDT", "DOGEUSD_PERP", "BTCBVOLUSDT"])
        self.assertIn(("DOGEUSD_PERP", "klines"), p)
        self.assertIn(("BTCBVOLUSDT", "bvol"), p)
        self.assertNotIn(("BTCBVOLUSDT", "klines"), p)                  # the index: its own dataset only
        self.assertIn(("BTCUSD_PERP", "trades"), p)
        p2 = core._pairs({**s, "markets": ["um"]}, ["BTCUSDT"])
        self.assertNotIn(("BTCUSD_PERP", "trades"), p2)                 # COIN-M off: not its trades either

    def test_folders(self):
        seen = []
        orig = vision.listing
        vision.listing = lambda prefix: seen.append(prefix) or []
        try:
            vision.files("klines", "DOGEUSD_PERP", "2026-12-01", "2026-12-03", "cm")
            vision.files("bvol", "BTCBVOLUSDT", "2026-12-01", "2026-12-03", "options")
        finally:
            vision.listing = orig
        self.assertTrue(any(x.startswith("data/futures/cm/monthly/klines/DOGEUSD_PERP/1m/") for x in seen))
        self.assertTrue(any(x.startswith("data/option/daily/BVOLIndex/BTCBVOLUSDT/") for x in seen))

    def test_coinm_open_interest_in_usd(self):
        head = "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio\n"
        row = "2026-12-07 00:00:00,DOGEUSD_PERP,2444449.00000000,498754973.88138423,7.15,2.17,1.22,\n"
        m = vision.parse("metrics", "DOGEUSD_PERP", z(head + row), contract=10.0)["futures_metrics_5m"][0]
        self.assertEqual(m["oi"], 2444449.0)
        self.assertEqual(m["oi_usd"], 24444490.0)     # contracts × 10 USD (the file's value is in DOGE)


class Plugins(unittest.TestCase):
    """Source plugins (phase 5): the vendors' responses parsed into bars, the settings' keys kept encrypted."""

    def test_registry(self):
        from engine.collector import core
        from engine.collector.plugins import PLUGINS
        self.assertEqual(sorted(PLUGINS), ["alpaca", "bybit", "ccxt", "hyperliquid", "okx", "polygon", "yahoo"])
        for pid in PLUGINS:   # each its own database, not a market of the main collector
            self.assertEqual(core._db(pid), core.settings()["database"] + "_" + pid)
            self.assertTrue(core.MARKETS[pid]["plugin"])

    def test_bybit(self):
        from engine.collector.plugins import bybit
        res = {"retCode": 0, "result": {"list": [["1796515260000", "2", "3", "1", "2.5", "10", "25"], ["1796515200000", "1", "2", "0.5", "2", "5", "10"]]}}
        b = bybit.parse_klines(res)
        self.assertEqual([x[0] for x in b], [1796515200, 1796515260])   # ascending
        self.assertEqual(b[1], (1796515260, 2.0, 3.0, 1.0, 2.5, 10.0, 25.0, None))
        with self.assertRaises(bybit.PluginError):
            bybit.parse_klines({"retCode": 10001, "retMsg": "bad symbol"})
        ws = {"topic": "kline.1.BTCUSDT", "data": [
            {"start": 1796515200000, "open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "3", "turnover": "4", "confirm": True},
            {"start": 1796515260000, "open": "1.5", "high": "2", "low": "1", "close": "1.8", "volume": "1", "turnover": "2", "confirm": False}]}
        self.assertEqual([(s, x[0]) for s, x in bybit.parse_ws(ws)], [("BTCUSDT", 1796515200)])   # closed bars only

    def test_okx(self):
        from engine.collector.plugins import okx
        rows = [["1796515260000", "2", "3", "1", "2.5", "1000", "10", "25", "0"], ["1796515200000", "1", "2", "0.5", "2", "500", "5", "10", "1"]]
        b = okx.parse_candles({"code": "0", "data": rows})
        self.assertEqual(b, [(1796515200, 1.0, 2.0, 0.5, 2.0, 5.0, 10.0, None)])   # the coin volume; the open candle dropped
        msg = {"arg": {"channel": "candle1m", "instId": "BTC-USDT-SWAP"}, "data": [rows[1]]}
        self.assertEqual(okx.parse_ws(msg)[0][0], "BTC-USDT-SWAP")
        with self.assertRaises(okx.PluginError):
            okx.parse_candles({"code": "51001", "msg": "Instrument ID does not exist"})

    def test_hyperliquid_alpaca_polygon(self):
        from engine.collector.plugins import hyperliquid, stocks
        b = hyperliquid.parse_candles([{"t": 1796515200000, "T": 1796515259999, "s": "BTC", "i": "1m", "o": "1", "c": "2", "h": "3", "l": "0.5", "v": "7", "n": 12}])
        self.assertEqual(b[0], (1796515200, 1.0, 3.0, 0.5, 2.0, 7.0, None, 12))
        bars, nxt = stocks.parse_alpaca({"bars": {"AAPL": [{"t": "2026-12-04T14:30:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100, "n": 5, "vw": 1.2}]}, "next_page_token": None}, "AAPL")
        self.assertEqual(bars[0][:6], (1796394600, 1.0, 2.0, 0.5, 1.5, 100.0))
        self.assertAlmostEqual(bars[0][6], 120.0)
        p = stocks.parse_polygon({"status": "OK", "results": [{"t": 1796515200000, "o": 1.1, "h": 1.2, "l": 1.0, "c": 1.15, "v": 0, "n": 3}]})
        self.assertEqual(p[0][:6], (1796515200, 1.1, 1.2, 1.0, 1.15, 0.0))
        self.assertEqual([stocks.stored(x) for x in ("C:EURUSD", "X:BTCUSD", "AAPL")], ["EURUSD", "BTCUSD", "AAPL"])
        P = stocks.Polygon()
        P.setup({"symbols": ["C:EURUSD", "X:BTCUSD", "AAPL"], "rate": 5})
        self.assertEqual([P.category(s) for s in ("EURUSD", "BTCUSD", "AAPL")], ["forex", "crypto", "stock"])
        self.assertEqual(P.ticker({"symbols": ["C:EURUSD"]}, "EURUSD"), "C:EURUSD")

    def test_ccxt_symbols(self):
        from engine.collector.plugins import ccxtsrc
        self.assertEqual([ccxtsrc.stored(x) for x in ("BTC/USDT", "ETH/USD:USD", "1000PEPE/USDT:USDT")], ["BTCUSDT", "ETHUSD", "1000PEPEUSDT"])

    def test_settings_keys_encrypted_and_masked(self):
        from engine.collector import core
        s = core._plugin_settings({}, {"polygon": {"enabled": True, "key": "secret-key", "symbols": "c:eurusd aapl", "rate": 0}})
        self.assertNotEqual(s["polygon"]["key"], "secret-key")   # stored encrypted
        self.assertEqual(s["polygon"]["symbols"], ["C:EURUSD", "AAPL"])
        self.assertEqual(s["polygon"]["rate"], 1.0)
        self.assertEqual(core.plugin_cfg({"plugins": s}, "polygon")["key"], "secret-key")
        self.assertEqual(core._masked({"plugins": s})["plugins"]["polygon"]["key"], core.MASK)
        again = core._plugin_settings(s, {"polygon": {"key": core.MASK, "enabled": False}})   # the mask keeps the key
        self.assertEqual(again["polygon"]["key"], s["polygon"]["key"])
        self.assertEqual(core._plugin_settings({}, {"hyperliquid": {"symbols": ["kPEPE", "BTC"]}})["hyperliquid"]["symbols"], ["kPEPE", "BTC"])
        with self.assertRaises(ValueError):
            core._plugin_settings({}, {"ccxt": {"enabled": True}})   # CCXT needs an exchange
        with self.assertRaises(ValueError):
            core._plugin_settings({}, {"alpaca": {"feed": "x"}})


class YahooPlugin(unittest.TestCase):
    """The Yahoo Finance plugin (yfinance): stored symbols, markets, 4h from 1h bars, DataFrames into bars."""

    def test_symbols_and_markets(self):
        from engine.collector.plugins import yahoo
        self.assertEqual([yahoo.stored(x) for x in ("^GSPC", "EURUSD=X", "GC=F", "BTC-USD", "aapl")], ["GSPC", "EURUSD", "GC_F", "BTC_USD", "AAPL"])
        self.assertEqual([yahoo.category_of(x) for x in ("AAPL", "EURUSD=X", "GC=F")], ["stock", "forex", "commodity"])
        self.assertEqual(yahoo.category_of("BTC-USD", "CRYPTOCURRENCY"), "crypto")
        P = yahoo.Yahoo()
        P.setup({"symbols": ["EURUSD=X", "AAPL"]})
        self.assertEqual((P.category("EURUSD"), P.category("AAPL")), ("forex", "stock"))
        self.assertEqual(P.ticker({"symbols": ["EURUSD=X"]}, "EURUSD"), "EURUSD=X")

    def test_4h_from_1h(self):
        from engine.collector.plugins import yahoo
        h = [yahoo.Bar(1796515200 + i * 3600, 10 + i, 12 + i, 9 + i, 11 + i, 1) for i in range(6)]   # 00:00 … 05:00 UTC
        b = yahoo.to_4h(h)
        self.assertEqual([x[0] for x in b], [1796515200, 1796515200 + 14400])
        self.assertEqual(b[0][1:6], (10.0, 15.0, 9.0, 14.0, 4.0))

    def test_frames(self):
        try:
            import pandas as pd
        except ImportError:
            self.skipTest("pandas (in the engine image) is not installed here")
        from engine.collector.plugins import yahoo
        idx = pd.DatetimeIndex(["2026-12-04 09:30", "2026-12-04 09:31"]).tz_localize("America/New_York")
        df = pd.DataFrame({"Open": [1.0, float("nan")], "High": [2.0, 2.0], "Low": [0.5, 0.5], "Close": [1.5, 1.5], "Volume": [10, 0]}, index=idx)
        self.assertEqual(yahoo.frame_bars(df), [(1796394600, 1.0, 2.0, 0.5, 1.5, 10.0, None, None)])   # the NaN row dropped
        self.assertEqual(yahoo.frame_bars(df, daily=True)[0][0], 1796342400)                          # 2026-12-04 00:00 UTC


class TermsKept(unittest.TestCase):
    """The collector's terms: the cloud's last answer is kept, used while the cloud cannot be asked, and removed when
    the cloud says they are not accepted (engine/collector/core.py terms_accepted)."""

    def test_kept_while_the_cloud_is_down(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from engine import cloudrpc, config as cfg
        from engine.collector import core, terms
        old = cfg.ENGINE_DATA_DIR
        with tempfile.TemporaryDirectory() as d:
            cfg.ENGINE_DATA_DIR = Path(d)
            ok = {"version": core.TERMS_VERSION, "at": 1}
            down = mock.Mock(side_effect=cloudrpc.RPCError("cloud not reachable"))
            try:
                with mock.patch.object(cloudrpc, "owners", return_value=["u1"]):
                    with mock.patch.object(terms, "accepted", return_value=ok):
                        self.assertEqual(core.terms_accepted(fresh=True), ok)
                    with mock.patch.object(terms, "accepted", down):
                        self.assertEqual(core.terms_accepted(fresh=True), ok)       # kept
                with mock.patch.object(cloudrpc, "owners", return_value=None):  # a restart while the cloud is down
                    self.assertEqual(core.terms_accepted(fresh=True), ok)
                with mock.patch.object(cloudrpc, "owners", return_value=["u1"]):
                    with mock.patch.object(terms, "accepted", return_value=None):   # the cloud: not accepted
                        self.assertIsNone(core.terms_accepted(fresh=True))
                    with mock.patch.object(terms, "accepted", down):
                        self.assertIsNone(core.terms_accepted(fresh=True))          # removed, not kept
            finally:
                cfg.ENGINE_DATA_DIR = old


class Universe(unittest.TestCase):
    """The USDT-M universe: crypto and TradFi USDT perpetuals, never USDC or quarterly contracts."""

    def setUp(self):
        from engine.collector import core
        from engine import live
        self.core, self.live = core, live
        self.saved = (live.symbols, live._assets, live.tickers)
        assets = {"BTCUSDT": ("BTC", "USDT", "PERPETUAL"), "XAUUSDT": ("XAU", "USDT", "TRADIFI_PERPETUAL"),
                  "TSLAUSDT": ("TSLA", "USDT", "TRADIFI_PERPETUAL"), "BTCUSDC": ("BTC", "USDC", "PERPETUAL"),
                  "BTCUSDT_261225": ("BTC", "USDT", "CURRENT_QUARTER")}
        live.symbols = lambda prov: list(assets)
        live._assets = lambda prov: assets
        live.tickers = lambda prov: {"BTCUSDT": {"qvol": 9}, "XAUUSDT": {"qvol": 5}, "TSLAUSDT": {"qvol": 1}}

    def tearDown(self):
        self.live.symbols, self.live._assets, self.live.tickers = self.saved

    def test_all_includes_tradfi(self):
        s = {**self.core.DEFAULTS, "universe": "all"}
        self.assertEqual(sorted(self.core._um_universe(s)), ["BTCUSDT", "TSLAUSDT", "XAUUSDT"])

    def test_top_ranks_tradfi_by_volume(self):
        s = {**self.core.DEFAULTS, "universe": "top", "top_n": 2}
        self.assertEqual(self.core._um_universe(s), ["BTCUSDT", "XAUUSDT"])


class CollectorSources(unittest.TestCase):
    """The collector's sources are known by the name it registers them with (shown with the collector, not as the
    user's own ClickHouse)."""

    def test_by_name(self):
        from engine import datasources
        from engine.collector import core
        for m in core.MARKETS.values():
            self.assertTrue(datasources.is_collector({"name": m["name"]}), m["name"])
        self.assertFalse(datasources.is_collector({"name": "Binance (ClickHouse)"}))
        self.assertFalse(datasources.is_collector({}))


class BackfillPass(unittest.TestCase):
    """The running pass's progress (the page's bar): files and symbols left, the end estimated from the pace."""

    def setUp(self):
        from engine.collector import core
        self.core = core
        core._st["pass"] = {"files": 100, "files_left": 100, "symbols": 4, "symbols_left": 4,
                            "started": int(__import__("time").time()) - 60, "eta": None}

    def tearDown(self):
        self.core._st["pass"] = None

    def test_progress_and_eta(self):
        from unittest import mock
        self.core._st["pass"]["started"] = 1_000_000
        with mock.patch.object(self.core.time, "time", return_value=1_000_060.0):   # a fixed clock: 60 s in
            for _ in range(4):
                self.core._pass_progress(4)
            self.assertIsNone(self.core._st["pass"]["eta"])          # too few files for an estimate
            self.core._pass_progress(3)
        p = self.core._st["pass"]
        self.assertEqual((p["files_left"], p["symbols_left"]), (95, 3))
        # 5 files in 60 s: 95 more take 1140 s
        self.assertEqual(p["eta"], 1_000_060 + 1140)

    def test_no_pass(self):
        self.core._st["pass"] = None
        self.core._pass_progress(1)   # nothing running: no error
        self.assertIsNone(self.core._st["pass"])

    def test_failed_file_is_listed_again(self):
        from unittest import mock
        core = self.core
        core._planned[("BTCUSDT", "klines")] = "x"
        f = {"key": "data/futures/um/monthly/klines/BTCUSDT/1m/BTCUSDT-1m-2026-01.zip", "etag": "e"}
        with mock.patch.object(core, "_loaded", return_value={}), \
                mock.patch.object(core, "_pairs", return_value=[("BTCUSDT", "klines")]), \
                mock.patch.object(core.vision, "files", return_value=[f]), \
                mock.patch.object(core, "_foreign", return_value=None), \
                mock.patch.object(core, "_mark", return_value="x"), \
                mock.patch.object(core, "_load_file", side_effect=OSError("network is unreachable")), \
                mock.patch.object(core, "_err"):
            core._stop.clear()
            core._backfill({"start": "2026-01-01", "trades_days": 2, "parallel": 1}, ["BTCUSDT"])
        self.assertNotIn(("BTCUSDT", "klines"), core._planned)
        self.assertIsNone(core._st["pass"])


class Planning(unittest.TestCase):
    """Vision's files are listed side by side before a pass, in the pairs' order, with the listing's progress."""

    def test_parallel_in_order(self):
        import time as _t
        from unittest import mock
        from engine.collector import core
        pairs = [(f"S{i}USDT", "klines") for i in range(24)]
        seen = []

        def files(ds, sym, start, today, market):
            seen.append(core._st["listing"]["total"])
            _t.sleep(0.05)
            return [{"key": f"k/{sym}.zip", "etag": "e"}]
        loaded = []
        with mock.patch.object(core, "_loaded", return_value={}), mock.patch.object(core, "_pairs", return_value=pairs), \
                mock.patch.object(core.vision, "files", side_effect=files), mock.patch.object(core, "_foreign", return_value=None), \
                mock.patch.object(core, "_mark", return_value="x"), mock.patch.object(core, "_err"), \
                mock.patch.object(core, "_load_file", side_effect=lambda ds, sym, f: loaded.append(sym)), \
                mock.patch("engine.market.invalidate_symbols"):
            core._stop.clear()
            t0 = _t.time()
            core._backfill({"start": "2026-01-01", "trades_days": 2, "parallel": 1}, [p[0] for p in pairs])
            took = _t.time() - t0
        self.assertEqual(seen, [24] * 24)
        self.assertLess(took, 24 * 0.05 * 0.6)              # side by side, not one by one
        self.assertEqual(loaded, [p[0] for p in pairs])     # loaded in the pairs' order
        self.assertIsNone(core._st["listing"])
        for p in pairs:
            core._planned.pop(p, None)
