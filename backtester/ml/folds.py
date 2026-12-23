"""Walk-forward folds with purge: the samples split by time into folds + 1 blocks of equal size; fold k trains on
everything before block k (minus a purge of the target's horizon: the labels of the last training bars reach into
the test block) and is scored on block k. Training only ever sees the past of what it is scored on, so no embargo
is needed after the test block."""
import numpy as np


def walk_forward(ts, folds, purge_ms):
    """[(train_idx, test_idx, (test_start_ms, test_end_ms))] for rows sorted by ts."""
    n = len(ts)
    edges = np.linspace(0, n, folds + 2).astype(int)
    out = []
    for k in range(1, folds + 1):
        a, b = edges[k], edges[k + 1]
        # a block starts at a new bar time (rows of several symbols share one)
        while 0 < a < n and ts[a] == ts[a - 1]:
            a += 1
        if b - a < 2:
            continue
        t0 = ts[a]
        tr = np.arange(0, int(np.searchsorted(ts, t0 - purge_ms, side='left')))
        if len(tr) < 50:
            continue
        out.append((tr, np.arange(a, b), (int(t0), int(ts[b - 1]))))
    return out
