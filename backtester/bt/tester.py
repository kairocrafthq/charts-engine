"""Strategy tester (backtest over a window) and paper trading (the same strategy stepped on new closed bars)."""
import time

import numpy as np

from backtestengine import data, metrics, runner, sim
from . import flow, market

MAX_BARS = 250_000          # per symbol and run


def _f(v):
    return float(v) if np.isfinite(v) else None


REASONS = {sim.R_SL: 'sl', sim.R_TP: 'tp', sim.R_TRAIL: 'trail', sim.R_LIQ: 'liq'}


def _trades(r, size, costs=None, funding=None):
    """Closed trades for the API. reason: sl, tp, trail (a trailing stop) or liq (liquidated: the margin is lost).
    run_up / draw: the best / worst move while open. ret: the net per 1 of size (the UI scales it for other position
    sizes, e.g. a % of equity). funding: (times s, rates) of the symbol: a position open at a settlement pays
    side × rate of its value (a long pays a positive rate); fund_ret is that per 1 of size, included in ret."""
    side = r['side']
    net = r['net'] * (size / 1000.0) if len(side) else np.zeros(0)
    fund = np.zeros(len(side))
    if funding is not None and len(side) and len(funding[0]):
        ft, fr = funding
        cum = np.concatenate([[0.0], np.cumsum(fr)])
        a = np.searchsorted(ft, r['entry_ts'] // 1000, side='right')
        b = np.searchsorted(ft, r['exit_ts'] // 1000, side='right')
        fund = -side * (cum[b] - cum[a])
        net = net + fund * size
    out = []
    for j in range(len(side)):
        s, ep, xp = int(side[j]), float(r['entry_px'][j]), float(r['exit_px'][j])
        q = size / ep
        out.append({'side': s, 'entry_ts': int(r['entry_ts'][j]) // 1000, 'exit_ts': int(r['exit_ts'][j]) // 1000,
                    'entry_px': ep, 'exit_px': xp, 'net': float(net[j]), 'ret': float(net[j]) / size,
                    'reason': REASONS.get(int(r['reason'][j]), 'tp'), 'fund_ret': float(fund[j]),
                    'stop': _f(r['stop_lvl'][j]), 'tp': _f(r['tp_lvl'][j]), 'bars': int(r['bars'][j]),
                    'run_up': float(r['run_up'][j]) * q, 'draw': float(r['draw'][j]) * q})
    return out, net


def _clean(m):
    out = {}
    for k, v in m.items():
        if isinstance(v, (float, np.floating)):
            out[k] = float(v) if np.isfinite(v) else None
        elif isinstance(v, (np.integer,)):
            out[k] = int(v)
        else:
            out[k] = v
    return out


BH_POINTS = 600


def _buy_hold(series, start_ms, end_ms):
    """Buy and hold of the symbols in equal parts: {t: [s], r: [return]} on a grid of at most BH_POINTS times (a
    symbol counts from its first bar in the window)."""
    if not series:
        return None
    grid = np.linspace(start_ms, end_ms, BH_POINTS).astype(np.int64)
    acc = np.zeros(len(grid))
    for ts, close in series:
        i = np.searchsorted(ts, grid, side='right') - 1
        v = np.where(i >= 0, close[np.clip(i, 0, None)] / close[0], 1.0)
        acc += v
    r = acc / len(series) - 1.0
    return {'t': (grid // 1000).tolist(), 'r': [round(float(x), 6) for x in r]}


def backtest(src, strategy, symbols, start_s, end_s, size=1000.0, deadline=None, costs=None):
    t0 = time.time()
    start_ms, end_ms = start_s * 1000, end_s * 1000
    sec = market.TF_SEC[strategy['tf']]
    if (end_s - start_s) / sec > MAX_BARS:
        raise ValueError(f'the window is more than {MAX_BARS:,} bars of {strategy["tf"]}; shorten it or use a higher timeframe')
    out, all_e, all_x, all_n, bh = [], [], [], [], []
    for s in symbols:
        if deadline and time.time() > deadline:
            out.append({'symbol': s, 'skipped': 'time limit reached'})
            continue
        data.use(market.window_provider(src, start_ms, end_ms, tail=len(symbols) <= flow.TAIL_SYMBOLS))
        c = data.load(s, strategy['tf'])
        if not len(c):
            out.append({'symbol': s, 'skipped': 'no data'})
            continue
        # start at the first bar that has the warm-up behind it, when the symbol was listed later
        st = max(start_ms, int(c.ts[min(len(c) - 1, 256)]))
        r = runner.run(strategy, s, st, end_ms, costs=costs)
        if r is None:
            out.append({'symbol': s, 'skipped': 'not enough history or a data gap in the window'})
            continue
        k = (c.ts >= st) & (c.ts <= end_ms)
        if k.any():
            bh.append((c.ts[k].astype(np.int64), c.close[k].astype(float)))
        fund = None
        if (costs or {}).get('funding'):
            try:
                fund = flow.funding_events(src, s, st // 1000, end_ms // 1000 + 1)
            except Exception:   # no funding table / query error: the run without funding
                fund = None
        trades, net = _trades(r, size, costs, fund)
        m = metrics.compute(r['entry_ts'], r['exit_ts'], net, size, st, end_ms) if len(net) else {'net': 0.0, 'trades': 0}
        out.append({'symbol': s, 'start': st // 1000, 'metrics': _clean(m), 'trades': trades})
        all_e.append(r['entry_ts']); all_x.append(r['exit_ts']); all_n.append(net)
    total = None
    if all_n and sum(len(n) for n in all_n):
        e, x, n = np.concatenate(all_e), np.concatenate(all_x), np.concatenate(all_n)
        total = _clean(metrics.compute(e, x, n, size * len(all_n), start_ms, end_ms, symbols=len(all_n)))
    return {'symbols': out, 'total': total, 'buy_hold': _buy_hold(bh, start_ms, end_ms),
            'costs': {'fee': sim.FEE, 'slip': sim.SLIP, 'stop_slip': sim.STOP_SLIP, 'leverage': 1.0, **(costs or {})},
            'ms': int((time.time() - t0) * 1000)}


def paper_step(src, strategy, symbols, state, start_s, size=1000.0, costs=None):
    """Advance a paper-trading run. state: {symbol: [resume, last]}: resume = the first bar whose signal is not yet
    acted on (the signal bar of the open position, or the last processed bar), last = the last bar processed.
    Returns per symbol the trades closed since, the open position (marked to the last close) and the new resume
    time; 'skip' when no bar closed since the last step."""
    tf = strategy['tf']
    sec = market.TF_SEC[tf]
    tail = len(symbols) <= flow.TAIL_SYMBOLS
    data.use(market.recent_provider(src, tail))
    universe = market.recent(src, tf)
    out = {}
    for s in symbols:
        c = universe.get(s)
        if c is None or not len(c):
            out[s] = {'status': 'no data'}
            continue
        last = int(c.ts[-1]) // 1000
        resume, done = (state.get(s) or [None, None])[:2]
        if done is not None and last <= done:
            out[s] = {'status': 'skip'}
            continue
        if resume is None:
            # the first signal bar is the first bar that closes after the run started
            resume = (start_s // sec) * sec
        if resume > last:
            out[s] = {'status': 'waiting', 'resume': resume, 'last_ts': last, 'last_close': float(c.close[-1])}
            continue
        if resume * 1000 < int(c.ts[0]) + 256 * sec * 1000:
            # fell behind the recent cache (the engine was down): read the window from ClickHouse
            data.use(market.window_provider(src, resume * 1000, last * 1000, tail))
        r = runner.run(strategy, s, resume * 1000, last * 1000, costs=costs)
        data.use(market.recent_provider(src, tail))
        if r is None:
            out[s] = {'status': 'gap', 'resume': resume, 'last_ts': last, 'last_close': float(c.close[-1])}
            continue
        trades, _ = _trades(r, size, costs)
        op = r['open']
        if op:
            q = size / op['entry_px']
            co = costs or {}
            upnl = (r['last_close'] - op['entry_px']) * q * op['side'] - (q * op['entry_px'] + q * r['last_close']) * (co.get('fee', sim.FEE) + co.get('slip', sim.SLIP))
            op = {'side': op['side'], 'entry_ts': op['entry_ts'] // 1000, 'entry_px': op['entry_px'],
                  'stop': op['stop'] if np.isfinite(op['stop']) else None, 'tp': op['tp'] if np.isfinite(op['tp']) else None,
                  'upnl': float(upnl)}
            nxt = r['open']['signal_ts'] // 1000
        elif r.get('pending_ts') is not None:   # an entry order still waits: re-made from its signal next step
            nxt = r['pending_ts'] // 1000
        else:
            nxt = r['last_ts'] // 1000
        out[s] = {'status': 'ok', 'trades': trades, 'open': op, 'resume': nxt, 'last_ts': r['last_ts'] // 1000,
                  'last_close': r['last_close']}
    return out


# --------------------------------------------------------------------------- optimization

MAX_COMBOS = 400
TOP_OOS = 10
METRICS = ('net', 'profit_factor', 'sharpe', 'net_dd', 'win_pct')


def _set_path(obj, path, value):
    """Set a value inside the app strategy JSON by its path of keys / indexes (KeyError / IndexError when absent)."""
    cur = obj
    for k in path[:-1]:
        cur = cur[k]
    last = path[-1]
    if (last not in cur) if isinstance(cur, dict) else not (isinstance(last, int) and 0 <= last < len(cur)):
        raise KeyError(last)
    cur[last] = value


def _score(m, metric):
    if not m or not m.get('trades'):
        return None
    if metric == 'net_dd':
        dd = m.get('max_dd') or 0
        return m['net'] / dd if dd > 0 else (m['net'] if m['net'] > 0 else None)
    v = m.get(metric)
    return float(v) if v is not None else None


def optimize(src, app_strategy, params, symbols, start_s, end_s, size=1000.0, costs=None, oos=0.3, metric='net',
             deadline=None, validate=None):
    """Grid search: every combination of the params' values (paths into the app strategy) runs on the in-sample part
    of the window (the first 1 - oos of it); the TOP_OOS best by `metric` run again on the out-of-sample rest.
    validate: app strategy -> engine strategy (spec.strategy). Returns the runs with their in-sample metrics (and
    out-of-sample ones for the best), in the order of the grid."""
    import copy
    import itertools
    t0 = time.time()
    start_ms, end_ms = start_s * 1000, end_s * 1000
    split_ms = int(start_ms + (end_ms - start_ms) * (1 - oos)) if oos > 0 else end_ms
    grid = list(itertools.product(*[p['values'] for p in params]))
    if len(grid) > MAX_COMBOS:
        raise ValueError(f'{len(grid)} combinations: at most {MAX_COMBOS} (fewer values or a larger step)')
    candles, funding = {}, {}
    data.use(market.window_provider(src, start_ms, end_ms, tail=len(symbols) <= flow.TAIL_SYMBOLS))

    def run_set(st, a_ms, b_ms):
        e_all, x_all, n_all, used = [], [], [], 0
        for s in symbols:
            if s not in candles:
                candles[s] = data.load(s, st['tf'])
            c = candles[s]
            if not len(c):
                continue
            a = max(a_ms, int(c.ts[min(len(c) - 1, 256)]))
            if a >= b_ms:
                continue
            r = runner.run(st, s, a, b_ms, costs=costs)
            if r is None:
                continue
            fund = None
            if (costs or {}).get('funding'):
                if s not in funding:
                    try:
                        funding[s] = flow.funding_events(src, s, start_s, end_s + 1)
                    except Exception:
                        funding[s] = None
                fund = funding[s]
            _, net = _trades(r, size, costs, fund)
            used += 1
            e_all.append(r['entry_ts']); x_all.append(r['exit_ts']); n_all.append(net)
        if not used:
            return None
        e, x, n = np.concatenate(e_all), np.concatenate(x_all), np.concatenate(n_all)
        if not len(n):
            return {'trades': 0, 'net': 0.0}
        return _clean(metrics.compute(e, x, n, size * used, a_ms, b_ms, symbols=used))

    runs, stopped = [], None
    for combo in grid:
        if deadline and time.time() > deadline:
            stopped = 'time limit reached'
            break
        st_app = copy.deepcopy(app_strategy)
        try:
            for p, v in zip(params, combo):
                _set_path(st_app, p['path'], v)
            st = validate(st_app) if validate else st_app
        except (KeyError, IndexError, TypeError) as e:
            raise ValueError(f'parameter path not in the strategy: {e}') from None
        except ValueError as e:
            runs.append({'values': list(combo), 'error': str(e)})
            continue
        runs.append({'values': list(combo), 'is': run_set(st, start_ms, split_ms), '_st': st})
    ranked = sorted([r for r in runs if _score(r.get('is'), metric) is not None], key=lambda r: -_score(r['is'], metric))
    if split_ms < end_ms:
        for r in ranked[:TOP_OOS]:
            if deadline and time.time() > deadline:
                stopped = stopped or 'time limit reached'
                break
            r['oos'] = run_set(r['_st'], split_ms, end_ms)
    for i, r in enumerate(ranked):
        r['rank'] = i + 1
    for r in runs:
        r.pop('_st', None)
    return {'runs': runs, 'metric': metric, 'split': split_ms // 1000, 'combos': len(grid), 'stopped': stopped,
            'ms': int((time.time() - t0) * 1000)}
