"""Derivatives values for the engine's oi / oichg / lsr / funding / liq indicators (screens, backtests, paper trading),
from the data source's order flow tables (README.md "Market data"), with the chart's rules (static/js/flow.js):

  metrics  futures_metrics_5m: per bar the last snapshot up to its close, not older than 2 bars / 15 min; 0 = missing
  funding  funding_rates: the last settlement before the bar's close, not older than a day + a bar
  liq      liquidations_1m: the bar's sums; 0 inside the table's coverage, NaN outside

Screens read every symbol at once (one query per timeframe and kind, cached for a minute or a few); a backtest window
reads its symbol. futures_metrics_5m is about a day behind: for a strategy on one symbol (the chart's strategy, a
backtest or paper run of one symbol) on a live Binance futures source, the 5m history after ClickHouse's newest
snapshot comes from Binance REST (one call per endpoint, every 5 minutes at most). Screens and runs of several
symbols read ClickHouse only (per symbol REST would exceed the shared rate limit): open interest and the ratios have
no value on today's bars there.
"""
import threading
import time

import numpy as np

from . import live

# default names; a source's own (Source.flow, from the app's Data Sources settings) are used
TABLES = {'metrics': 'futures_metrics_5m', 'funding': 'funding_rates', 'liq': 'liquidations_1m', 'taker': 'klines_1m_flow'}
FIELDS = {'metrics': ('oi', 'oiUsd', 'topAcc', 'topPos', 'lsr'), 'funding': ('funding', 'fundingMark'),
          'liq': ('liqLongUsd', 'liqLongCount', 'liqShortUsd', 'liqShortCount'), 'taker': ('takerBuy',)}
TTL = {'metrics': 300, 'funding': 600, 'liq': 60, 'taker': 60}
TAKER_DAYS = 30            # taker buy volume (1m rows) of a screen: the last 30 days at most
SCREEN_BARS = 300          # bars of derivatives history a screen reads per symbol (older values are NaN)
TAIL_SYMBOLS = 1          # REST tail only for runs of one symbol
TAIL_TTL = 300
TF_SEC = {'1m': 60, '3m': 180, '5m': 300, '15m': 900, '30m': 1800, '1h': 3600, '2h': 7200, '4h': 14400,
          '12h': 43200, '1d': 86400, '1w': 604800}

_lock = threading.Lock()
_have = {}      # source key -> (time, {kind}, liq coverage)
_all = {}       # (source key, tf, kind) -> {'at', 'frm', 'data': {symbol: ndarray}, 'last': {symbol: t}}
_tails = {}     # (source key, symbol) -> (time, after, ndarray)


def _bucket(tf, col):
    if tf == '1d':
        return f'toStartOfDay({col})'
    if tf == '1w':
        return f'toDateTime(toMonday({col}))'
    return f'toStartOfInterval({col}, INTERVAL {TF_SEC[tf]} SECOND)'


def available(src):
    if src.live == 'binance-spot':
        return set(), None
    with _lock:
        hit = _have.get(src.key)
        if hit and time.time() - hit[0] < 600:
            return hit[1], hit[2]
    kinds, cover = set(), None
    try:
        rows = src.query('SELECT name FROM system.tables WHERE database = {d:String}', {'d': src.db})
        names = {r[0] for r in rows}
        kinds = {k for k, t in src.flow.items() if t and t in names}
        if 'liq' in kinds:
            r = src.query(f'SELECT toUInt32(min(timestamp)), toUInt32(max(timestamp)) FROM {src.table(src.flow["liq"])}')
            cover = (int(r[0][0]), int(r[0][1])) if r else None
    except Exception as e:
        print(f'flow tables: {e}', flush=True)
    with _lock:
        _have[src.key] = (time.time(), kinds, cover)
    return kinds, cover


def _sql(src, tf, kind, symbol=None):
    T = src.table(src.flow[kind])
    sym = ' AND symbol = {s:String}' if symbol else ''
    sec = TF_SEC[tf]
    if kind == 'metrics':
        cols = FIELDS_SQL
        if sec < 300:
            return (f'SELECT toString(symbol), toUInt32(timestamp), {", ".join(cols)} FROM {T} FINAL '
                    f'WHERE timestamp > toDateTime({{a:UInt32}}) AND timestamp <= toDateTime({{z:UInt32}}){sym} '
                    f'ORDER BY symbol, timestamp')
        agg = ', '.join(f'argMaxIf({c}, timestamp, {c} > 0)' for c in cols)
        return (f'SELECT toString(symbol) AS s, toUInt32(max(timestamp)), {agg} FROM {T} FINAL '
                f'WHERE timestamp > toDateTime({{a:UInt32}}) AND timestamp <= toDateTime({{z:UInt32}}){sym} '
                f'GROUP BY s, {_bucket(tf, "timestamp - 1")} AS b ORDER BY s, b')
    if kind == 'funding':
        return (f'SELECT toString(symbol), toUInt32(funding_time), funding_rate, mark_price FROM {T} FINAL '
                f'WHERE funding_time >= toDateTime({{a:UInt32}}) AND funding_time < toDateTime({{z:UInt32}}){sym} '
                f'ORDER BY symbol, funding_time')
    if kind == 'taker':   # per bar: taker buy volume and the 1m rows it sums (a bar with missing minutes is left out)
        return (f'SELECT toString(symbol) AS s, toUInt32({_bucket(tf, "timestamp")}) AS b, sum(taker_buy_volume), count() '
                f'FROM {T} FINAL WHERE timestamp >= toDateTime({{a:UInt32}}) AND timestamp < toDateTime({{z:UInt32}}){sym} '
                f'GROUP BY s, b ORDER BY s, b')
    return (f'SELECT toString(symbol) AS s, toUInt32({_bucket(tf, "timestamp")}) AS b, sum(long_usd), sum(long_count), '
            f'sum(short_usd), sum(short_count) FROM {T} WHERE timestamp >= toDateTime({{a:UInt32}}) '
            f'AND timestamp < toDateTime({{z:UInt32}}){sym} GROUP BY s, b ORDER BY s, b')


FIELDS_SQL = ('oi', 'oi_usd', 'top_account_lsr', 'top_position_lsr', 'global_lsr')


def _group(rows):
    out = {}
    i = 0
    while i < len(rows):
        j, s = i, rows[i][0]
        while j < len(rows) and rows[j][0] == s:
            j += 1
        out[s] = np.array([r[1:] for r in rows[i:j]], dtype=np.float64)
        i = j
    return out


def _lookback(kind, sec):
    return 86400 + 2 * sec if kind == 'funding' else 2 * sec


def _line_up(pts, kind, c, cover):
    """{field: array} aligned to the candles c (ts in ms, open times)."""
    n = len(c.ts)
    sec = TF_SEC[c.tf]
    out = {f: np.full(n, np.nan) for f in FIELDS[kind]}
    if pts is None or not len(pts):
        if kind == 'liq' and cover:
            start = c.ts // 1000
            inside = (start + sec > cover[0]) & (start <= cover[1])
            for f in out:
                out[f][inside] = 0.0
        return out
    t = pts[:, 0]
    start = c.ts // 1000
    end = start + sec
    if kind == 'taker':
        k = np.clip(np.searchsorted(t, start), 0, len(t) - 1)
        ok = (t[k] == start) & (pts[k, 2] >= 0.9 * sec / 60)
        out['takerBuy'] = np.where(ok, pts[k, 1], np.nan)
        return out
    if kind == 'liq':
        cs = np.vstack([np.zeros(pts.shape[1] - 1), np.cumsum(pts[:, 1:], axis=0)])
        a = np.searchsorted(t, start, side='left')
        b = np.searchsorted(t, end, side='left')
        sums = cs[b] - cs[a]
        inside = (b > a)
        if cover:
            inside |= (start + sec > cover[0]) & (start <= cover[1])
        for x, f in enumerate(FIELDS[kind]):
            out[f] = np.where(inside, sums[:, x], np.nan)
        return out
    idx = np.searchsorted(t, end, side='left' if kind == 'funding' else 'right') - 1
    ok = idx >= 0
    k = np.clip(idx, 0, None)
    stale = 86400 + sec if kind == 'funding' else max(2 * sec, 900)
    ok &= (end - t[k]) <= stale
    for x, f in enumerate(FIELDS[kind]):
        v = pts[k, x + 1]
        if kind == 'metrics':
            ok_f = ok & (v > 0)
        else:
            ok_f = ok
        out[f] = np.where(ok_f, v, np.nan)
    return out


def _tail(src, symbol, after):
    """Open interest and ratios after ClickHouse's newest snapshot, from Binance REST (cached)."""
    k = (src.key, symbol)
    hit = _tails.get(k)
    if hit and hit[1] == after and time.time() - hit[0] < TAIL_TTL:
        return hit[2]
    rows = {}

    def row(ts):
        t = int(ts) // 1000
        return rows.setdefault(t, [t, 0.0, 0.0, 0.0, 0.0, 0.0])
    try:
        start = (after + 1) * 1000
        for r in live.futures_data('openInterestHist', symbol, start):
            x = row(r['timestamp'])
            x[1], x[2] = float(r['sumOpenInterest']), float(r['sumOpenInterestValue'])
        for col, ep in ((3, 'topLongShortAccountRatio'), (4, 'topLongShortPositionRatio'), (5, 'globalLongShortAccountRatio')):
            for r in live.futures_data(ep, symbol, start):
                row(r['timestamp'])[col] = float(r['longShortRatio'])
    except live.RateLimited:
        return hit[2] if hit else None
    except Exception as e:
        print(f'flow tail {symbol}: {e}', flush=True)
        return hit[2] if hit else None
    pts = np.array(sorted(p for p in rows.values() if p[0] > after), dtype=np.float64).reshape(-1, 6)
    _tails[k] = (time.time(), after, pts)
    if len(_tails) > 5000:
        _tails.clear()
    return pts


def _with_tail(src, symbol, pts, last, tail_ok):
    """Append the REST tail (raw 5m snapshots) after ClickHouse's newest snapshot `last`."""
    if not tail_ok or not last or src.live != 'binance-futures' or time.time() - last < 900:
        return pts
    tail = _tail(src, symbol, last)
    if tail is None or not len(tail):
        return pts
    return tail if pts is None or not len(pts) else np.vstack([pts[pts[:, 0] <= last], tail])


def funding_events(src, symbol, a_s, z_s):
    """Funding settlements of a symbol in [a_s, z_s): (times in s, rates) or None without a funding table."""
    kinds, _ = available(src)
    if 'funding' not in kinds:
        return None
    rows = src.query(_sql(src, '1h', 'funding', symbol), {'a': int(a_s), 'z': int(z_s), 's': symbol})
    if not rows:
        return np.zeros(0, np.int64), np.zeros(0)
    return np.array([int(r[1]) for r in rows], np.int64), np.array([float(r[2]) for r in rows])


def provider(src, recent, tail=False):
    """f(candles, kind) -> {field: array} for data.flow. recent: screens / paper (every symbol at once, the latest
    SCREEN_BARS bars); else one symbol per call (a backtest window). tail: fill the newest open interest / ratios
    from Binance REST."""
    memo = {}

    def f(c, kind):
        kinds, cover = available(src)
        if kind not in kinds or not len(c.ts):
            return None
        sec = TF_SEC[c.tf]
        key = (c.symbol, c.tf, kind, int(c.ts[0]), int(c.ts[-1]))
        if key in memo:
            return memo[key]
        if recent:
            pts, last = _recent_points(src, c, kind)
        else:
            frm = int(c.ts[0]) // 1000 - _lookback(kind, sec)
            rows = src.query(_sql(src, c.tf, kind, c.symbol), {'a': frm, 'z': int(c.ts[-1]) // 1000 + sec, 's': c.symbol})
            pts = _group(rows).get(c.symbol)
            last = int(pts[-1, 0]) if pts is not None and len(pts) else 0
        if kind == 'metrics':
            pts = _with_tail(src, c.symbol, pts, last, tail)
        if kind == 'liq' and cover:   # the rollup is written live (1-2 minutes behind)
            cover = (cover[0], max(cover[1], int(time.time()) - 120))
        memo[key] = _line_up(pts, kind, c, cover)
        return memo[key]
    return f


def _recent_points(src, c, kind):
    """Points of c's symbol from the all-symbols cache of (tf, kind); refreshed after TTL[kind]."""
    sec = TF_SEC[c.tf]
    need = int(c.ts[-1]) // 1000 - SCREEN_BARS * sec - _lookback(kind, sec)
    if kind == 'taker':
        need = max(need, int(c.ts[-1]) // 1000 - TAKER_DAYS * 86400)
    k = (src.key, c.tf, kind)
    with _lock:
        e = _all.get(k)
        fresh = e and time.time() - e['at'] < TTL[kind] and e['frm'] <= need
    if not fresh:
        frm = need if not e else min(need, e['frm'])
        rows = src.query(_sql(src, c.tf, kind), {'a': frm, 'z': int(time.time()) + sec}, timeout=180)
        data = _group(rows)
        e = {'at': time.time(), 'frm': frm, 'data': data}
        with _lock:
            _all[k] = e
    pts = e['data'].get(c.symbol)
    last = int(pts[-1, 0]) if pts is not None and len(pts) else 0
    return pts, last
