"""The training set of a model: one row per bar and symbol, the features as the backtester computes them (the same
Frame / operand code a strategy uses, so a model sees what a strategy would) and the target.

A bar t's features are known at its close; the position would open at the next bar's open, so the target is the move
from open[t+1] to close[t+h]: 'up' = above +threshold, 'down' = below -threshold. The last h bars of a gap-free
segment have no target (dropped) and a row with a missing feature (warm-up) is dropped too.
"""
from dataclasses import dataclass

import numpy as np

from backtestengine import data
from backtestengine.strategy import WARM, Frame

MAX_ROWS = 2_000_000
MAX_WINDOW_VALUES = 150_000_000   # rows x window x features of a sequence model's set (float32: 600 MB)


@dataclass
class Dataset:
    X: np.ndarray        # (n, f) float64
    y: np.ndarray        # (n,) 0 / 1
    ret: np.ndarray      # (n,) the forward move (open[t+1] -> close[t+h]), for the lift report
    ts: np.ndarray       # (n,) int64 ms, the bar's open time; rows sorted by it
    sym: np.ndarray      # (n,) int index into symbols
    symbols: list
    names: list
    W: np.ndarray = None  # (n, L, f) float32: each row's last L bars of features (sequence models), else None

    def __len__(self):
        return len(self.y)


def feature_name(o):
    if 'x' in o:
        return o['x']
    if 'px' in o:
        s = o['px']
    else:
        s = o['ind'] + (f'.{o["f"]}' if o.get('f') else '') + (f'({", ".join(str(v) for v in o["p"])})' if o['p'] else '')
        if o.get('tf'):
            s += f' {o["tf"]}'
    return s + (f' [{o["sh"]}]' if o.get('sh') else '')


def forward(c, h):
    """open[t+1] -> close[t+h], NaN for the last h bars."""
    n = len(c)
    out = np.full(n, np.nan)
    if n > h:
        out[:n - h] = c.close[h:] / c.open[1:n - h + 1] - 1.0
    return out


def label(ret, target):
    thr = target['threshold']
    return (ret > thr) if target['kind'] == 'up' else (ret < -thr)


def matrix(frame, features):
    """Features of a Frame's candles (from its window start on), (n, f)."""
    return np.column_stack([np.asarray(frame.series(o), float)[frame.first:] for o in features])


def windows(Xfull, L, first=0):
    """(n, L, f) float32: for each row from `first` on, the L rows ending at it (rows before the start: NaN)."""
    Xf = np.asarray(Xfull, np.float32)
    if first < L - 1:
        Xf = np.vstack([np.full((L - 1 - first, Xf.shape[1]), np.nan, np.float32), Xf])
        first = L - 1
    v = np.lib.stride_tricks.sliding_window_view(Xf, L, axis=0)      # (m - L + 1, f, L)
    return np.ascontiguousarray(v[first - L + 1:].transpose(0, 2, 1))


def build(defn, start_ms, end_ms, stop=None, window=None):
    """Rows of every symbol in [start, end] (the caller has set the candle provider: data.use). window: also each
    row's last `window` bars of features (sequence models); a row without a full window is dropped."""
    tf, h = defn['tf'], defn['target']['horizon']
    parts = []
    for si, s in enumerate(defn['symbols']):
        c = data.load(s, tf)
        if not len(c):
            continue
        for a, b in c.segments():
            if stop and stop():
                return None
            i0 = max(a + WARM, int(np.searchsorted(c.ts, start_ms)))
            i1 = min(b, int(np.searchsorted(c.ts, end_ms, side='right')))
            if i1 - i0 <= h + 1:
                continue
            fr = Frame(s, tf, int(c.ts[i0]), int(c.ts[i1 - 1]), warm=WARM)
            if not fr.ok:
                continue
            full = np.column_stack([np.asarray(fr.series(o), float) for o in defn['features']])
            X = full[fr.first:]
            seg = c.slice(i0, i1)
            ret = forward(seg, h)
            keep = np.isfinite(ret) & np.isfinite(X).all(axis=1)
            W = None
            if window:
                W = windows(full, window, fr.first)
                keep &= np.isfinite(W).all(axis=(1, 2))
                W = W[keep]
            parts.append((X[keep], ret[keep], seg.ts[keep].astype(np.int64), np.full(int(keep.sum()), si), W))
    names = [feature_name(o) for o in defn['features']]
    if not parts:
        return Dataset(np.zeros((0, len(names))), np.zeros(0), np.zeros(0), np.zeros(0, np.int64), np.zeros(0, int),
                       defn['symbols'], names, np.zeros((0, window or 1, len(names)), np.float32) if window else None)
    X, ret, ts, sym = (np.concatenate([p[i] for p in parts]) for i in range(4))
    if len(ts) > MAX_ROWS:
        raise ValueError(f'the training set is {len(ts):,} rows (at most {MAX_ROWS:,}): fewer symbols, a shorter period or a higher timeframe')
    if window and len(ts) * window * len(names) > MAX_WINDOW_VALUES:
        raise ValueError(f'{len(ts):,} rows x a window of {window} x {len(names)} features is too large for a sequence model: '
                         'a shorter window, fewer features or a shorter period')
    o = np.argsort(ts, kind='stable')
    W = np.concatenate([p[4] for p in parts])[o] if window else None
    return Dataset(X[o], label(ret[o], defn['target']).astype(np.float64), ret[o], ts[o], sym[o], defn['symbols'], names, W)
