"""Order flow and derivatives history from ClickHouse (README.md "Market data").

Tables in the data source's database, used when they exist (default names below, Binance USDT-M futures; an admin
can rename or turn each one off per source in Data Sources: datasources.FLOW_TABLES / Source.flow):
  klines_1m_flow      taker buy volume per 1m bar (volume delta / CVD on history bars: market.bars adds it)
  futures_metrics_5m  open interest and long / short ratios (snapshots at `timestamp`; 0 = missing)
  funding_rates       settled funding rates
  liquidations_1m     liquidated longs / shorts per minute (SummingMergeTree: always sum())

Series are returned in UTC seconds; the browser lines them up with the chart bars (static/js/flow.js).
"""
import threading
import time

from . import ch, datasources, live
from . import events

MAX_ROWS = 60000
# built-in indicators (static/js/indicators.js, `data`) -> the kind they read
DATA_TYPES = {"oi": "metrics", "oichg": "metrics", "lsr": "metrics", "funding": "funding", "liq": "liq", "bookdepth": "depth"}
# the bar fields of each kind, in the order of the point columns after the time (static/js/flow.js FIELDS)
FIELDS = {"metrics": ["oi", "oiUsd", "topAcc", "topPos", "lsr"], "funding": ["funding", "fundingMark"],
          "liq": ["liqLongUsd", "liqLongCount", "liqShortUsd", "liqShortCount"],
          "depth": ["depthBid1", "depthAsk1", "depthBid2", "depthAsk2", "depthBid5", "depthAsk5"]}

_lock = threading.Lock()
_have: dict = {}    # source id -> (time, {kind}, liq coverage (first, last))


def _bucket(tf: str, col: str) -> str:
    """SQL bucket (bar open time) of a time column for an app timeframe."""
    sec = datasources.APP_TFS[tf]
    if tf == "1W":
        return f"toDateTime(toMonday({col}))"
    if tf == "1M":
        return f"toDateTime(toStartOfMonth({col}))"
    if sec == 60:
        return f"toStartOfMinute({col})"
    unit = "MINUTE" if sec < 3600 else "HOUR" if sec < 86400 else "DAY"
    k = sec // {"MINUTE": 60, "HOUR": 3600, "DAY": 86400}[unit]
    return f"toStartOfInterval({col}, INTERVAL {k} {unit})"


def available(src: datasources.Source) -> set:
    """Kinds whose table exists in the source's database (futures sources only), checked every 10 minutes."""
    if src.live == "binance-spot":
        return set()
    with _lock:
        hit = _have.get(src.id)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
    kinds, cover = set(), None
    try:
        names = {r["name"] for r in src.client.query(
            "SELECT name FROM system.tables WHERE database = {d:String} AND name IN {t:Array(String)}",
            {"d": src.db, "t": [t for t in src.flow.values() if t]}, timeout=10)}
        kinds = {k for k, t in src.flow.items() if t and t in names}
        if "liq" in kinds:
            r = src.client.query_compact(f"SELECT toUInt32(min(timestamp)), toUInt32(max(timestamp)) FROM {_t(src, 'liq')}")
            cover = (int(r[0][0]), int(r[0][1])) if r else None
    except ch.CHError as e:
        events.log("flow.error", f"The order flow tables of {src.prefix} could not be read: {e}", level="warn", source=src.prefix)
    with _lock:
        _have[src.id] = (time.time(), kinds, cover)
    return kinds


def _t(src, kind):
    return f"{ch.quote_ident(src.db)}.{ch.quote_ident(src.flow[kind])}"


def taker_buy(src: datasources.Source, sym: str, tf: str, rows: list[list]) -> None:
    """Append the taker buy volume (column 6) to kline rows [t, o, h, l, c, v] in place. A bar gets it only when
    the 1m flow rows cover the bar (no partial sums: the delta would be wrong)."""
    if not rows or tf not in datasources.APP_TFS or "taker" not in available(src):
        return
    sec = datasources.APP_TFS[tf]
    first, last = int(rows[0][0]), int(rows[-1][0])
    b = _bucket(tf, "timestamp")
    try:
        res = src.client.query_compact(
            f"SELECT toUInt32({b}) AS b, sum(taker_buy_volume), count(), toUInt32(max(timestamp)) FROM {_t(src, 'taker')} FINAL "
            f"WHERE symbol = {{s:String}} AND timestamp >= toDateTime({{a:UInt32}}) "
            f"AND timestamp < toDateTime({{z:UInt32}}) GROUP BY b",
            {"s": sym, "a": first, "z": last + (32 * 86400 if tf == "1M" else sec)})
    except ch.CHError as e:
        events.log("flow.error", f"Taker volume of {sym} {tf} failed: {e}", level="warn", keep=False)
        return
    got = {int(r[0]): (float(r[1]), int(r[2]), int(r[3])) for r in res}
    for i, r in enumerate(rows):
        x = got.get(int(r[0]))
        if not x:
            continue
        end = rows[i + 1][0] if i + 1 < len(rows) else int(r[0]) + (
            _month_len(int(r[0])) if tf == "1M" else sec)
        minutes = (end - int(r[0])) / 60
        if i + 1 == len(rows):   # the newest bar may be open: up to its newest minute (the klines end there too)
            minutes = (x[2] - int(r[0])) / 60 + 1
        if x[1] >= minutes * 0.9:   # gaps in a bar exist in the klines too; a missing tail does not
            r.append(x[0])


def _month_len(t: int) -> int:
    import datetime as dt
    d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    nxt = d.replace(year=d.year + (d.month == 12), month=d.month % 12 + 1)
    return int(nxt.timestamp()) - t


def series(key: str, tf: str, kind: str, frm: int, to: int) -> dict:
    """Points of one kind for the bars opening in [frm, to) (UTC):
      metrics  [t, oi, oi_usd, top_account_lsr, top_position_lsr, global_lsr]: per bar the last snapshot up to the
               bar's close (t = its time; below 5m the raw 5m snapshots); 0 = missing
      funding  [t, rate, mark_price]: settlements (and the one before frm)
      liq      [t, long_usd, long_count, short_usd, short_count]: per bar open time
      depth    [t, bid 1 %, ask 1 %, bid 2 %, ask 2 %, bid 5 %, ask 5 %] (notional): per bar the last snapshot up to its close
    plus `cover` [first, last] of the data (liq: times in it without a row had no liquidations)."""
    r = datasources.resolve(key)
    if not r:
        raise ValueError(f"Unknown symbol: {key}")
    src, sym = r
    if tf not in datasources.APP_TFS:
        raise ValueError("Unknown timeframe")
    if kind not in ("metrics", "funding", "liq", "depth"):
        raise ValueError("Unknown kind")
    if kind not in available(src):
        return {"kind": kind, "points": [], "available": False}
    sec = datasources.APP_TFS[tf]
    frm, to = int(frm), int(to)
    if to <= frm:
        return {"kind": kind, "points": [], "available": True}
    # bound the scan: at most MAX_ROWS raw rows
    step = {"metrics": 300, "liq": 60, "funding": 3600, "depth": 30}[kind]
    frm = max(frm, to - MAX_ROWS * max(step, sec))
    p = {"s": sym, "a": frm, "z": to}
    T = _t(src, kind)
    if kind == "metrics":
        cols = ("oi", "oi_usd", "top_account_lsr", "top_position_lsr", "global_lsr")
        if sec < 300:
            sql = (f"SELECT toUInt32(timestamp), {', '.join(cols)} FROM {T} FINAL WHERE symbol = {{s:String}} "
                   f"AND timestamp > toDateTime({{a:UInt32}}) - 300 AND timestamp <= toDateTime({{z:UInt32}}) "
                   f"ORDER BY timestamp")
        else:
            # a snapshot at the bar's close belongs to that bar: bucket of (timestamp - 1 s)
            agg = ", ".join(f"argMaxIf({c}, timestamp, {c} > 0)" for c in cols)
            sql = (f"SELECT toUInt32(max(timestamp)), {agg} FROM {T} FINAL WHERE symbol = {{s:String}} "
                   f"AND timestamp > toDateTime({{a:UInt32}}) AND timestamp <= toDateTime({{z:UInt32}}) "
                   f"GROUP BY {_bucket(tf, 'timestamp - 1')} AS b ORDER BY b")
        cover_sql = f"SELECT toUInt32(min(timestamp)), toUInt32(max(timestamp)) FROM {T} WHERE symbol = {{s:String}}"
    elif kind == "depth":
        # each snapshot's notional within ±1 / 2 / 5 %; per bar the last snapshot up to its close
        piv = ", ".join(f"sumIf(notional, percentage = {p}) AS c{i}" for i, p in enumerate((-1, 1, -2, 2, -5, 5)))
        inner = (f"SELECT timestamp, {piv} FROM {T} FINAL WHERE symbol = {{s:String}} AND timestamp > toDateTime({{a:UInt32}}) - 60 "
                 f"AND timestamp <= toDateTime({{z:UInt32}}) GROUP BY timestamp")
        if sec < 60:
            sql = f"SELECT toUInt32(timestamp), c0, c1, c2, c3, c4, c5 FROM ({inner}) ORDER BY timestamp"
        else:
            agg = ", ".join(f"argMax(c{i}, timestamp)" for i in range(6))
            sql = f"SELECT toUInt32(max(timestamp)), {agg} FROM ({inner}) WHERE timestamp > toDateTime({{a:UInt32}}) GROUP BY {_bucket(tf, 'timestamp - 1')} AS b ORDER BY b"
        cover_sql = f"SELECT toUInt32(min(timestamp)), toUInt32(max(timestamp)) FROM {T} WHERE symbol = {{s:String}}"
    elif kind == "funding":
        sql = (f"SELECT toUInt32(funding_time), funding_rate, mark_price FROM {T} FINAL WHERE symbol = {{s:String}} "
               f"AND funding_time >= (SELECT max(funding_time) FROM {T} WHERE symbol = {{s:String}} "
               f"AND funding_time < toDateTime({{a:UInt32}})) AND funding_time < toDateTime({{z:UInt32}}) "
               f"ORDER BY funding_time")
        cover_sql = f"SELECT toUInt32(min(funding_time)), toUInt32(max(funding_time)) FROM {T} WHERE symbol = {{s:String}}"
    else:
        b = _bucket(tf, "timestamp")
        sql = (f"SELECT toUInt32({b}) AS b, sum(long_usd), sum(long_count), sum(short_usd), sum(short_count) "
               f"FROM {T} WHERE symbol = {{s:String}} AND timestamp >= toDateTime({{a:UInt32}}) "
               f"AND timestamp < toDateTime({{z:UInt32}}) GROUP BY b ORDER BY b")
        cover_sql = None
    rows = src.client.query_compact(sql, p)
    if cover_sql:
        c = src.client.query_compact(cover_sql, {"s": sym})
        cover = [int(c[0][0]), int(c[0][1])] if c and int(c[0][1]) else None
    else:
        cover = list(_have.get(src.id, (0, 0, None))[2] or []) or None
        if cover:   # the rollup is written live: its newest minute, not the cached one
            c = src.client.query_compact(f"SELECT toUInt32(max(timestamp)) FROM {T} "
                                         f"WHERE timestamp > now() - INTERVAL 1 DAY")
            if c and int(c[0][0]):
                cover[1] = int(c[0][0])
    pts = [[int(x[0])] + [float(v) for v in x[1:]] for x in rows]
    return {"kind": kind, "points": pts, "cover": cover, "available": True}


# ---------------------------------------------------------------------------- newest data from Binance REST
# futures_metrics_5m is about a day behind and funding_rates up to an hour: the alert engine fills the time after
# ClickHouse's newest row from Binance's REST API (cached per symbol; the chart does the same in the browser).
_tails: dict = {}   # (kind, symbol) -> (time, after, points)
def seconds(key: str, n: int, to: int | None, limit: int) -> dict:
    """Bars of n seconds (1–59) from the 1-second bars (klines_1s) before `to` (UTC s; none: now), the newest
    `limit` (at most 5000): {bars: [[t, o, h, l, c, v, taker buy volume]], more}."""
    r = datasources.resolve(key)
    if not r:
        raise ValueError(f"Unknown symbol: {key}")
    src, sym = r
    n, limit = int(n), max(1, min(int(limit or 1500), 5000))
    if not 1 <= n <= 59:
        raise ValueError("Seconds: 1 to 59")
    if "seconds" not in available(src):
        return {"bars": [], "more": False, "available": False}
    T = _t(src, "seconds")
    to = int(to) if to else int(time.time()) + n
    rows = src.client.query_compact(
        f"SELECT b, argMin(open, timestamp), max(high), min(low), argMax(close, timestamp), sum(volume), sum(taker_buy_volume) FROM ("
        f"SELECT intDiv(toUInt32(timestamp), {n}) * {n} AS b, timestamp, open, high, low, close, volume, taker_buy_volume FROM {T} FINAL "
        f"WHERE symbol = {{s:String}} AND timestamp < toDateTime({{z:UInt32}}) AND timestamp >= toDateTime({{z:UInt32}}) - {limit * n * 4}) "
        f"GROUP BY b ORDER BY b DESC LIMIT {limit + 1}", {"s": sym, "z": to})
    more = len(rows) > limit
    bars = [[int(x[0])] + [float(v) for v in x[1:]] for x in reversed(rows[:limit])]
    if not more and bars:   # older seconds beyond the scanned window
        c = src.client.query_compact(f"SELECT count() FROM {T} WHERE symbol = {{s:String}} AND timestamp < toDateTime({{z:UInt32}})", {"s": sym, "z": bars[0][0]})
        more = bool(c and int(c[0][0]))
    return {"bars": bars, "more": more, "available": True}


MAX_FP_BARS = 600
MAX_FP_ROWS = 300_000


def footprint(key: str, tf: str, frm: int, to: int, step: float) -> dict:
    """Footprint on history: per bar opening in [frm, to) its price levels at `step` with the takers' volume bought
    and sold, [level, buy, sell] ascending (from the collector's trades dataset, footprint_1m), and `cover`
    [first, last] minute of the table for the symbol (bars outside it have no data, not zero volume)."""
    r = datasources.resolve(key)
    if not r:
        raise ValueError(f"Unknown symbol: {key}")
    src, sym = r
    if tf not in datasources.APP_TFS:
        raise ValueError("Unknown timeframe")
    try:
        step = float(step)
    except (TypeError, ValueError):
        raise ValueError("Invalid step") from None
    if not step > 0:
        raise ValueError("Invalid step")
    if "footprint" not in available(src):
        return {"kind": "footprint", "bars": [], "available": False}
    sec = datasources.APP_TFS[tf]
    frm, to = int(frm), int(to)
    frm = max(frm, to - MAX_FP_BARS * sec)
    T = _t(src, "footprint")
    p = {"s": sym, "a": frm, "z": to, "st": step}
    cov = src.client.query_compact(f"SELECT toUInt32(min(timestamp)), toUInt32(max(timestamp)) FROM {T} WHERE symbol = {{s:String}}", p)
    cover = [int(cov[0][0]), int(cov[0][1])] if cov and cov[0][1] else None
    if to <= frm or not cover:
        return {"kind": "footprint", "step": step, "bars": [], "cover": cover, "available": True}
    rows = src.client.query_compact(
        f"SELECT toUInt32({_bucket(tf, 'timestamp')}) AS b, floor(price / {{st:Float64}} + 1e-9) AS lv, sum(buy), sum(sell) "
        f"FROM {T} FINAL WHERE symbol = {{s:String}} AND timestamp >= toDateTime({{a:UInt32}}) AND timestamp < toDateTime({{z:UInt32}}) "
        f"GROUP BY b, lv ORDER BY b, lv LIMIT {MAX_FP_ROWS}", p)
    dec = max(0, -int(f"{step:e}".split("e")[1])) + 2
    bars: dict = {}
    for b, lv, buy, sell in rows:
        bars.setdefault(int(b), []).append([round(float(lv) * step, dec), float(buy), float(sell)])
    return {"kind": "footprint", "step": step, "bars": [{"time": t, "levels": lv} for t, lv in bars.items()],
            "cover": cover, "available": True, "truncated": len(rows) >= MAX_FP_ROWS}


TAIL_TTL = {"metrics": 300, "funding": 600}


def _tail(kind: str, src, sym: str, after: int) -> list[list]:
    if src.live != "binance-futures" or kind not in TAIL_TTL or time.time() - after < (900 if kind == "metrics" else 3600):
        return []
    key = (kind, sym)
    hit = _tails.get(key)
    if hit and hit[1] == after and time.time() - hit[0] < TAIL_TTL[kind]:
        return hit[2]
    pts = []
    try:
        if kind == "metrics":
            rows: dict = {}

            def row(ts):
                t = int(ts) // 1000
                return rows.setdefault(t, [t, 0.0, 0.0, 0.0, 0.0, 0.0])
            # 500 points of 5 minutes from the start: when the stored data ends further back than that (the
            # collector stopped), the newest 500 (a gap before them), not 500 that end before now
            start = max(after + 1, int(time.time()) - 499 * 300) * 1000
            for r in live.futures_data("openInterestHist", sym, start):
                x = row(r["timestamp"]); x[1] = float(r["sumOpenInterest"]); x[2] = float(r["sumOpenInterestValue"])
            for col, ep in ((3, "topLongShortAccountRatio"), (4, "topLongShortPositionRatio"), (5, "globalLongShortAccountRatio")):
                for r in live.futures_data(ep, sym, start):
                    row(r["timestamp"])[col] = float(r["longShortRatio"])
            pts = sorted((p for p in rows.values() if p[0] > after), key=lambda p: p[0])
        else:
            pts = [[int(r["fundingTime"]) // 1000, float(r["fundingRate"]), float(r.get("markPrice") or 0)]
                   for r in live.funding_history(sym, (after + 1) * 1000) if int(r["fundingTime"]) // 1000 > after]
    except (live.LiveError, KeyError, ValueError) as e:
        events.log("flow.error", f"The latest {kind} of {sym} failed: {e}", level="warn", keep=False)
        return hit[2] if hit else []
    _tails[key] = (time.time(), after, pts)
    if len(_tails) > 2000:
        _tails.clear()
    return pts


def columns(key: str, tf: str, kind: str, rows: list[list]) -> dict:
    """Values per kline row [t, ...] (UTC, ascending) for the bar fields of `kind`; the same rules as lineUp() in
    static/js/flow.js. Raises ValueError when the symbol has no such data."""
    src, sym = datasources.resolve(key) or (None, None)
    if not src or kind not in available(src):
        raise ValueError("No derivatives data for this symbol (Binance USDT-M futures with the ClickHouse order flow tables)")
    sec = datasources.APP_TFS[tf]
    n = len(rows)
    out = {f: [None] * n for f in FIELDS[kind]}
    if not n:
        return out
    times = [int(r[0]) for r in rows]
    res = series(key, tf, kind, times[0], times[-1] + sec)
    pts = res["points"]
    cover = res.get("cover")
    if kind in TAIL_TTL and cover:
        tail = _tail(kind, src, sym, cover[1])
        if tail:
            pts = sorted({p[0]: p for p in pts + tail}.values(), key=lambda p: p[0])
    names = FIELDS[kind]
    if kind == "liq":
        c0, c1 = cover or (float("inf"), float("-inf"))
        j = 0
        for i, t in enumerate(times):
            end = times[i + 1] if i + 1 < n else t + sec
            s = [0.0] * 4
            while j < len(pts) and pts[j][0] < t:
                j += 1
            k = j
            while k < len(pts) and pts[k][0] < end:
                for x in range(4):
                    s[x] += pts[k][x + 1]
                k += 1
            if (t + sec > c0 and t <= c1) or k > j:
                for x, f in enumerate(names):
                    out[f][i] = s[x]
        return out
    stale = 86400 + sec if kind == "funding" else max(2 * sec, 900)
    if kind == "funding":
        out["fundingNew"] = [None] * n   # a settlement falls in this bar (the indicator's "Settlements" columns)
    j = -1
    for i, t in enumerate(times):
        end = t + sec
        if kind == "funding" and j + 1 < len(pts) and pts[j + 1][0] < end:
            out["fundingNew"][i] = pts[j + 1][0] >= t
        while j + 1 < len(pts) and (pts[j + 1][0] < end if kind == "funding" else pts[j + 1][0] <= end):
            j += 1
        if j < 0 or end - pts[j][0] > stale:
            continue
        for x, f in enumerate(names):
            # a field missing from the newest point (the Binance tail's four sources publish a 5-minute point at
            # different moments, so its last row may have the ratios but no open interest yet): that field's last
            # value within the stale window, not nothing
            k = j
            while k >= 0 and end - pts[k][0] <= stale:
                v = pts[k][x + 1]
                if kind not in ("metrics", "depth") or v > 0:
                    out[f][i] = v
                    break
                k -= 1
    return out
