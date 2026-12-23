"""Histogram decision trees (numba): a single decision tree and gradient boosted trees on the log-loss.

Features are cut into at most `bins` quantile bins of the training rows; a split sends x <= edge left. Trees are
stored with their raw thresholds, so prediction needs no binning (a NaN feature gives a NaN probability).
"""
import numpy as np
from numba import njit

from .. import metrics
from . import Base, register


def _sig(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


def bin_edges(X, bins):
    out = []
    for j in range(X.shape[1]):
        q = np.unique(np.quantile(X[:, j], np.linspace(0, 1, bins + 1)[1:-1]))
        out.append(q.astype(np.float64))
    return out


def binned(X, edges):
    Xb = np.empty(X.shape, np.uint8)
    for j, e in enumerate(edges):
        Xb[:, j] = np.searchsorted(e, X[:, j], side='left')
    return Xb


@njit(cache=True)
def _build(Xb, g, h, rows, nb, max_depth, min_leaf, lam, min_gain):
    """One tree on the rows (partitioned in place). Returns feat, sbin, left, right, value, gain per feature."""
    nf = Xb.shape[1]
    cap = 2 ** (max_depth + 1)
    feat = np.full(cap, -1, np.int64)
    sbin = np.zeros(cap, np.int64)
    left = np.full(cap, -1, np.int64)
    right = np.full(cap, -1, np.int64)
    value = np.zeros(cap)
    fgain = np.zeros(nf)
    st_node = np.zeros(cap, np.int64); st_a = np.zeros(cap, np.int64); st_b = np.zeros(cap, np.int64); st_d = np.zeros(cap, np.int64)
    sp = 1
    st_node[0], st_a[0], st_b[0], st_d[0] = 0, 0, len(rows), 0
    nn = 1
    hg = np.zeros((nf, 256)); hh = np.zeros((nf, 256)); hc = np.zeros((nf, 256), np.int64)
    while sp > 0:
        sp -= 1
        node, a, b, d = st_node[sp], st_a[sp], st_b[sp], st_d[sp]
        G = 0.0; H = 0.0
        for k in range(a, b):
            r = rows[k]; G += g[r]; H += h[r]
        value[node] = -G / (H + lam)
        if d >= max_depth or b - a < 2 * min_leaf:
            continue
        hg[:, :] = 0.0; hh[:, :] = 0.0; hc[:, :] = 0
        for k in range(a, b):
            r = rows[k]
            for j in range(nf):
                v = Xb[r, j]
                hg[j, v] += g[r]; hh[j, v] += h[r]; hc[j, v] += 1
        parent = G * G / (H + lam)
        best, bf, bs = min_gain, -1, -1
        for j in range(nf):
            GL = 0.0; HL = 0.0; CL = 0
            for s in range(nb[j]):
                GL += hg[j, s]; HL += hh[j, s]; CL += hc[j, s]
                CR = (b - a) - CL
                if CL < min_leaf:
                    continue
                if CR < min_leaf:
                    break
                GR = G - GL; HR = H - HL
                gain = GL * GL / (HL + lam) + GR * GR / (HR + lam) - parent
                if gain > best:
                    best, bf, bs = gain, j, s
        if bf < 0:
            continue
        # partition rows[a:b] by Xb[:, bf] <= bs
        i, k2 = a, b - 1
        while i <= k2:
            if Xb[rows[i], bf] <= bs:
                i += 1
            else:
                t = rows[i]; rows[i] = rows[k2]; rows[k2] = t; k2 -= 1
        feat[node], sbin[node] = bf, bs
        fgain[bf] += best
        left[node], right[node] = nn, nn + 1
        st_node[sp], st_a[sp], st_b[sp], st_d[sp] = nn, a, i, d + 1; sp += 1
        st_node[sp], st_a[sp], st_b[sp], st_d[sp] = nn + 1, i, b, d + 1; sp += 1
        nn += 2
    return feat[:nn], sbin[:nn], left[:nn], right[:nn], value[:nn], fgain


@njit(cache=True)
def _apply_binned(Xb, feat, sbin, left, right, value):
    n = Xb.shape[0]
    out = np.empty(n)
    for i in range(n):
        k = 0
        while feat[k] >= 0:
            k = left[k] if Xb[i, feat[k]] <= sbin[k] else right[k]
        out[i] = value[k]
    return out


@njit(cache=True)
def _predict_raw(X, offs, feat, thr, left, right, value, base, lr):
    n = X.shape[0]
    out = np.full(n, base)
    for i in range(n):
        bad = False
        for j in range(X.shape[1]):
            if np.isnan(X[i, j]):
                bad = True
        if bad:
            out[i] = np.nan
            continue
        s = base
        for t in range(len(offs) - 1):
            k = offs[t]
            while feat[k] >= 0:
                k = offs[t] + (left[k] if X[i, feat[k]] <= thr[k] else right[k])
            s += lr * value[k]
        out[i] = s
    return out


class _Forest:
    """Trees kept as flat arrays (node indexes local to their tree), raw thresholds."""

    def __init__(self):
        self.parts = []

    def add(self, feat, sbin, left, right, value, edges):
        thr = np.array([edges[f][s] if f >= 0 and s < len(edges[f]) else np.inf for f, s in zip(feat, sbin)])
        self.parts.append((feat.copy(), thr, left.copy(), right.copy(), value.copy()))

    def arrays(self):
        if not hasattr(self, '_arr') or self._n != len(self.parts):
            offs = np.r_[0, np.cumsum([len(p[0]) for p in self.parts])].astype(np.int64)
            cat = [np.concatenate([p[i] for p in self.parts]) if self.parts else np.zeros(0) for i in range(5)]
            self._arr = (offs, cat[0].astype(np.int64), cat[1].astype(np.float64), cat[2].astype(np.int64),
                         cat[3].astype(np.int64), cat[4].astype(np.float64))
            self._n = len(self.parts)
        return self._arr

    def state(self):
        return [[p[0].tolist(), [None if not np.isfinite(t) else float(t) for t in p[1]], p[2].tolist(), p[3].tolist(),
                 p[4].tolist()] for p in self.parts]

    @classmethod
    def load(cls, st):
        f = cls()
        for a, t, l, r, v in st:
            f.parts.append((np.array(a, np.int64), np.array([np.inf if x is None else x for x in t]), np.array(l, np.int64),
                            np.array(r, np.int64), np.array(v, float)))
        return f


class _TreeModel(Base):
    def predict(self, X):
        offs, feat, thr, left, right, value = self.forest.arrays()
        return _sig(_predict_raw(np.ascontiguousarray(X, np.float64), offs, feat, thr, left, right, value, self.base, self.lr))

    def state(self):
        return {'base': self.base, 'lr': self.lr, 'trees': self.forest.state()}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.base, m.lr, m.forest = float(st['base']), float(st['lr']), _Forest.load(st['trees'])
        return m

    def _report(self, report, step, y, F, yv, Fv):
        r = {f'train_{k}': x for k, x in metrics.scores(y, _sig(F)).items()}
        if yv is not None:
            r.update({f'valid_{k}': x for k, x in metrics.scores(yv, _sig(Fv)).items()})
        report(step, r)


@register
class GBM(_TreeModel):
    """Gradient boosted trees: many small trees, each correcting the ones before. Strong on tabular features."""
    name, label, family = 'gbm', 'Gradient boosting', 'classic'
    PARAMS = {'trees': (200, 1, 3000, 'int', 'number of trees (iterations)'),
              'depth': (4, 1, 10, 'int', 'depth of each tree'),
              'learning_rate': (0.05, 0.001, 1.0, 'float', 'shrinkage of each tree'),
              'min_leaf': (100, 1, 100000, 'int', 'fewest rows in a leaf'),
              'l2': (1.0, 0.0, 100.0, 'float', 'leaf weight penalty'),
              'subsample': (0.8, 0.1, 1.0, 'float', 'share of rows per tree'),
              'bins': (64, 4, 255, 'int', 'histogram bins per feature')}

    def fit(self, X, y, Xv, yv, report, stop):
        p = self.p
        rng = np.random.default_rng(self.seed)
        edges = bin_edges(X, p['bins'])
        nb = np.array([len(e) + 1 for e in edges], np.int64)
        Xb = binned(X, edges)
        Xvb = binned(Xv, edges) if Xv is not None else None
        ybar = min(max(y.mean(), 1e-6), 1 - 1e-6)
        self.base, self.lr, self.forest = float(np.log(ybar / (1 - ybar))), p['learning_rate'], _Forest()
        F = np.full(len(y), self.base)
        Fv = np.full(len(yv), self.base) if Xv is not None else None
        self.gain = np.zeros(X.shape[1])
        every = max(1, p['trees'] // 100)
        for t in range(1, p['trees'] + 1):
            if stop():
                break
            pr = _sig(F)
            g, h = pr - y, np.maximum(pr * (1 - pr), 1e-6)
            rows = np.arange(len(y)) if p['subsample'] >= 1 else np.sort(rng.choice(len(y), int(len(y) * p['subsample']), replace=False))
            rows = rows.astype(np.int64)
            tree = _build(Xb, g, h, rows, nb, p['depth'], p['min_leaf'], p['l2'], 0.0)
            self.forest.add(*tree[:5], edges)
            self.gain += tree[5]
            F += self.lr * _apply_binned(Xb, *tree[:5])
            if Fv is not None:
                Fv += self.lr * _apply_binned(Xvb, *tree[:5])
            if t % every == 0 or t == p['trees']:
                self._report(report, t, y, F, yv, Fv)
        return self


@register
class DecisionTree(_TreeModel):
    """Decision tree: one tree of if-then splits; easy to read, the probability is the share of rises in a leaf."""
    name, label, family = 'tree', 'Decision tree', 'classic'
    PARAMS = {'depth': (5, 1, 12, 'int', 'deepest split'),
              'min_leaf': (200, 1, 100000, 'int', 'fewest rows in a leaf'),
              'bins': (64, 4, 255, 'int', 'histogram bins per feature')}

    def fit(self, X, y, Xv, yv, report, stop):
        p = self.p
        edges = bin_edges(X, p['bins'])
        nb = np.array([len(e) + 1 for e in edges], np.int64)
        Xb = binned(X, edges)
        Xvb = binned(Xv, edges) if Xv is not None else None
        ybar = min(max(y.mean(), 1e-6), 1 - 1e-6)
        g, h = ybar - y, np.full(len(y), 1.0)
        for d in range(1, p['depth'] + 1):     # the curves: one point per depth
            if stop():
                break
            rows = np.arange(len(y), dtype=np.int64)
            feat, sbin, left, right, value, fgain = _build(Xb, g, h, rows, nb, d, p['min_leaf'], 1e-9, 0.0)
            # leaves: the share of rises in the leaf (as log-odds)
            leaf = _leaf_ids(Xb, feat, sbin, left, right)
            for k in np.unique(leaf):
                q = min(max(y[leaf == k].mean(), 1e-4), 1 - 1e-4)
                value[k] = np.log(q / (1 - q))
            self.base, self.lr, self.forest = 0.0, 1.0, _Forest()
            self.forest.add(feat, sbin, left, right, value, edges)
            self.gain = fgain
            F = _apply_binned(Xb, feat, sbin, left, right, value)
            Fv = _apply_binned(Xvb, feat, sbin, left, right, value) if Xvb is not None else None
            self._report(report, d, y, F, yv, Fv)
        return self


@njit(cache=True)
def _leaf_ids(Xb, feat, sbin, left, right):
    out = np.empty(Xb.shape[0], np.int64)
    for i in range(Xb.shape[0]):
        k = 0
        while feat[k] >= 0:
            k = left[k] if Xb[i, feat[k]] <= sbin[k] else right[k]
        out[i] = k
    return out


@register
class GBMReturn(GBM):
    """Return regression (gradient boosting): predicts the size of the move, not only its direction (squared error
    on the target's move, in units of its spread, outliers capped). Its value is a score: above 0.5 the expected
    move is up, and the further from 0.5 the larger; the target's threshold is used only to score it (AUC)."""
    name, label, family = 'gbm_return', 'Return regression (gradient boosting)', 'classic'
    context = True        # it trains on the moves themselves
    SPREAD = 4.0          # a predicted move of one spread → sigmoid(4) ≈ 0.98

    def predict(self, X, groups=None):
        return super().predict(X)

    def fit(self, X, y, Xv, yv, report, stop, ctx):
        p, K = self.p, self.SPREAD
        rng = np.random.default_rng(self.seed)
        ret = np.asarray(ctx['ret'], float)
        sd = float(np.nanstd(ret)) or 1.0
        z = np.clip(np.nan_to_num(ret / sd), -4, 4)
        edges = bin_edges(X, p['bins'])
        nb = np.array([len(e) + 1 for e in edges], np.int64)
        Xb = binned(X, edges)
        Xvb = binned(Xv, edges) if Xv is not None else None
        self.base, self.lr, self.forest = float(z.mean()), p['learning_rate'], _Forest()
        F = np.full(len(z), self.base)
        Fv = np.full(len(yv), self.base) if Xv is not None else None
        zv = np.clip(np.nan_to_num(np.asarray(ctx['ret_v'], float) / sd), -4, 4) if Xv is not None and 'ret_v' in ctx else None
        self.gain = np.zeros(X.shape[1])
        h = np.ones(len(z))
        every = max(1, p['trees'] // 100)
        for t in range(1, p['trees'] + 1):
            if stop():
                break
            rows = np.arange(len(z)) if p['subsample'] >= 1 else np.sort(rng.choice(len(z), int(len(z) * p['subsample']), replace=False))
            tree = _build(Xb, F - z, h, rows.astype(np.int64), nb, p['depth'], p['min_leaf'], p['l2'], 0.0)
            self.forest.add(*tree[:5], edges)
            self.gain += tree[5]
            F += self.lr * _apply_binned(Xb, *tree[:5])
            if Fv is not None:
                Fv += self.lr * _apply_binned(Xvb, *tree[:5])
            if t % every == 0 or t == p['trees']:
                r = {'train_loss': float(np.mean((F - z) ** 2)), 'train_auc': metrics.auc(y, F)}
                if Fv is not None:
                    r['valid_auc'] = metrics.auc(yv, Fv)
                    if zv is not None:
                        r['valid_loss'] = float(np.mean((Fv - zv) ** 2))
                report(t, r)
        self.base, self.lr = self.base * K, self.lr * K       # the score: sigmoid(K × predicted move in spreads)
        return self
