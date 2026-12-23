import numpy as np

from .. import metrics
from . import Base, register
from .linear import Scaler


@register
class KNN(Base):
    """Nearest neighbours: finds the most similar past bars (a fixed-size pool of the latest) and takes their outcome."""
    name, label, family = 'knn', 'Nearest neighbours', 'classic'
    PARAMS = {'k': (50, 1, 1000, 'int', 'neighbours to vote'),
              'pool': (5000, 100, 50000, 'int', 'latest training bars kept as references')}

    def fit(self, X, y, Xv, yv, report, stop):
        self.sc = Scaler(X)
        self.R, self.ry = self.sc(X[-self.p['pool']:]), y[-self.p['pool']:]
        k = self.p['k']
        steps = sorted({max(1, int(k * f)) for f in (0.1, 0.25, 0.5, 0.75, 1.0)})   # the curve: score by k
        tr = slice(max(0, len(y) - 2000), len(y))     # a recent sample of the training rows
        for kk in steps:
            if stop():
                break
            self.k = kk
            r = {f'train_{n}': v for n, v in metrics.scores(y[tr], self.predict(X[tr])).items()}
            if Xv is not None:
                r.update({f'valid_{n}': v for n, v in metrics.scores(yv, self.predict(Xv)).items()})
            report(kk, r)
        self.k = k
        return self

    def predict(self, X):
        Z = self.sc(X)
        out = np.full(len(Z), np.nan)
        ok = np.isfinite(Z).all(axis=1)
        idx = np.where(ok)[0]
        k = min(self.k, len(self.ry))
        rr = (self.R ** 2).sum(axis=1)
        for a in range(0, len(idx), 1000):
            q = Z[idx[a:a + 1000]]
            d = (q ** 2).sum(axis=1)[:, None] - 2 * q @ self.R.T + rr[None, :]
            nn = np.argpartition(d, k - 1, axis=1)[:, :k]
            out[idx[a:a + 1000]] = self.ry[nn].mean(axis=1)
        return out

    def state(self):
        return {'k': self.k, 'R': self.R.round(6).tolist(), 'ry': self.ry.astype(int).tolist(), 'scaler': self.sc.state()}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.k, m.R, m.ry, m.sc = int(st['k']), np.array(st['R']), np.array(st['ry'], float), Scaler(state=st['scaler'])
        return m
