"""The collector's tables (README.md "Market data"). They are made by
the collector and carry its mark in their comment: it writes only to tables it made (ReplacingMergeTree, so Vision,
REST and the streams never double a row), never to another ingestion's tables of the same name."""
MARK = "kairocraft-collector"

_K = "symbol LowCardinality(String), timestamp DateTime, open Float64, high Float64, low Float64, close Float64, volume Float64"
TABLES = {
    "backtest_1m_klines": f"({_K}) ENGINE = ReplacingMergeTree PARTITION BY toYYYYMM(timestamp) ORDER BY (symbol, timestamp)",
    "backtest_1h_klines": f"({_K}) ENGINE = ReplacingMergeTree PARTITION BY toYear(timestamp) ORDER BY (symbol, timestamp)",
    "backtest_4h_klines": f"({_K}) ENGINE = ReplacingMergeTree PARTITION BY toYear(timestamp) ORDER BY (symbol, timestamp)",
    "backtest_1d_klines": f"({_K}) ENGINE = ReplacingMergeTree ORDER BY (symbol, timestamp)",
    "klines_1m_flow": "(symbol LowCardinality(String), timestamp DateTime, quote_volume Float64, trades UInt32, "
                      "taker_buy_volume Float64, taker_buy_quote_volume Float64) "
                      "ENGINE = ReplacingMergeTree PARTITION BY toYYYYMM(timestamp) ORDER BY (symbol, timestamp)",
    "funding_rates": "(symbol LowCardinality(String), funding_time DateTime, funding_rate Float64, mark_price Float64) "
                     "ENGINE = ReplacingMergeTree ORDER BY (symbol, funding_time)",
    "futures_metrics_5m": "(symbol LowCardinality(String), timestamp DateTime, oi Float64, oi_usd Float64, "
                          "top_account_lsr Float64, top_position_lsr Float64, global_lsr Float64, taker_buy_sell_ratio Float64) "
                          "ENGINE = ReplacingMergeTree PARTITION BY toYYYYMM(timestamp) ORDER BY (symbol, timestamp)",
    # one row per symbol and minute, written once the minute is over (the streams' own aggregation)
    "liquidations_1m": "(symbol LowCardinality(String), timestamp DateTime, long_usd Float64, long_count UInt32, "
                       "short_usd Float64, short_count UInt32) ENGINE = ReplacingMergeTree ORDER BY (symbol, timestamp)",
    # takers' volume per minute and price (aggTrades summed: buyer is taker = buy), for the symbols of the trades
    # list: footprint on history at any timeframe / step; kept `trades_days` (a TTL, set by the collector)
    "footprint_1m": "(symbol LowCardinality(String), timestamp DateTime, price Float64, buy Float64, sell Float64) "
                    "ENGINE = ReplacingMergeTree PARTITION BY toYYYYMMDD(timestamp) ORDER BY (symbol, timestamp, price)",
    # 1-second bars from the same aggTrades (the trades symbols; futures have no 1s klines on Vision), kept as long
    "klines_1s": "(symbol LowCardinality(String), timestamp DateTime, open Float64, high Float64, low Float64, close Float64, "
                 "volume Float64, taker_buy_volume Float64, trades UInt32) "
                 "ENGINE = ReplacingMergeTree PARTITION BY toYYYYMMDD(timestamp) ORDER BY (symbol, timestamp)",
    # order book depth snapshots (Vision bookDepth, every 30 s): cumulative depth / notional within ±0.2 … 5 % of the
    # price, for the trades symbols, kept as long (no live: Vision's next day)
    "book_depth": "(symbol LowCardinality(String), timestamp DateTime, percentage Float64, depth Float64, notional Float64) "
                  "ENGINE = ReplacingMergeTree PARTITION BY toYYYYMMDD(timestamp) ORDER BY (symbol, timestamp, percentage)",
    # the gap repair (repair.py): ranges the source did not have when asked (an outage, minutes without trades), so they
    # are not asked again; dataset klines or funding
    "collector_gaps": "(symbol LowCardinality(String), dataset LowCardinality(String), start_time DateTime, end_time DateTime, "
                      "minutes UInt32, checked_at DateTime) ENGINE = ReplacingMergeTree(checked_at) ORDER BY (symbol, dataset, start_time)",
    # every Vision file loaded (its ETag: a re-published file is loaded again)
    "collector_files": "(path String, etag String, rows UInt64, loaded_at DateTime) "
                       "ENGINE = ReplacingMergeTree(loaded_at) ORDER BY path",
}
# dataset -> the tables it writes
DATASETS = {
    "klines": ["backtest_1m_klines", "backtest_1h_klines", "backtest_4h_klines", "backtest_1d_klines", "klines_1m_flow"],
    "funding": ["funding_rates"],
    "metrics": ["futures_metrics_5m"],
    "liquidations": ["liquidations_1m"],
    "trades": ["footprint_1m", "klines_1s"],
    "book": ["book_depth"],   # the same symbols and days as trades   # only for the symbols of the trades list (large)
    # options market: the BVOL volatility index as 1m bars (OHLC of its per-second values, no volume)
    "bvol": ["backtest_1m_klines", "backtest_1h_klines", "backtest_4h_klines", "backtest_1d_klines"],
}
AGG = {"backtest_1h_klines": 3600, "backtest_4h_klines": 14400, "backtest_1d_klines": 86400}


def q(name: str) -> str:
    return "`" + name.replace("`", "") + "`"


def ensure(client, db: str) -> dict:
    """Creates the database and the missing tables; table -> "" (ours) or the reason it is not ours."""
    client.execute(f"CREATE DATABASE IF NOT EXISTS {q(db)}")
    have = {r["name"]: r for r in client.query(
        "SELECT name, comment FROM system.tables WHERE database = {d:String}", {"d": db})}
    out = {}
    for t, ddl in TABLES.items():
        if t not in have:
            client.execute(f"CREATE TABLE IF NOT EXISTS {q(db)}.{q(t)} {ddl} COMMENT '{MARK}'")
            out[t] = ""
        else:
            out[t] = "" if have[t].get("comment") == MARK else \
                f"{db}.{t} exists and was not made by the collector (another ingestion's table): left alone"
    return out
