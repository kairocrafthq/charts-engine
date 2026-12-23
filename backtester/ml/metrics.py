"""Scores of a probability against 0 / 1 labels, and the reports of the training view."""
import numpy as np

EPS = 1e-12


def auc(y, p):
    """Area under the ROC curve (rank form, ties averaged); NaN with one class."""
    y = np.asarray(y) > 0.5
    npos = int(y.sum())
    nneg = len(y) - npos
    if npos == 0 or nneg == 0:
        return float('nan')
    _, inv, counts = np.unique(np.asarray(p, float), return_inverse=True, return_counts=True)
    first = np.r_[0, np.cumsum(counts)[:-1]]
    ranks = (first + (counts + 1) / 2)[inv]          # 1-based ranks, ties averaged
    return float((ranks[y].sum() - npos * (npos + 1) / 2) / (npos * nneg))


def logloss(y, p):
    p = np.clip(p, EPS, 1 - EPS)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def accuracy(y, p, thr=0.5):
    return float(np.mean((p > thr) == (y > 0.5)))


def scores(y, p):
    return {'loss': logloss(y, p), 'auc': auc(y, p), 'acc': accuracy(y, p)}


def confusion(y, p, thr=0.5):
    yp, yt = p > thr, y > 0.5
    return {'tp': int((yp & yt).sum()), 'fp': int((yp & ~yt).sum()), 'fn': int((~yp & yt).sum()), 'tn': int((~yp & ~yt).sum())}


def histogram(y, p, bins=20):
    e = np.linspace(0, 1, bins + 1)
    return {'edges': e.tolist(), 'pos': np.histogram(p[y > 0.5], e)[0].tolist(), 'neg': np.histogram(p[y <= 0.5], e)[0].tolist()}


def calibration(y, p, bins=10):
    e = np.linspace(0, 1, bins + 1)
    k = np.clip(np.digitize(p, e) - 1, 0, bins - 1)
    out = []
    for i in range(bins):
        m = k == i
        if m.any():
            out.append({'p': float(p[m].mean()), 'y': float(y[m].mean()), 'n': int(m.sum())})
    return out


def lift(ret, p, levels=(0.5, 0.6, 0.7)):
    """The average forward move of all rows and of the rows above each probability level (before costs)."""
    out = {'all': {'n': len(ret), 'mean': float(np.mean(ret)) if len(ret) else None}}
    for lv in levels:
        m = p > lv
        out[str(lv)] = {'n': int(m.sum()), 'mean': float(np.mean(ret[m])) if m.any() else None}
    return out


def permutation_importance(predict, X, y, names, seed=1, repeats=1):
    """AUC lost when a feature's column is shuffled (on held-out rows): how much the model relies on it."""
    rng = np.random.default_rng(seed)
    base = auc(y, predict(X))
    out = []
    for j, nm in enumerate(names):
        drop = 0.0
        for _ in range(repeats):
            Xs = X.copy()
            Xs[..., j] = Xs[rng.permutation(len(Xs))][..., j]      # rows (or whole windows) of one feature shuffled
            drop += base - auc(y, predict(Xs))
        out.append({'name': nm, 'value': float(drop / repeats)})
    return sorted(out, key=lambda r: -r['value'])
