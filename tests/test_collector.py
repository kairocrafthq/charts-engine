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
