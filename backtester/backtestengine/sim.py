"""
Trade simulation of the Python backtest engine, following the Node engine (backend/backtest.js, guide §4) rule for
rule; a parity check gives both the same trades.

- A signal at candle k's close enters at candle k+1's open; one position at a time; a signal while a position is
  open is ignored, so there is no re-entry on the candle a position exits on. Long wins when both sides signal.
- Exit kinds per side: 0 none, 1 pct of the fill, 2 ATR of the signal candle, 3 condition, 4 a trailing level (a
  price series: the value at candle i-1's close applies to candle i, from the entry candle on, like backtest.js
  re-evaluates a level that reads candle.*; optionally bounded by a fixed floor at pct of the fill).
- Price levels (1, 2) are known at the fill and are checked from the entry candle on against high/low; the stop
  wins when one candle touches both; a candle opening beyond a level fills at its open.
- A condition true at a candle's close exits at the next open (checked from the entry candle's close on), before
  any level; a condition stop comes before a condition take-profit.
- 5 a trailing stop at pct below the best price since the fill (above for a short), 6 the same at m ATR (of the
  signal candle at the fill, then of the previous candle); it only ratchets toward the price and is moved with the
  previous candles' highs / lows (never with the candle it is checked on).
- Entry orders per side (ek): 0 market (the next open), 1 limit and 2 stop at pct (or m ATR) from the signal candle's
  close, waiting up to N candles (then cancelled; signals while one waits are ignored). A limit fills at its price,
  or at the open when the candle opens beyond it; a stop entry likewise.
- Leverage > 1: an isolated position is liquidated at entry × (1 ∓ 1/leverage ± maintenance margin); a stop that
  sits before the liquidation price is taken first unless the candle opens beyond the liquidation price.
- Reasons: 1 stop, 2 take-profit, 3 trailing stop, 4 liquidation.
- Stop exits (level or condition) fill stopSlippageRate worse. A position still open at the end is not a trade; it
  is returned as the open state (side, entry index, fill price, stop, take-profit) for paper trading.
"""
import numpy as np
from numba import njit

FEE, SLIP, STOP_SLIP = 0.0005, 0.0002, 0.0008   # backend/costDefaults.js
NONE, PCT, ATR, COND, LVL, TRAIL, TRAILA = 0, 1, 2, 3, 4, 5, 6
MARKET, LIMIT, STOPE = 0, 1, 2
R_SL, R_TP, R_TRAIL, R_LIQ = 1, 2, 3, 4
MMR = 0.005   # maintenance margin rate (backend/trading.py)


@njit(cache=True)
def _level(px, up, is_stop, kind, val, atr_sig):
    # long stop / short take-profit sit below the fill, the other two above
    below = up == is_stop
    if kind == PCT:
        return px * (1.0 - val) if below else px * (1.0 + val)
    if kind == ATR:
        return px - atr_sig * val if below else px + atr_sig * val
    return np.nan


@njit(cache=True)
def _trail(v, px, up, is_stop, floor):
    # Math.max(entry.open * (1 - floor), level) for a long stop, Math.min(...) above the fill; NaN stays NaN like in JS
    if floor > 0.0 and not np.isnan(v):
        if up == is_stop:
            return max(px * (1.0 - floor), v)
        return min(px * (1.0 + floor), v)
    return v


@njit(cache=True)
def simulate(o, h, l, first, lsig, ssig, sides_on,
             lsk, lsv, lsatr, lsc, ltk, ltv, ltatr, ltc,
             ssk, ssv, ssatr, ssc, stk, stv, statr, stc, stop_slip,
             c, entry, eatr_l, eatr_s, lev):
    """sides_on: (long_enabled, short_enabled). *k kind, *v pct or ATR multiple (kind 4: the floor pct, 0 = none),
    *atr the ATR series for that exit (kind 4: the level series), *c the condition series (kind 3).
    c: closes; entry: [long type, long pct or ATR multiple, long bars, short type, short value, short bars] (types
    MARKET / LIMIT / STOPE; a value < 0 means pct, > 0 ATR multiple of eatr_*); lev: leverage (1 = none).
    Returns side (1 long, -1 short), entry index, exit index, entry and exit price and reason of the closed trades,
    and the position still open at the end (see open_ below)."""
    n = len(o)
    side_o = np.empty(n, np.int8); ei_o = np.empty(n, np.int64); xi_o = np.empty(n, np.int64)
    ep_o = np.empty(n); xp_o = np.empty(n); rs_o = np.empty(n, np.int8)
    m = 0
    pos = 0; e = -1; px = 0.0; stop = np.nan; tp = np.nan; liq = np.nan; best = 0.0; sk_i = 0
    pend = 0; pend_px = 0.0; pend_until = -1; pend_type = 0; pend_k = -1
    # the first signal candle is the window's first candle, so the first possible entry is the open after it
    # (as the Node engine: no entry from a warm-up candle's signal)
    for i in range(first + 1, n):
        just_entered = False
        if pos == 0 and pend == 0:
            k = i - 1
            want = 0
            if sides_on[0] and lsig[k]:
                want = 1
            elif sides_on[1] and ssig[k]:
                want = -1
            if want != 0:
                off = 0 if want == 1 else 3
                et = int(entry[off])
                if et == MARKET:
                    pos = want
                    e = i; px = o[i]; just_entered = True; pend_k = k
                else:
                    v = entry[off + 1]
                    dist = c[k] * (-v) if v < 0 else (eatr_l[k] if want == 1 else eatr_s[k]) * v
                    # a long limit waits below the close, a long stop above it (a short the other way)
                    below = (want == 1) == (et == LIMIT)
                    pend = want; pend_type = et; pend_k = k
                    pend_px = c[k] - dist if below else c[k] + dist
                    pend_until = k + int(entry[off + 2])
        if pos == 0 and pend != 0:
            up_ = pend == 1
            fill = False
            if (up_ and pend_type == LIMIT) or ((not up_) and pend_type == STOPE):
                if l[i] <= pend_px:
                    fill = True; px = min(o[i], pend_px)
            else:
                if h[i] >= pend_px:
                    fill = True; px = max(o[i], pend_px)
            if fill:
                pos = pend; e = i; just_entered = True; pend = 0
            elif i >= pend_until:
                pend = 0
                continue
            else:
                continue
        if just_entered:
            k = pend_k
            if pos == 1:
                stop = _level(px, True, True, lsk if lsk < TRAIL else (PCT if lsk == TRAIL else ATR), lsv, lsatr[k])
                tp = _level(px, True, False, ltk, ltv, ltatr[k])
                sk_i = lsk
            else:
                stop = _level(px, False, True, ssk if ssk < TRAIL else (PCT if ssk == TRAIL else ATR), ssv, ssatr[k])
                tp = _level(px, False, False, stk, stv, statr[k])
                sk_i = ssk
            best = px
            liq = np.nan
            if lev > 1.0:
                liq = px * (1.0 - 1.0 / lev + MMR) if pos == 1 else px * (1.0 + 1.0 / lev - MMR)
        if pos == 0:
            continue
        up = pos == 1
        if up:
            sk, tk, sc, tc, sv, tv, sa, ta = lsk, ltk, lsc, ltc, lsv, ltv, lsatr, ltatr
        else:
            sk, tk, sc, tc, sv, tv, sa, ta = ssk, stk, ssc, stc, ssv, stv, ssatr, statr
        if sk == LVL:
            stop = _trail(sa[i - 1], px, up, True, sv)
        if tk == LVL:
            tp = _trail(ta[i - 1], px, up, False, tv)
        if (sk == TRAIL or sk == TRAILA) and not just_entered:
            best = max(best, h[i - 1]) if up else min(best, l[i - 1])
            dist = best * sv if sk == TRAIL else sa[i - 1] * sv
            if not np.isnan(dist):
                stop = max(stop, best - dist) if up else min(stop, best + dist)
        hit_stop = False; hit_tp = False; xp = 0.0
        if not just_entered:
            if sk == COND and sc[i - 1]:
                hit_stop = True; xp = o[i]
            elif tk == COND and tc[i - 1]:
                hit_tp = True; xp = o[i]
        if not hit_stop and not hit_tp and (sk == PCT or sk == ATR or sk == LVL or sk == TRAIL or sk == TRAILA):
            if (up and l[i] <= stop) or ((not up) and h[i] >= stop):
                hit_stop = True; xp = min(stop, o[i]) if up else max(stop, o[i])
        if not hit_stop and not hit_tp and (tk == PCT or tk == ATR or tk == LVL):
            if (up and h[i] >= tp) or ((not up) and l[i] <= tp):
                hit_tp = True; xp = max(tp, o[i]) if up else min(tp, o[i])
        reason = R_TRAIL if hit_stop and (sk == TRAIL or sk == TRAILA) else (R_SL if hit_stop else R_TP)
        if not np.isnan(liq):
            gap = (up and o[i] <= liq) or ((not up) and o[i] >= liq)
            crossed = (up and l[i] <= liq) or ((not up) and h[i] >= liq)
            stop_first = hit_stop and not gap and (not np.isnan(stop)) and ((up and stop > liq) or ((not up) and stop < liq))
            cond_exit = (hit_stop or hit_tp) and xp == o[i] and not gap
            if crossed and not stop_first and not cond_exit:
                hit_stop = False; hit_tp = True; xp = liq; reason = R_LIQ
        if hit_stop:
            xp = xp * (1.0 - stop_slip) if up else xp * (1.0 + stop_slip)
        if hit_stop or hit_tp:
            side_o[m] = pos; ei_o[m] = e; xi_o[m] = i; ep_o[m] = px; xp_o[m] = xp; rs_o[m] = reason
            m += 1
            pos = 0
    # [side, entry index, fill, stop, tp, the open position's signal index, a waiting entry order's signal index]
    open_ = np.array([float(pos), float(e if pos != 0 else -1), px if pos != 0 else np.nan,
                      stop if pos != 0 else np.nan, tp if pos != 0 else np.nan, float(pend_k if pos != 0 else -1),
                      float(pend_k if pend != 0 else -1)])
    return side_o[:m], ei_o[:m], xi_o[:m], ep_o[:m], xp_o[:m], open_, rs_o[:m]


def trade_net(side, ep, xp, size_usdt=1000.0, fee=FEE, slip=SLIP):
    """Net profit per trade after fee and slippage on both legs, as backend/stats.js computes it."""
    qty = size_usdt / ep
    gross = (xp - ep) * qty * side
    return gross - (qty * ep + qty * xp) * (fee + slip)
