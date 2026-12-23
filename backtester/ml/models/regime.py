"""Regimes and clusters (numpy / numba): a hidden Markov model of market states, a Gaussian mixture and dynamic time
warping distances to typical shapes, alone or as extra features of gradient boosting.

No look-ahead: a bar's regime is the HMM's *filtered* probability (the forward pass over the window that ends at the
bar), never the smoothed one, which would use the bars after it. EM on the training windows may use both passes:
that is fitting, and only on training rows.
"""
import numpy as np
from numba import njit

from .. import metrics
from . import Base, register
from .linear import Scaler
from .trees import GBM

LOG2PI = np.log(2 * np.pi)
GBM_PARAMS = {'trees': (150, 1, 3000, 'int', 'trees of the gradient boosting on top'),
              'depth': (3, 1, 10, 'int', 'depth of each tree'),
              'learning_rate': (0.05, 0.001, 1.0, 'float', 'shrinkage of each tree'),
              'min_leaf': (100, 1, 100000, 'int', 'fewest rows in a leaf')}


def _gbm(p, seed):
    g = GBM.check({k: p[k] for k in GBM_PARAMS})
    return GBM(g, seed)


def _scores(prefix, y, p):
    return {f'{prefix}_{k}': v for k, v in metrics.scores(y, p).items()}


# ======================================================================= HMM
class HMM:
    """Gaussian HMM with diagonal covariances on standardized features."""

    def __init__(self, k, seed=1, state=None):
        self.k = k
        if state:
            self.pi, self.A = np.array(state['pi']), np.array(state['A'])
            self.mu, self.sd = np.array(state['mu']), np.array(state['sd'])

    def init(self, Z, rng):
        idx = rng.choice(len(Z), self.k, replace=False)
        self.mu = Z[idx].copy()
        self.sd = np.ones_like(self.mu)
        self.pi = np.full(self.k, 1 / self.k)
        self.A = np.full((self.k, self.k), 0.1 / max(1, self.k - 1))
        np.fill_diagonal(self.A, 0.9)
        if self.k == 1:
            self.A[:] = 1.0

    def loge(self, W):
        """(n, L, k) log emission densities."""
        d = (W[:, :, None, :] - self.mu[None, None]) / self.sd[None, None]
        return -0.5 * (d * d).sum(-1) - np.log(self.sd).sum(-1)[None, None] - 0.5 * W.shape[-1] * LOG2PI

    def filtered_all(self, W):
        """(n, L, k): P(state at each bar of the window | the window's bars up to it), the forward pass only."""
        e = self.loge(W)
        out = np.empty(e.shape)
        a = self.pi[None] * np.exp(e[:, 0] - e[:, 0].max(1, keepdims=True))
        a /= a.sum(1, keepdims=True)
        out[:, 0] = a
        for t in range(1, W.shape[1]):
            a = (a @ self.A) * np.exp(e[:, t] - e[:, t].max(1, keepdims=True))
            a /= a.sum(1, keepdims=True) + 1e-300
            out[:, t] = a
        return out

    def filtered(self, W):
        """(n, k): P(state at the window's last bar | the window's bars), the forward pass only."""
        e = self.loge(W)
        a = self.pi[None] * np.exp(e[:, 0] - e[:, 0].max(1, keepdims=True))
        a /= a.sum(1, keepdims=True)
        for t in range(1, W.shape[1]):
            a = (a @ self.A) * np.exp(e[:, t] - e[:, t].max(1, keepdims=True))
            a /= a.sum(1, keepdims=True) + 1e-300
        return a

    def em_step(self, W):
        """One Baum-Welch step on windows as independent sequences; returns the mean log-likelihood per bar."""
        n, L, _ = W.shape
        e = self.loge(W)
        m = e.max(2, keepdims=True)
        b = np.exp(e - m)
        alpha = np.empty((n, L, self.k)); c = np.empty((n, L))
        a = self.pi[None] * b[:, 0]
        c[:, 0] = a.sum(1); alpha[:, 0] = a / c[:, :1]
        for t in range(1, L):
            a = (alpha[:, t - 1] @ self.A) * b[:, t]
            c[:, t] = a.sum(1) + 1e-300; alpha[:, t] = a / c[:, t:t + 1]
        beta = np.ones((n, L, self.k))
        for t in range(L - 2, -1, -1):
            beta[:, t] = ((b[:, t + 1] * beta[:, t + 1]) @ self.A.T) / c[:, t + 1:t + 2]
        g = alpha * beta
        g /= g.sum(2, keepdims=True)
        xi = (alpha[:, :-1, :, None] * self.A[None, None] * (b[:, 1:] * beta[:, 1:])[:, :, None, :]) / c[:, 1:, None, None]
        self.pi = g[:, 0].mean(0) + 1e-6; self.pi /= self.pi.sum()
        A = xi.sum((0, 1)) + 1e-6
        self.A = A / A.sum(1, keepdims=True)
        w = g.reshape(-1, self.k); X = W.reshape(-1, W.shape[-1])
        tot = w.sum(0)[:, None] + 1e-9
        self.mu = (w.T @ X) / tot
        var = (w.T @ (X * X)) / tot - self.mu ** 2
        self.sd = np.sqrt(np.maximum(var, 1e-3))
        return float((np.log(c).sum() + m.sum()) / (n * L))

    def state(self):
        return {'pi': self.pi.tolist(), 'A': self.A.tolist(), 'mu': self.mu.tolist(), 'sd': self.sd.tolist()}


def _ok(W):
    return np.isfinite(W).all(axis=(1, 2))


class _HMMBase(Base):
    sequence = True

    def _hmm_fit(self, W, report=None, y=None, Wv=None, yv=None, stop=lambda: False):
        rng = np.random.default_rng(self.seed)
        self.sc = Scaler(W[:, -1, :])
        sample = W[rng.choice(len(W), min(len(W), self.p.get('sample', 1500)), replace=False)] if len(W) else W
        Z = self.sc(sample)
        self.hmm = HMM(self.p['states'], self.seed)
        self.hmm.init(Z.reshape(-1, Z.shape[-1]), rng)
        for it in range(1, self.p['iterations'] + 1):
            if stop():
                break
            ll = self.hmm.em_step(Z)
            if report:
                report(it, ll)

    def regimes(self, W):
        out = np.full((len(W), self.hmm.k), np.nan)
        ok = _ok(W)
        if ok.any():
            out[ok] = self.hmm.filtered(self.sc(W[ok]))
        return out


@register
class HMMRegime(_HMMBase):
    """Hidden Markov regimes: finds a few market states and how often price moved in each; the probability follows the current state."""
    name, label, family = 'hmm', 'Market regimes (HMM)', 'regime'
    PARAMS = {'states': (3, 2, 8, 'int', 'hidden states (regimes)'),
              'window': (64, 8, 256, 'int', 'bars the state is read from (the filter runs over them)'),
              'iterations': (30, 1, 300, 'int', 'EM iterations')}

    def fit(self, W, y, Wv, yv, report, stop):
        def step(it, ll):
            self.rate = self._rates(W, y)
            r = {**_scores('train', y, self.predict(W)), 'train_ll': ll}
            if Wv is not None:
                r.update(_scores('valid', yv, self.predict(Wv)))
            report(it, r)
        self._hmm_fit(W, step, y, Wv, yv, stop)
        self.rate = self._rates(W, y)
        return self

    def _rates(self, W, y):
        P = self.regimes(W)
        return (P * y[:, None]).sum(0) / (P.sum(0) + 1e-9)

    def predict(self, W):
        return self.regimes(W) @ self.rate

    def state(self):
        return {'hmm': self.hmm.state(), 'scaler': self.sc.state(), 'rate': self.rate.tolist()}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.hmm, m.sc, m.rate = HMM(params['states'], state=st['hmm']), Scaler(state=st['scaler']), np.array(st['rate'])
        return m


@register
class HMMGBM(_HMMBase):
    """HMM regimes + gradient boosting: the boosting learns from the bar's features and the current regime probabilities."""
    name, label, family = 'hmm_gbm', 'Regimes + gradient boosting (HMM + GBM)', 'regime'
    PARAMS = {'states': (3, 2, 8, 'int', 'hidden states (regimes)'),
              'window': (64, 8, 256, 'int', 'bars the state is read from'),
              'iterations': (20, 1, 300, 'int', 'EM iterations of the HMM'), **GBM_PARAMS}

    def _z(self, W):
        return np.column_stack([W[:, -1, :].astype(float), self.regimes(W)])

    def fit(self, W, y, Wv, yv, report, stop):
        self._hmm_fit(W, None, stop=stop)
        self.gbm = _gbm(self.p, self.seed).fit(self._z(W), y, self._z(Wv) if Wv is not None else None, yv, report, stop)
        self.gain = self.gbm.gain[:W.shape[-1]] + 0   # the bar's own features (regime columns summed apart)
        return self

    def predict(self, W):
        p = self.gbm.predict(self._z(W))
        p[~_ok(W)] = np.nan
        return p

    def state(self):
        return {'hmm': self.hmm.state(), 'scaler': self.sc.state(), 'gbm': self.gbm.state()}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.hmm, m.sc = HMM(params['states'], state=st['hmm']), Scaler(state=st['scaler'])
        m.gbm = GBM.load(GBM.check({k: params[k] for k in GBM_PARAMS}), st['gbm'])
        return m


# ======================================================================= GMM
class GMM:
    def __init__(self, k, state=None):
        self.k = k
        if state:
            self.w, self.mu, self.sd = np.array(state['w']), np.array(state['mu']), np.array(state['sd'])

    def fit(self, Z, iters, rng):
        self.mu = Z[rng.choice(len(Z), self.k, replace=False)].copy()
        self.sd = np.ones_like(self.mu); self.w = np.full(self.k, 1 / self.k)
        for _ in range(iters):
            r = self.resp(Z)
            tot = r.sum(0) + 1e-9
            self.w = tot / tot.sum()
            self.mu = (r.T @ Z) / tot[:, None]
            self.sd = np.sqrt(np.maximum((r.T @ (Z * Z)) / tot[:, None] - self.mu ** 2, 1e-3))
        return self

    def resp(self, Z):
        d = (Z[:, None, :] - self.mu[None]) / self.sd[None]
        lp = np.log(self.w)[None] - 0.5 * (d * d).sum(-1) - np.log(self.sd).sum(-1)[None]
        lp -= lp.max(1, keepdims=True)
        p = np.exp(lp)
        return p / p.sum(1, keepdims=True)

    def state(self):
        return {'w': self.w.tolist(), 'mu': self.mu.tolist(), 'sd': self.sd.tolist()}


@register
class GMMGBM(Base):
    """Clusters + gradient boosting: groups similar bars (Gaussian mixture), then boosting learns from the features and the cluster probabilities."""
    name, label, family = 'gmm_gbm', 'Clusters + gradient boosting (GMM + GBM)', 'regime'
    PARAMS = {'clusters': (5, 2, 20, 'int', 'clusters'), 'iterations': (50, 1, 500, 'int', 'EM iterations of the mixture'), **GBM_PARAMS}

    def _z(self, X):
        out = np.full((len(X), self.gmm.k), np.nan)
        ok = np.isfinite(X).all(1)
        out[ok] = self.gmm.resp(self.sc(X[ok]))
        return np.column_stack([X, out])

    def fit(self, X, y, Xv, yv, report, stop):
        rng = np.random.default_rng(self.seed)
        self.sc = Scaler(X)
        Z = self.sc(X)
        self.gmm = GMM(self.p['clusters']).fit(Z[rng.choice(len(Z), min(len(Z), 20000), replace=False)], self.p['iterations'], rng)
        self.gbm = _gbm(self.p, self.seed).fit(self._z(X), y, self._z(Xv) if Xv is not None else None, yv, report, stop)
        self.gain = self.gbm.gain[:X.shape[1]] + 0
        return self

    def predict(self, X):
        p = self.gbm.predict(self._z(X))
        p[~np.isfinite(X).all(1)] = np.nan
        return p

    def state(self):
        return {'gmm': self.gmm.state(), 'scaler': self.sc.state(), 'gbm': self.gbm.state()}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.gmm, m.sc = GMM(params['clusters'], state=st['gmm']), Scaler(state=st['scaler'])
        m.gbm = GBM.load(GBM.check({k: params[k] for k in GBM_PARAMS}), st['gbm'])
        return m


# ======================================================================= DTW
@njit(cache=True)
def _dtw(a, b, band):
    n, m = len(a), len(b)
    D = np.full((n + 1, m + 1), np.inf)
    D[0, 0] = 0.0
    for i in range(1, n + 1):
        lo, hi = max(1, i - band), min(m, i + band)
        for j in range(lo, hi + 1):
            d = (a[i - 1] - b[j - 1]) ** 2
            D[i, j] = d + min(D[i - 1, j], D[i, j - 1], D[i - 1, j - 1])
    return np.sqrt(D[n, m])


@njit(cache=True)
def _dtw_many(S, P, band):
    out = np.empty((S.shape[0], P.shape[0]))
    for i in range(S.shape[0]):
        for k in range(P.shape[0]):
            out[i, k] = _dtw(S[i], P[k], band)
    return out


def _znorm(S):
    mu = S.mean(1, keepdims=True); sd = S.std(1, keepdims=True)
    return (S - mu) / np.where(sd > 0, sd, 1)


@register
class DTWGBM(Base):
    """Shapes + gradient boosting: finds typical shapes of the first feature (dynamic time warping) and learns from how close the last bars are to each."""
    name, label, family = 'dtw_gbm', 'Shapes + gradient boosting (DTW + GBM)', 'regime'
    sequence = True
    PARAMS = {'window': (30, 8, 128, 'int', 'bars in a shape (of the first feature)'),
              'shapes': (6, 2, 20, 'int', 'typical shapes to compare with'),
              'band': (5, 1, 64, 'int', 'how far DTW may stretch time (bars)'), **GBM_PARAMS}

    def _z(self, W):
        ok = _ok(W)
        d = np.full((len(W), len(self.P)), np.nan)
        if ok.any():
            d[ok] = _dtw_many(_znorm(W[ok, :, 0].astype(np.float64)), self.P, self.p['band'])
        return np.column_stack([W[:, -1, :].astype(float), d])

    def fit(self, W, y, Wv, yv, report, stop):
        rng = np.random.default_rng(self.seed)
        S = _znorm(W[rng.choice(len(W), min(len(W), 400), replace=False), :, 0].astype(np.float64))
        # farthest-first: spread-out typical shapes from a sample of the training windows
        P = [S[0]]
        dmin = _dtw_many(S, np.array(P), self.p['band'])[:, 0]
        while len(P) < min(self.p['shapes'], len(S)):
            i = int(np.argmax(dmin)); P.append(S[i])
            dmin = np.minimum(dmin, _dtw_many(S, S[i:i + 1], self.p['band'])[:, 0])
        self.P = np.array(P)
        self.gbm = _gbm(self.p, self.seed).fit(self._z(W), y, self._z(Wv) if Wv is not None else None, yv, report, stop)
        self.gain = self.gbm.gain[:W.shape[-1]] + 0
        return self

    def predict(self, W):
        p = self.gbm.predict(self._z(W))
        p[~_ok(W)] = np.nan
        return p

    def state(self):
        return {'P': self.P.tolist(), 'gbm': self.gbm.state()}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.P = np.array(st['P'])
        m.gbm = GBM.load(GBM.check({k: params[k] for k in GBM_PARAMS}), st['gbm'])
        return m
