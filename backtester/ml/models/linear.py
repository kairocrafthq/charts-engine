import numpy as np

from .. import metrics
from . import Base, register


def _sig(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


class Scaler:
    def __init__(self, X=None, state=None):
        if state:
            self.mu, self.sd = np.array(state['mu']), np.array(state['sd'])
        else:
            self.mu = X.mean(axis=0)
            self.sd = X.std(axis=0)
            self.sd[self.sd == 0] = 1.0

    def __call__(self, X):
        return (X - self.mu) / self.sd

    def state(self):
        return {'mu': self.mu.tolist(), 'sd': self.sd.tolist()}


@register
class Logistic(Base):
    """Logistic regression: a weighted sum of the standardized features. The simple baseline."""
    name, label, family = 'logistic', 'Logistic regression', 'classic'
    PARAMS = {'iterations': (300, 10, 5000, 'int', 'gradient steps'),
              'learning_rate': (0.05, 0.0001, 1.0, 'float', 'step size (Adam)'),
              'l2': (0.001, 0.0, 10.0, 'float', 'weight penalty')}

    def fit(self, X, y, Xv, yv, report, stop):
        self.sc = Scaler(X)
        Z = self.sc(X)
        Zv = self.sc(Xv) if Xv is not None else None
        n, f = Z.shape
        w, b = np.zeros(f), float(np.log((y.mean() + 1e-9) / (1 - y.mean() + 1e-9)))
        m, v, mb, vb = np.zeros(f), np.zeros(f), 0.0, 0.0
        lr, l2, it = self.p['learning_rate'], self.p['l2'], self.p['iterations']
        every = max(1, it // 100)
        for t in range(1, it + 1):
            if stop():
                break
            p = _sig(Z @ w + b)
            g = Z.T @ (p - y) / n + l2 * w
            gb = float(np.mean(p - y))
            m = 0.9 * m + 0.1 * g; v = 0.999 * v + 0.001 * g * g
            mb = 0.9 * mb + 0.1 * gb; vb = 0.999 * vb + 0.001 * gb * gb
            c1, c2 = 1 - 0.9 ** t, 1 - 0.999 ** t
            w -= lr * (m / c1) / (np.sqrt(v / c2) + 1e-8)
            b -= lr * (mb / c1) / (np.sqrt(vb / c2) + 1e-8)
            if t % every == 0 or t == it:
                self.w, self.b = w, b
                r = {f'train_{k}': x for k, x in metrics.scores(y, _sig(Z @ w + b)).items()}
                if Zv is not None:
                    r.update({f'valid_{k}': x for k, x in metrics.scores(yv, _sig(Zv @ w + b)).items()})
                report(t, r)
        self.w, self.b = w, b
        return self

    def predict(self, X):
        return _sig(self.sc(X) @ self.w + self.b)

    def state(self):
        return {'w': self.w.tolist(), 'b': self.b, 'scaler': self.sc.state()}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.w, m.b, m.sc = np.array(st['w']), float(st['b']), Scaler(state=st['scaler'])
        return m
