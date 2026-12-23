"""MAP-Elites strategy search: evolves readable rules ("RSI(14) < 31 and Change(1) > -0.8") instead of fitting a model.

A rule is one to three conditions on the features (a feature above or below one of its training quantiles). Each
rule is scored on the training bars by the target's average move after it fires, minus the cost of a round trip,
shrunk toward zero when it fired only a few times. MAP-Elites keeps the best rule of every cell of a grid — how
often a rule fires (columns) × the feature it starts with (rows) — so the search ends with many different good
rules, not one overfitted winner. Each generation mutates elites (a threshold, a direction, a feature, a condition
added or dropped) and keeps a child where it beats its cell. As an operand the value is the share of the best rules
(`ensemble`) that fire on the bar: "model > 0.5" is a majority of them.
"""
import numpy as np

from .. import metrics
from . import Base, register

QUANTILES = np.linspace(0.02, 0.98, 25)
FREQ = np.geomspace(0.002, 0.5, 9)          # column edges: share of bars a rule fires on
MAX_ROWS = 16


class _Rules:
    def __init__(self, Q):
        self.Q = Q                          # (features, quantiles) thresholds

    def fire(self, X, rule):
        m = np.ones(len(X), bool)
        for j, d, q in rule:
            t = self.Q[j, q]
            m &= (X[:, j] > t) if d > 0 else (X[:, j] < t)
        return m


@register
class MAPElites(Base):
    """MAP-Elites: searches readable entry rules on the features and keeps the best one per frequency and feature."""
    name, label, family = 'map_elites', 'MAP-Elites rule search', 'search'
    context = True
    PARAMS = {'generations': (80, 1, 2000, 'int', 'rounds of mutation'),
              'batch': (64, 4, 1024, 'int', 'children per round'),
              'conditions': (3, 1, 5, 'int', 'most conditions in a rule'),
              'min_signals': (30, 1, 100000, 'int', 'fewest firings for a rule to count'),
              'fee': (0.0014, 0.0, 0.02, 'float', 'cost of a round trip (fees + slippage, fraction)'),
              'ensemble': (5, 1, 50, 'int', 'best rules that vote as the operand')}

    def predict(self, X, groups=None):
        p = np.full(len(X), np.nan)
        ok = np.isfinite(X).all(1)
        if ok.any() and self.best:
            p[ok] = np.mean([self.rules.fire(X[ok], r) for r in self.best], axis=0)
        elif ok.any():
            p[ok] = 0.0
        return p

    # ------------------------------------------------------------------ the search
    def _score(self, m, ret):
        n = int(m.sum())
        if n < self.p['min_signals']:
            return None, n
        mu = float(ret[m].mean()) - self.p['fee']
        return mu * n / (n + 4 * self.p['min_signals']), n      # shrunk toward 0 when it fired rarely

    def _cell(self, rule, n, N):
        col = int(np.clip(np.searchsorted(FREQ, n / N) - 1, 0, len(FREQ) - 2))
        return rule[0][0] % self.rows, col

    def _random_rule(self, f):
        k = int(self.rng.integers(1, self.p['conditions'] + 1))
        return [(int(self.rng.integers(f)), int(self.rng.choice([-1, 1])), int(self.rng.integers(len(QUANTILES)))) for _ in range(k)]

    def _mutate(self, rule, f):
        r = list(rule)
        op = self.rng.integers(5)
        i = int(self.rng.integers(len(r)))
        j, d, q = r[i]
        if op == 0:
            r[i] = (j, d, int(np.clip(q + self.rng.integers(-3, 4), 0, len(QUANTILES) - 1)))
        elif op == 1:
            r[i] = (j, -d, q)
        elif op == 2:
            r[i] = (int(self.rng.integers(f)), d, q)
        elif op == 3 and len(r) < self.p['conditions']:
            r.append(self._random_rule(f)[0])
        elif len(r) > 1:
            r.pop(i)
        else:
            r[i] = (j, d, int(self.rng.integers(len(QUANTILES))))
        return r

    def fit(self, X, y, Xv, yv, report, stop, ctx):
        self.rng = np.random.default_rng(self.seed)
        f = X.shape[1]
        self.rows = min(f, MAX_ROWS)
        self.rules = _Rules(np.nanquantile(X, QUANTILES, axis=0).T)
        ret = np.nan_to_num(np.asarray(ctx['ret'], float))
        ok = np.isfinite(X).all(1)
        Xt, rt = np.where(ok[:, None], X, np.nan), np.where(ok, ret, 0.0)
        N = len(X)
        arch = {}                                            # cell → (fitness, rule, firings)

        def offer(rule):
            m = self.rules.fire(Xt, rule)
            s, n = self._score(m, rt)
            if s is None:
                return
            c = self._cell(rule, n, N)
            if c not in arch or s > arch[c][0]:
                arch[c] = (s, rule, n)

        for _ in range(max(4 * self.p['batch'], 200)):
            offer(self._random_rule(f))
        rv = np.nan_to_num(np.asarray(ctx['ret_v'], float)) if Xv is not None and 'ret_v' in ctx else None
        every = max(1, self.p['generations'] // 80)
        for g in range(1, self.p['generations'] + 1):
            if stop():
                break
            if arch:
                keys = list(arch)
                for _ in range(self.p['batch']):
                    offer(self._mutate(arch[keys[self.rng.integers(len(keys))]][1], f))
            else:
                for _ in range(self.p['batch']):
                    offer(self._random_rule(f))
            if g % every == 0 or g == self.p['generations']:
                self._finish(arch)
                r = {'train_reward': 100 * max((a[0] for a in arch.values()), default=0.0),
                     'train_coverage': len(arch) / (self.rows * (len(FREQ) - 1)),
                     'train_auc': metrics.auc(y, np.nan_to_num(self.predict(X)))}
                if rv is not None:
                    pv = self.predict(Xv)
                    sig = np.nan_to_num(pv) > 0.5
                    r['valid_auc'] = metrics.auc(yv, np.nan_to_num(pv))
                    r['valid_reward'] = 100 * (float(rv[sig].mean()) - self.p['fee']) if sig.any() else 0.0
                report(g, r)
        self._finish(arch)
        self.grid = [{'row': c[0], 'col': c[1], 'fitness': 100 * a[0], 'signals': a[2], 'rule': [list(x) for x in a[1]]}
                     for c, a in sorted(arch.items())]
        return self

    def _finish(self, arch):
        top = sorted(arch.values(), key=lambda a: -a[0])[:self.p['ensemble']]
        self.best = [a[1] for a in top if a[0] > 0] or [a[1] for a in top[:1]]

    def describe(self, names):
        """The grid for the training view, with the rules written out."""
        return {'freq': FREQ.tolist(), 'rows': [names[i] for i in range(self.rows)],
                'cells': [{'row': c['row'], 'col': c['col'], 'fitness': c['fitness'], 'signals': c['signals'],
                           'rule': [{'f': names[j], 'op': '>' if d > 0 else '<', 'v': float(self.rules.Q[j, q])} for j, d, q in c['rule']]}
                          for c in self.grid]}

    def state(self):
        return {'Q': np.round(self.rules.Q, 8).tolist(), 'best': [[list(x) for x in r] for r in self.best], 'rows': self.rows}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.rules = _Rules(np.array(st['Q'], float))
        m.best = [[tuple(int(v) for v in x) for x in r] for r in st['best']]
        m.rows = int(st['rows'])
        return m
