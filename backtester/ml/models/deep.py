"""Deep learning on the last bars (PyTorch, CPU; the ML image only): LSTM, Transformer encoder, 1-D CNN, and SimCLR
shape embeddings (contrastive, without labels) with a logistic head.

They read each bar's window of features (dataset.windows), standardized with the training rows' mean and spread,
and train in epochs; each epoch reports training and validation loss / AUC to the training view.
"""
import os

import numpy as np
import torch
from torch import nn

from .. import metrics
from . import Base, register
from .linear import Logistic, Scaler
from .regime import HMM

torch.set_num_threads(max(1, int(os.environ.get('ML_THREADS', '2'))))

TRAIN = {'epochs': (15, 1, 500, 'int', 'passes over the training bars'),
         'learning_rate': (0.002, 0.00001, 0.1, 'float', 'step size (Adam)'),
         'batch': (256, 16, 4096, 'int', 'bars per step'),
         'dropout': (0.1, 0.0, 0.8, 'float', 'share of units dropped while training'),
         'weight_decay': (0.0001, 0.0, 0.1, 'float', 'weight penalty')}


def _ok(W):
    return np.isfinite(W).all(axis=(1, 2))


def _scaled(sc, W):
    Z = ((W - sc.mu[None, None]) / sc.sd[None, None]).astype(np.float32)
    return torch.from_numpy(np.nan_to_num(Z))


def _to_state(module):
    return {k: v.detach().cpu().numpy().round(7).tolist() for k, v in module.state_dict().items()}


def _from_state(module, st):
    module.load_state_dict({k: torch.tensor(np.array(v, np.float32)) for k, v in st.items()})
    return module


class _Net(Base):
    """Common training loop of the supervised networks: binary cross-entropy on the window's last-bar target."""
    sequence = True

    def build(self, f):
        raise NotImplementedError

    def fit(self, W, y, Wv, yv, report, stop):
        torch.manual_seed(self.seed)
        rng = np.random.default_rng(self.seed)
        self.sc = Scaler(W[:, -1, :].astype(float))
        self.f = W.shape[-1]
        self.net = self.build(self.f)
        X = _scaled(self.sc, W); Y = torch.from_numpy(y.astype(np.float32))
        Xv = _scaled(self.sc, Wv) if Wv is not None else None
        opt = torch.optim.Adam(self.net.parameters(), lr=self.p['learning_rate'], weight_decay=self.p['weight_decay'])
        lossf = nn.BCEWithLogitsLoss()
        bs = self.p['batch']
        for ep in range(1, self.p['epochs'] + 1):
            if stop():
                break
            self.net.train()
            order = torch.from_numpy(rng.permutation(len(X)))
            for a in range(0, len(X), bs):
                b = order[a:a + bs]
                opt.zero_grad()
                loss = lossf(self.net(X[b]).squeeze(-1), Y[b])
                loss.backward()
                nn.utils.clip_grad_norm_(self.net.parameters(), 1.0)
                opt.step()
                if stop():
                    break
            r = {f'train_{k}': v for k, v in metrics.scores(y, self._prob(X)).items()}
            if Xv is not None:
                r.update({f'valid_{k}': v for k, v in metrics.scores(yv, self._prob(Xv)).items()})
            report(ep, r)
        return self

    def _prob(self, X):
        self.net.eval()
        out = []
        with torch.no_grad():
            for a in range(0, len(X), 4096):
                out.append(torch.sigmoid(self.net(X[a:a + 4096]).squeeze(-1)).numpy())
        return np.concatenate(out).astype(float) if out else np.zeros(0)

    def predict(self, W):
        p = np.full(len(W), np.nan)
        ok = _ok(W)
        if ok.any():
            p[ok] = self._prob(_scaled(self.sc, W[ok]))
        return p

    def state(self):
        return {'f': self.f, 'scaler': self.sc.state(), 'net': _to_state(self.net)}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.f, m.sc = int(st['f']), Scaler(state=st['scaler'])
        m.net = _from_state(m.build(m.f), st['net']).eval()
        return m


class _LSTM(nn.Module):
    def __init__(self, f, h, layers, drop):
        super().__init__()
        self.rnn = nn.LSTM(f, h, num_layers=layers, batch_first=True, dropout=drop if layers > 1 else 0.0)
        self.drop = nn.Dropout(drop)
        self.out = nn.Linear(h, 1)

    def forward(self, x):
        o, _ = self.rnn(x)
        return self.out(self.drop(o[:, -1]))


@register
class LSTM(_Net):
    """LSTM: a recurrent network that reads the last bars in order and keeps a memory of what mattered."""
    name, label, family = 'lstm', 'LSTM', 'deep'
    PARAMS = {'window': (32, 4, 256, 'int', 'bars it reads'), 'hidden': (32, 4, 256, 'int', 'memory size'),
              'layers': (1, 1, 4, 'int', 'stacked layers'), **TRAIN}

    def build(self, f):
        return _LSTM(f, self.p['hidden'], self.p['layers'], self.p['dropout'])



@register
class HMMLSTM(LSTM):
    """HMM regimes + LSTM: a hidden Markov model reads the market's regime at each bar (forward pass only, no
    look-ahead) and the LSTM reads the bars with their regime probabilities."""
    name, label, family = 'hmm_lstm', 'Regimes + LSTM (HMM + LSTM)', 'regime'
    PARAMS = {**LSTM.PARAMS, 'states': (3, 2, 8, 'int', 'hidden states (regimes)'),
              'hmm_iterations': (20, 1, 300, 'int', 'EM iterations of the HMM')}

    def _aug(self, W):
        ok = _ok(W)
        P = np.full(W.shape[:2] + (self.hmm.k,), np.nan, np.float32)
        if ok.any():
            P[ok] = self.hmm.filtered_all(self.hsc(W[ok].astype(float)))
        return np.concatenate([W, P], -1).astype(np.float32)

    def fit(self, W, y, Wv, yv, report, stop):
        rng = np.random.default_rng(self.seed)
        self.hsc = Scaler(W[:, -1, :].astype(float))
        ok = np.where(_ok(W))[0]
        sample = self.hsc(W[rng.choice(ok, min(len(ok), 1500), replace=False)].astype(float))
        self.hmm = HMM(self.p['states'], self.seed)
        self.hmm.init(sample.reshape(-1, sample.shape[-1]), rng)
        for _ in range(self.p['hmm_iterations']):
            if stop():
                return self
            self.hmm.em_step(sample)
        return super().fit(self._aug(W), y, self._aug(Wv) if Wv is not None else None, yv, report, stop)

    def predict(self, W):
        return super().predict(self._aug(W))

    def state(self):
        return {**super().state(), 'hmm': self.hmm.state(), 'hscaler': self.hsc.state()}

    @classmethod
    def load(cls, params, st):
        m = super().load(params, st)
        m.hmm, m.hsc = HMM(params['states'], state=st['hmm']), Scaler(state=st['hscaler'])
        return m

class _Trans(nn.Module):
    def __init__(self, f, L, d, heads, layers, drop):
        super().__init__()
        self.inp = nn.Linear(f, d)
        self.pos = nn.Parameter(torch.zeros(1, L, d))
        layer = nn.TransformerEncoderLayer(d, heads, dim_feedforward=2 * d, dropout=drop, batch_first=True)
        self.enc = nn.TransformerEncoder(layer, layers, enable_nested_tensor=False)
        self.out = nn.Linear(d, 1)

    def forward(self, x):
        z = self.enc(self.inp(x) + self.pos[:, :x.shape[1]])
        return self.out(z[:, -1])


@register
class Transformer(_Net):
    """Transformer: attention over the last bars, so any earlier bar can weigh on the prediction directly."""
    name, label, family = 'transformer', 'Transformer', 'deep'
    PARAMS = {'window': (32, 4, 256, 'int', 'bars it reads'), 'width': (32, 8, 256, 'int', 'model width (a multiple of heads)'),
              'heads': (4, 1, 8, 'int', 'attention heads'), 'layers': (2, 1, 6, 'int', 'encoder layers'), **TRAIN}

    @classmethod
    def check(cls, p):
        out = super().check(p)
        out['width'] = max(out['heads'], out['width'] // out['heads'] * out['heads'])
        return out

    def build(self, f):
        return _Trans(f, self.p['window'], self.p['width'], self.p['heads'], self.p['layers'], self.p['dropout'])


class _CNN(nn.Module):
    def __init__(self, f, ch, k, layers, drop):
        super().__init__()
        mods, c = [], f
        for _ in range(layers):
            mods += [nn.Conv1d(c, ch, k, padding=k // 2), nn.ReLU(), nn.Dropout(drop)]
            c = ch
        self.conv = nn.Sequential(*mods)
        self.out = nn.Linear(ch * 2, 1)

    def forward(self, x):
        z = self.conv(x.transpose(1, 2))
        return self.out(torch.cat([z.mean(-1), z[:, :, -1]], 1))


@register
class CNN(_Net):
    """1-D convolutional network: learns local patterns in the last bars (a raw price window works too)."""
    name, label, family = 'cnn', 'Convolutional network (CNN)', 'deep'
    PARAMS = {'window': (32, 4, 256, 'int', 'bars it reads'), 'channels': (32, 4, 256, 'int', 'filters per layer'),
              'kernel': (5, 2, 15, 'int', 'bars each filter sees'), 'layers': (2, 1, 5, 'int', 'convolution layers'), **TRAIN}

    def build(self, f):
        return _CNN(f, self.p['channels'], self.p['kernel'], self.p['layers'], self.p['dropout'])


class _Enc(nn.Module):
    def __init__(self, f, ch, emb):
        super().__init__()
        self.conv = nn.Sequential(nn.Conv1d(f, ch, 5, padding=2), nn.ReLU(), nn.Conv1d(ch, ch, 5, padding=2), nn.ReLU())
        self.emb = nn.Linear(ch, emb)
        self.proj = nn.Sequential(nn.ReLU(), nn.Linear(emb, emb))

    def forward(self, x, project=False):
        e = self.emb(self.conv(x.transpose(1, 2)).mean(-1))
        return self.proj(e) if project else e


def _augment(x, g):
    """Two views of a window: random scaling, jitter and a time shift (crop and pad)."""
    s = 1 + 0.1 * torch.randn(x.shape[0], 1, x.shape[2], generator=g)
    v = x * s + 0.05 * torch.randn(x.shape, generator=g)
    k = int(torch.randint(0, max(1, x.shape[1] // 8), (1,), generator=g))
    if k:
        v = torch.cat([v[:, :1].expand(-1, k, -1), v[:, :-k]], 1)
    return v


@register
class SimCLR(Base):
    """SimCLR shapes: learns to recognise the shape of the last bars without labels (contrastive), then a logistic head on the shapes."""
    name, label, family = 'simclr', 'Shape embeddings (SimCLR)', 'selfsup'
    sequence = True
    PARAMS = {'window': (32, 8, 256, 'int', 'bars in a shape'), 'embedding': (16, 2, 128, 'int', 'size of the shape code'),
              'channels': (32, 4, 128, 'int', 'filters of the encoder'), 'epochs': (10, 1, 300, 'int', 'contrastive passes'),
              'temperature': (0.2, 0.01, 2.0, 'float', 'contrastive temperature'), 'learning_rate': (0.002, 0.00001, 0.1, 'float', 'step size (Adam)'),
              'batch': (256, 32, 2048, 'int', 'windows per step')}

    def _emb(self, X):
        self.enc.eval()
        with torch.no_grad():
            return np.concatenate([self.enc(X[a:a + 4096]).numpy() for a in range(0, len(X), 4096)]).astype(float) if len(X) else np.zeros((0, self.p['embedding']))

    def fit(self, W, y, Wv, yv, report, stop):
        torch.manual_seed(self.seed)
        g = torch.Generator().manual_seed(self.seed)
        rng = np.random.default_rng(self.seed)
        self.sc = Scaler(W[:, -1, :].astype(float))
        self.f = W.shape[-1]
        self.enc = _Enc(self.f, self.p['channels'], self.p['embedding'])
        X = _scaled(self.sc, W)
        Xv = _scaled(self.sc, Wv) if Wv is not None else None
        opt = torch.optim.Adam(self.enc.parameters(), lr=self.p['learning_rate'])
        bs, tau = self.p['batch'], self.p['temperature']
        sample = rng.choice(len(X), min(len(X), 20000), replace=False)
        for ep in range(1, self.p['epochs'] + 1):
            if stop():
                break
            self.enc.train()
            order = torch.from_numpy(rng.permutation(sample))
            tot, nb = 0.0, 0
            for a in range(0, len(order) - 1, bs):
                b = X[order[a:a + bs]]
                if len(b) < 4:
                    continue
                z1 = nn.functional.normalize(self.enc(_augment(b, g), True), dim=1)
                z2 = nn.functional.normalize(self.enc(_augment(b, g), True), dim=1)
                z = torch.cat([z1, z2]); n = len(b)
                sim = z @ z.T / tau
                sim.fill_diagonal_(-1e9)
                target = torch.cat([torch.arange(n, 2 * n), torch.arange(0, n)])
                loss = nn.functional.cross_entropy(sim, target)
                opt.zero_grad(); loss.backward(); opt.step()
                tot += float(loss.detach()); nb += 1
            # how useful the shapes are so far: a logistic head on them
            self._head(X, y)
            r = {f'train_{k}': v for k, v in metrics.scores(y, self.head.predict(self._emb(X))).items()}
            r['train_contrastive'] = tot / max(nb, 1)
            if Xv is not None:
                r.update({f'valid_{k}': v for k, v in metrics.scores(yv, self.head.predict(self._emb(Xv))).items()})
            report(ep, r)
        if not hasattr(self, 'head'):
            self._head(X, y)
        return self

    def _head(self, X, y):
        self.head = Logistic(Logistic.check({'iterations': 200}), self.seed).fit(self._emb(X), y, None, None, lambda *a: None, lambda: False)

    def predict(self, W):
        p = np.full(len(W), np.nan)
        ok = _ok(W)
        if ok.any():
            p[ok] = self.head.predict(self._emb(_scaled(self.sc, W[ok])))
        return p

    def state(self):
        return {'f': self.f, 'scaler': self.sc.state(), 'enc': _to_state(self.enc), 'head': self.head.state()}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.f, m.sc = int(st['f']), Scaler(state=st['scaler'])
        m.enc = _from_state(_Enc(m.f, params['channels'], params['embedding']), st['enc']).eval()
        m.head = Logistic.load(Logistic.check({'iterations': 200}), st['head'])
        return m
