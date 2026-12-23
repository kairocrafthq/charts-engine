"""Reinforcement learning (PyTorch, the ML image only): PPO and DQN agents that hold a long position or stay flat.

The environment is the training bars themselves, symbol by symbol in time order: on each bar the agent sees the
bar's features and whether it is in a position, chooses flat or long, and earns the move it holds (the target's
move, from the next open over the horizon: use a horizon of 1 for bar-by-bar trading) minus the fee and slippage of
every entry and exit. It so learns its entries and its exits (an exit policy). As an operand the agent's
probability of being long is computed bar after bar with its own previous decision, so "model > 0.5" is the agent's
position (use "model < 0.5" as the exit). Scored like every model on the walk-forward blocks it never saw.
"""
import numpy as np
import torch
from torch import nn

from .. import metrics
from . import Base, register
from .linear import Scaler

SCALE = 100.0          # rewards in percent: better-conditioned learning


def runs(sym, ts, tf_ms, min_len):
    """Index arrays of each symbol's runs of consecutive bars (rows in time order)."""
    out = []
    for s in np.unique(sym):
        idx = np.where(sym == s)[0]
        cut = np.where(np.diff(ts[idx]) != tf_ms)[0] + 1
        out += [r for r in np.split(idx, cut) if len(r) >= min_len]
    return out


def episodes(rs, B, T, rng):
    """(B, T) row indices: B random windows of T consecutive bars (runs weighted by length)."""
    w = np.array([len(r) - T + 1 for r in rs], float)
    pick = rng.choice(len(rs), B, p=w / w.sum())
    return np.stack([rs[k][o:o + T] for k, o in zip(pick, (rng.integers(0, len(rs[k]) - T + 1) for k in pick))])


class _Body(nn.Module):
    def __init__(self, f, h, outs):
        super().__init__()
        self.body = nn.Sequential(nn.Linear(f + 1, h), nn.Tanh(), nn.Linear(h, h), nn.Tanh())
        self.heads = nn.ModuleList([nn.Linear(h, o) for o in outs])

    def forward(self, x):
        z = self.body(x)
        return [hd(z) for hd in self.heads]


def _seq_prob(P0, P1, groups=None):
    """P(long) bar after bar, the previous decision chosen greedily: P0 / P1 = P(long) when flat / long before."""
    n = len(P0)
    out = np.full(n, np.nan)
    order = [np.arange(n)] if groups is None else [np.where(groups == g)[0] for g in np.unique(groups)]
    for idx in order:
        prev = 0
        for i in idx:
            p = P1[i] if prev else P0[i]
            if not np.isfinite(p):
                prev = 0
                continue
            out[i] = p
            prev = 1 if p > 0.5 else 0
    return out


class _Agent(Base):
    family = 'rl'
    context = True

    def _setup(self, X):
        torch.manual_seed(self.seed)
        self.rng = np.random.default_rng(self.seed)
        self.sc = Scaler(X)
        self.f = X.shape[1]
        return torch.from_numpy(np.nan_to_num(self.sc(X)).astype(np.float32))

    def _probs(self, X):
        """(P(long | flat before), P(long | long before)) for every row; NaN where a feature is missing."""
        ok = np.isfinite(X).all(1)
        P0 = np.full(len(X), np.nan); P1 = np.full(len(X), np.nan)
        if ok.any():
            Z = torch.from_numpy(self.sc(X[ok]).astype(np.float32))
            with torch.no_grad():
                for prev, P in ((0.0, P0), (1.0, P1)):
                    s = torch.cat([Z, torch.full((len(Z), 1), prev)], 1)
                    P[ok] = self._p_long(s).numpy()
        return P0, P1

    def predict(self, X, groups=None):
        return _seq_prob(*self._probs(X), groups)

    def _eval(self, X, ret, groups, y=None):
        """Per-bar reward (after costs, in %) of the greedy agent and the AUC of its P(long) against the target."""
        p = self.predict(X, groups)
        a = (p > 0.5).astype(float)
        fee = self.p['fee']
        cost = np.zeros(len(a))
        for g in np.unique(groups):
            idx = np.where(groups == g)[0]
            cost[idx] = np.abs(np.diff(np.r_[0.0, a[idx]])) * fee
        r = {'reward': float(np.mean(a * ret - cost) * SCALE), 'long': float(a.mean())}
        if y is not None:
            r['auc'] = metrics.auc(y, np.nan_to_num(p, nan=0.5))
        return r

    def _report(self, report, it, X, y, Xv, yv, ctx, extra):
        r = {f'train_{k}': v for k, v in self._eval(X, ctx['ret'], ctx['sym'], y).items()}
        r.update(extra)
        if Xv is not None and 'ret_v' in ctx:
            r.update({f'valid_{k}': v for k, v in self._eval(Xv, ctx['ret_v'], ctx['sym_v'], yv).items()})
        report(it, r)

    def state(self):
        return {'f': self.f, 'scaler': self.sc.state(), 'net': {k: v.detach().numpy().round(7).tolist() for k, v in self.net.state_dict().items()}}

    @classmethod
    def load(cls, params, st):
        m = cls(params)
        m.f, m.sc = int(st['f']), Scaler(state=st['scaler'])
        m.net = m._net()
        m.net.load_state_dict({k: torch.tensor(np.array(v, np.float32)) for k, v in st['net'].items()})
        m.net.eval()
        return m


COMMON = {'iterations': (60, 1, 2000, 'int', 'training rounds (each: new episodes, then updates)'),
          'hidden': (64, 8, 512, 'int', 'units per layer'),
          'learning_rate': (0.001, 0.00001, 0.05, 'float', 'step size (Adam)'),
          'gamma': (0.99, 0.0, 0.9999, 'float', 'how much later rewards count'),
          'episode': (128, 16, 2048, 'int', 'bars per episode'),
          'episodes': (32, 4, 512, 'int', 'episodes per round'),
          'fee': (0.0007, 0.0, 0.01, 'float', 'cost of each entry or exit (fee + slippage, fraction)')}


@register
class PPO(_Agent):
    """PPO agent: learns when to be long or flat from the reward after costs (policy gradient with a clipped update)."""
    name, label = 'ppo', 'PPO agent (reinforcement learning)'
    PARAMS = {**COMMON, 'clip': (0.2, 0.01, 0.5, 'float', 'how far one update may move the policy'),
              'entropy': (0.01, 0.0, 0.2, 'float', 'bonus for keeping options open (exploration)')}

    def _net(self):
        return _Body(self.f, self.p['hidden'], [2, 1])

    def _p_long(self, s):
        return torch.softmax(self.net(s)[0], -1)[:, 1]

    def fit(self, X, y, Xv, yv, report, stop, ctx):
        Z = self._setup(X)
        self.net = self._net()
        opt = torch.optim.Adam(self.net.parameters(), lr=self.p['learning_rate'])
        T, B, gam, lam, fee = self.p['episode'], self.p['episodes'], self.p['gamma'], 0.95, self.p['fee']
        rs = runs(ctx['sym'], ctx['ts'], ctx['tf_ms'], T + 1)
        if not rs:
            T = max(8, min(len(r) for r in runs(ctx['sym'], ctx['ts'], ctx['tf_ms'], 9)) - 1)
            rs = runs(ctx['sym'], ctx['ts'], ctx['tf_ms'], T + 1)
        ret = torch.from_numpy((ctx['ret'] * SCALE).astype(np.float32))
        every = max(1, self.p['iterations'] // 60)
        for it in range(1, self.p['iterations'] + 1):
            if stop():
                break
            idx = torch.from_numpy(episodes(rs, B, T, self.rng))
            S, A, LP, V, R = [], [], [], [], []
            prev = torch.zeros(B)
            with torch.no_grad():
                for t in range(T):
                    s = torch.cat([Z[idx[:, t]], prev[:, None]], 1)
                    logits, v = self.net(s)
                    dist = torch.distributions.Categorical(logits=logits)
                    a = dist.sample()
                    af = a.float()
                    r = af * ret[idx[:, t]] - SCALE * fee * (af - prev).abs()
                    S.append(s); A.append(a); LP.append(dist.log_prob(a)); V.append(v.squeeze(-1)); R.append(r)
                    prev = af
                V = torch.stack(V); R = torch.stack(R)
                adv = torch.zeros_like(R); last = torch.zeros(B)
                for t in range(T - 1, -1, -1):
                    nv = V[t + 1] if t + 1 < T else torch.zeros(B)
                    d = R[t] + gam * nv - V[t]
                    last = d + gam * lam * last
                    adv[t] = last
                rets = adv + V
            S, A, LP = torch.cat(S), torch.cat(A), torch.cat(LP)
            adv, rets = adv.reshape(-1), rets.reshape(-1)
            adv = (adv - adv.mean()) / (adv.std() + 1e-8)
            tot = 0.0
            for _ in range(4):
                perm = torch.from_numpy(self.rng.permutation(len(S)))
                for a0 in range(0, len(S), 1024):
                    b = perm[a0:a0 + 1024]
                    logits, v = self.net(S[b])
                    dist = torch.distributions.Categorical(logits=logits)
                    ratio = torch.exp(dist.log_prob(A[b]) - LP[b])
                    pl = -torch.min(ratio * adv[b], torch.clamp(ratio, 1 - self.p['clip'], 1 + self.p['clip']) * adv[b]).mean()
                    vl = ((v.squeeze(-1) - rets[b]) ** 2).mean()
                    loss = pl + 0.5 * vl - self.p['entropy'] * dist.entropy().mean()
                    opt.zero_grad(); loss.backward(); nn.utils.clip_grad_norm_(self.net.parameters(), 0.5); opt.step()
                    tot += float(loss.detach())
            if it % every == 0 or it == self.p['iterations']:
                self._report(report, it, X, y, Xv, yv, ctx, {'train_loss': tot / max(1, 4 * ((len(S) + 1023) // 1024)),
                                                              'train_episode_reward': float(R.sum(0).mean())})
        self.net.eval()
        return self


@register
class DQN(_Agent):
    """DQN agent: learns the value of being long or flat on each bar (Q-learning with replay and a target network)."""
    name, label = 'dqn', 'DQN agent (reinforcement learning)'
    PARAMS = {**COMMON, 'updates': (64, 1, 2000, 'int', 'gradient steps per round'),
              'epsilon': (0.05, 0.0, 1.0, 'float', 'random moves at the end of training (exploration decays to it)')}

    def _net(self):
        return _Body(self.f, self.p['hidden'], [2])

    def _p_long(self, s):
        q = self.net(s)[0]
        return torch.sigmoid(q[:, 1] - q[:, 0])

    def fit(self, X, y, Xv, yv, report, stop, ctx):
        Z = self._setup(X)
        self.net = self._net(); tgt = self._net(); tgt.load_state_dict(self.net.state_dict())
        opt = torch.optim.Adam(self.net.parameters(), lr=self.p['learning_rate'])
        T, B, gam, fee = self.p['episode'], self.p['episodes'], self.p['gamma'], self.p['fee']
        rs = runs(ctx['sym'], ctx['ts'], ctx['tf_ms'], T + 1)
        if not rs:
            T = max(8, min(len(r) for r in runs(ctx['sym'], ctx['ts'], ctx['tf_ms'], 9)) - 1)
            rs = runs(ctx['sym'], ctx['ts'], ctx['tf_ms'], T + 1)
        ret = torch.from_numpy((ctx['ret'] * SCALE).astype(np.float32))
        buf, cap = [], 200_000
        every = max(1, self.p['iterations'] // 60)
        for it in range(1, self.p['iterations'] + 1):
            if stop():
                break
            eps = max(self.p['epsilon'], 1.0 - (1.0 - self.p['epsilon']) * it / max(1, 0.6 * self.p['iterations']))
            idx = torch.from_numpy(episodes(rs, B, T, self.rng))
            prev = torch.zeros(B)
            with torch.no_grad():
                for t in range(T):
                    s = torch.cat([Z[idx[:, t]], prev[:, None]], 1)
                    greedy = self.net(s)[0].argmax(1).float()
                    rnd = torch.from_numpy((self.rng.random(B) < 0.5).astype(np.float32))
                    a = torch.where(torch.from_numpy(self.rng.random(B) < eps), rnd, greedy)
                    r = a * ret[idx[:, t]] - SCALE * fee * (a - prev).abs()
                    nxt = idx[:, t + 1] if t + 1 < T else idx[:, t]
                    s2 = torch.cat([Z[nxt], a[:, None]], 1)
                    done = torch.full((B,), 1.0 if t + 1 == T else 0.0)
                    buf.append((s, a.long(), r, s2, done))
                    prev = a
            if len(buf) * B > cap:
                buf = buf[-(cap // B):]
            S, A, R, S2, D = (torch.cat(x) for x in zip(*buf))
            tot = 0.0
            for _ in range(self.p['updates']):
                b = torch.from_numpy(self.rng.integers(0, len(S), 256))
                q = self.net(S[b])[0].gather(1, A[b][:, None]).squeeze(1)
                with torch.no_grad():
                    a2 = self.net(S2[b])[0].argmax(1, keepdim=True)          # double DQN
                    y2 = R[b] + gam * (1 - D[b]) * tgt(S2[b])[0].gather(1, a2).squeeze(1)
                loss = nn.functional.smooth_l1_loss(q, y2)
                opt.zero_grad(); loss.backward(); nn.utils.clip_grad_norm_(self.net.parameters(), 1.0); opt.step()
                tot += float(loss.detach())
            if it % 5 == 0:
                tgt.load_state_dict(self.net.state_dict())
            if it % every == 0 or it == self.p['iterations']:
                self._report(report, it, X, y, Xv, yv, ctx, {'train_loss': tot / self.p['updates'], 'train_epsilon': eps})
        self.net.eval()
        return self
