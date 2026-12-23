"""ML service (ml/): walk-forward folds, model types, the dataset's alignment, jobs and storage. Run in the backtester
image (numpy / numba):
  docker run --rm --network none -v $PWD:/b -w /b --entrypoint python charting-engine-backtester -m unittest tests.test_ml
"""
import json
import tempfile
import threading
import unittest

import numpy as np

from backtestengine import data
from bt import spec as bts
from ml import dataset, folds, jobs, metrics, models, spec, store, train

H = 3_600_000


def candles(n=4000, seed=3, sym='AAAUSDT'):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    o = np.r_[c[0], c[:-1]]
    ts = (1_700_000_000_000 // H * H) + np.arange(n, dtype=np.int64) * H
    return data.Candles(sym, '1h', ts, o, np.maximum(o, c) * 1.001, np.minimum(o, c) * 0.999, c, np.full(n, 10.0))


def provider(**syms):
    def load(symbol, tf):
        return syms.get(symbol) or data.empty(symbol, tf)
    return load


def defn(**kw):
    d = {'name': 'm', 'tf': '1h', 'symbols': ['AAAUSDT'], 'features': [{'ind': 'rsi', 'p': [14]}, {'px': 'close', 'sh': 1}],
         'target': {'kind': 'up', 'horizon': 6, 'threshold': 0.0}, 'model': {'type': 'logistic', 'params': {'iterations': 50}},
         'train': {'start': 1_700_000_000, 'end': 1_700_000_000 + 4000 * 3600, 'folds': 3}}
    d.update(kw)
    return spec.model_def(d)


def planted(n=6000, f=5, seed=1, signal=True):
    rng = np.random.default_rng(seed)
    X = rng.normal(size=(n, f))
    y = ((X[:, 0] + 0.7 * X[:, 1] * (X[:, 2] > 0) + 0.5 * rng.normal(size=n)) > 0) if signal else rng.random(n) > 0.5
    ts = np.arange(n, dtype=np.int64) * H
    return dataset.Dataset(X, y.astype(float), rng.normal(size=n), ts, np.zeros(n, int), ['A'], [f'f{i}' for i in range(f)])


def regimes(n=6000, L=32, seed=2, signal=True):
    """Windows of a two-state Markov series (states persist): the target is the state at the window's end."""
    rng = np.random.default_rng(seed)
    st = np.zeros(n + L, int)
    for t in range(1, n + L):
        st[t] = st[t - 1] if rng.random() < 0.97 else 1 - st[t - 1]
    x = np.column_stack([rng.normal(np.where(st == 1, 0.8, -0.8), 1.0), rng.normal(size=n + L)])
    W = np.lib.stride_tricks.sliding_window_view(x, L, axis=0).transpose(0, 2, 1)[:n].astype(np.float32)
    y = st[L - 1:L - 1 + n].astype(float)
    if not signal:
        y = rng.permutation(y)
    ts = np.arange(n, dtype=np.int64) * H
    return dataset.Dataset(W[:, -1, :].astype(float), y, rng.normal(size=n), ts, np.zeros(n, int), ['A'], ['f0', 'f1'], np.ascontiguousarray(W))


SEQ = {'hmm': {'window': 32, 'iterations': 15}, 'hmm_gbm': {'window': 32, 'iterations': 10, 'trees': 40, 'min_leaf': 20},
       'dtw_gbm': {'window': 32, 'shapes': 4, 'trees': 40, 'min_leaf': 20},
       # PyTorch (the ML image; skipped where it is not installed)
       'lstm': {'window': 32, 'hidden': 16, 'epochs': 4}, 'transformer': {'window': 32, 'width': 16, 'heads': 2, 'layers': 1, 'epochs': 4},
       'cnn': {'window': 32, 'channels': 16, 'epochs': 4}, 'hmm_lstm': {'window': 32, 'hidden': 16, 'epochs': 4, 'hmm_iterations': 5}, 'simclr': {'window': 32, 'epochs': 3, 'channels': 16}}


def market(n=5000, seed=4, signal=True):
    """One symbol's bars where the next move follows the sign of feature 0 (an agent can earn it after costs)."""
    rng = np.random.default_rng(seed)
    X = rng.normal(size=(n, 3))
    ret = 0.004 * np.sign(X[:, 0]) * (1 if signal else 0) + 0.004 * rng.normal(size=n)
    ts = np.arange(n, dtype=np.int64) * H
    return dataset.Dataset(X, (ret > 0).astype(float), ret, ts, np.zeros(n, int), ['A'], ['f0', 'f1', 'f2'])


class TestFolds(unittest.TestCase):
    def test_walk_forward_purge(self):
        ts = np.repeat(np.arange(1000, dtype=np.int64) * H, 3)      # 3 symbols share each bar
        sp = folds.walk_forward(ts, 4, 6 * H)
        self.assertEqual(len(sp), 4)
        prev = -1
        for tr, te, (a, b) in sp:
            self.assertLess(ts[tr].max(), a - 6 * H + 1)            # the purge: no label reaches the test block
            self.assertEqual(ts[te].min(), a)
            self.assertGreater(a, prev)
            self.assertNotEqual(ts[te[0] - 1], ts[te[0]])            # a block never splits one bar's rows
            prev = b


class TestModels(unittest.TestCase):
    def fit(self, name, ds, params=None):
        d = {'tf': '1h', 'target': {'horizon': 1}, 'train': {'folds': 3}, 'seed': 7,
             'model': {'type': name, 'params': models.get(name).check(params or {})}}
        ev = []
        m, summary = train.train(d, ds, ev.append)
        return m, summary, ev

    def test_every_type_finds_a_planted_signal_and_not_noise(self):
        small = {'gbm': {'trees': 60, 'min_leaf': 20}, 'knn': {'k': 50, 'pool': 3000}, 'logistic': {'iterations': 200}, 'tree': {},
                 'gmm_gbm': {'trees': 60, 'min_leaf': 20}}
        for name in [n for n in models.names() if not getattr(models.get(n), 'sequence', False) and not getattr(models.get(n), 'context', False)]:
            with self.subTest(name):
                _, s, ev = self.fit(name, planted(), small.get(name))
                self.assertGreater(s['oos']['auc'], 0.75, name)
                self.assertTrue(any(e['t'] == 'iter' and e['fold'] == 1 and 'valid_auc' in e for e in ev))
                self.assertTrue(any(e['t'] == 'iter' and e['fold'] == 'final' for e in ev))
                rep = next(e for e in ev if e['t'] == 'report')
                self.assertEqual(rep['importance'][0]['name'], 'f0')
                _, s, _ = self.fit(name, planted(signal=False), small.get(name))
                self.assertLess(abs(s['oos']['auc'] - 0.5), 0.06, name)

    def test_sequence_types_read_the_regime_and_not_noise(self):
        for name, p in SEQ.items():
            if models.get(name) is None:
                continue
            with self.subTest(name):
                _, s, ev = self.fit(name, regimes(), p)
                self.assertGreater(s['oos']['auc'], 0.75, name)
                self.assertTrue(any(e['t'] == 'iter' and e['fold'] == 'final' for e in ev))
                _, s, _ = self.fit(name, regimes(signal=False), p)
                self.assertLess(abs(s['oos']['auc'] - 0.5), 0.06, name)

    def test_return_regression_ranks_by_the_size_of_the_move(self):
        m, s, ev = self.fit('gbm_return', market(), {'trees': 60, 'min_leaf': 50})
        self.assertGreater(s['oos']['auc'], 0.7)
        ds = market(400, seed=9)
        p = m.predict(ds.X)
        self.assertTrue(((p > 0) & (p < 1)).all())
        self.assertGreater(np.mean((p > 0.5) == (ds.X[:, 0] > 0)), 0.8)
        _, s, _ = self.fit('gbm_return', market(signal=False), {'trees': 60, 'min_leaf': 50})
        self.assertLess(abs(s['oos']['auc'] - 0.5), 0.05)

    def test_map_elites_finds_the_rule_and_fills_its_grid(self):
        ev = []
        d = {'tf': '1h', 'target': {'horizon': 1}, 'train': {'folds': 3}, 'seed': 7,
             'model': {'type': 'map_elites', 'params': models.get('map_elites').check({'generations': 40})}}
        m, s = train.train(d, market(), ev.append)
        self.assertGreater(s['oos']['auc'], 0.65)
        rep = next(e for e in ev if e['t'] == 'report')
        g = rep['grid']
        self.assertGreater(len(g['cells']), 5)
        best = max(g['cells'], key=lambda c: c['fitness'])
        self.assertIn('f0', [c['f'] for c in best['rule']])          # the planted feature
        self.assertGreater(best['fitness'], 0)
        p = m.predict(market(400, seed=9).X)
        self.assertTrue(((p >= 0) & (p <= 1)).all())
        m2, s2 = train.train(d, market(signal=False), [].append)
        self.assertLess(s2['oos']['auc'], 0.56)

    def test_agents_learn_to_earn_after_costs(self):
        for name, p in {'ppo': {'iterations': 25, 'episodes': 16, 'episode': 64}, 'dqn': {'iterations': 25, 'episodes': 16, 'episode': 64}}.items():
            if models.get(name) is None:
                continue
            with self.subTest(name):
                m, s, ev = self.fit(name, market(), p)
                self.assertGreater(s['oos']['auc'], 0.7, name)
                last = [e for e in ev if e['t'] == 'iter' and e['fold'] == 3][-1]
                self.assertGreater(last['valid_reward'], 0.05, name)        # % per bar after the fee
                # as an operand: one series, bar after bar
                ds = market(400, seed=9)
                p1 = m.predict(ds.X)
                self.assertTrue(((p1 >= 0) & (p1 <= 1)).all())
                self.assertGreater(np.mean((p1 > 0.5) == (ds.X[:, 0] > 0)), 0.8)
                _, s, ev = self.fit(name, market(signal=False), p)
                last = [e for e in ev if e['t'] == 'iter' and e['fold'] == 3][-1]
                self.assertLess(last['valid_reward'], 0.05, name)            # nothing to earn: no profit out of sample

    def test_hmm_regime_is_causal(self):
        """The filtered regime of a window does not change when later bars change (no smoothing at prediction)."""
        ds = regimes(3000)
        m, _, _ = self.fit('hmm', ds, SEQ['hmm'])
        full = np.vstack([ds.W[0], ds.W[1:40, -1]])             # one series, then predict windows ending at each bar
        win = dataset.windows(full, 32)
        p1 = m.predict(win)
        full2 = full.copy(); full2[-5:] += 50                   # change the last 5 bars only
        p2 = m.predict(dataset.windows(full2, 32))
        np.testing.assert_allclose(p1[:-5], p2[:-5])

    def test_seeded_and_saved(self):
        ds = planted(3000)
        a, _, _ = self.fit('gbm', ds, {'trees': 30, 'min_leaf': 20})
        b, _, _ = self.fit('gbm', ds, {'trees': 30, 'min_leaf': 20})
        np.testing.assert_array_equal(a.predict(ds.X), b.predict(ds.X))
        rs = regimes(2000)
        for name in models.names():
            seq = getattr(models.get(name), 'sequence', False)
            d = rs if seq else ds
            X = d.W if seq else d.X
            small = {'gbm': {'trees': 10}, 'gmm_gbm': {'trees': 10}, 'gbm_return': {'trees': 10}, 'map_elites': {'generations': 3}, 'ppo': {'iterations': 3, 'episodes': 8, 'episode': 32}, 'dqn': {'iterations': 3, 'episodes': 8, 'episode': 32, 'updates': 8}}
            m, _, _ = self.fit(name, d, SEQ.get(name) or small.get(name))
            back = models.get(name).load(m.p, json.loads(json.dumps(m.state())))
            np.testing.assert_allclose(back.predict(X[:300]), m.predict(X[:300]), rtol=1e-5, atol=1e-6)
            Xn = X[:5].copy(); Xn[2, ..., 1] = np.nan
            self.assertTrue(np.isnan(m.predict(Xn)[2]), name)          # a missing feature: no probability


class TestDataset(unittest.TestCase):
    def test_target_and_alignment(self):
        c = candles()
        data.use(provider(AAAUSDT=c))
        d = defn()
        ds = dataset.build(d, d['train']['start'] * 1000, d['train']['end'] * 1000)
        self.assertGreater(len(ds), 3000)
        i = int(np.searchsorted(c.ts, ds.ts[100]))
        self.assertAlmostEqual(ds.ret[100], c.close[i + 6] / c.open[i + 1] - 1)
        self.assertAlmostEqual(ds.X[100, 1], c.close[i - 1])                 # close[1]: the bar before
        self.assertEqual(ds.y[100], float(ds.ret[100] > 0))
        self.assertLess(ds.ts[-1], c.ts[-6])                                  # the last bars have no target
        self.assertEqual(ds.names, ['rsi(14)', 'close [1]'])

    def test_no_look_ahead(self):
        """On a random walk the features know nothing about the next bars: out of sample ~0.5."""
        data.use(provider(AAAUSDT=candles(6000)))
        d = defn(train={'start': 1_700_000_000, 'end': 1_700_000_000 + 6000 * 3600, 'folds': 4},
                 model={'type': 'gbm', 'params': {'trees': 40, 'min_leaf': 50}},
                 features=[{'ind': 'rsi', 'p': [14]}, {'ind': 'ema', 'p': [20]}, {'px': 'close'}, {'px': 'open'}])
        ds = dataset.build(d, d['train']['start'] * 1000, d['train']['end'] * 1000)
        _, s = train.train(d, ds, lambda e: None)
        self.assertLess(abs(s['oos']['auc'] - 0.5), 0.05)


class TestSpec(unittest.TestCase):
    def test_bad(self):
        for kw, has in [({'features': []}, 'features'), ({'model': {'type': 'nope'}}, 'model type'),
                        ({'target': {'kind': 'x'}}, 'target'), ({'features': [{'const': 3}]}, 'constant'),
                        ({'model': {'type': 'gbm', 'params': {'trees': 0}}}, 'trees')]:
            with self.assertRaises(bts.SpecError) as e:
                defn(**kw)
            self.assertIn(has, str(e.exception))
        with self.assertRaises(bts.SpecError):
            spec.ident('../x', 'user')


class TestJobs(unittest.TestCase):
    def test_job_trains_saves_and_lists(self):
        tmp = tempfile.mkdtemp()
        store.DIR = tmp
        c = candles()
        orig = jobs.market.window_provider
        jobs.market.window_provider = lambda src, a, b, tail=False: provider(AAAUSDT=c)
        try:
            j = jobs.submit('u1', 'm1', defn(), None)
            with self.assertRaises(ValueError):
                jobs.submit('u1', 'm1', defn(), None)                         # one training per model at a time
            jobs.run(j, threading.Lock())
            self.assertEqual(j.status, 'done', j.error)
            self.assertEqual(j.progress, 1.0)
            v = j.view(0)
            self.assertEqual(v['events'][0]['t'], 'log')
            self.assertTrue(any(e['t'] == 'report' for e in v['events']))
            self.assertEqual(j.view(v['next'])['events'], [])
            lst = store.listing('u1')
            self.assertEqual([m['id'] for m in lst], ['m1'])
            m, d = store.load('u1', 'm1')
            self.assertEqual(d['features'], defn()['features'])
            self.assertTrue(store.events('u1', 'm1'))
            self.assertIsNone(jobs.get('u2', j.id))                            # another user does not see it
            store.delete('u1', 'm1')
            self.assertEqual(store.listing('u1'), [])
        finally:
            jobs.market.window_provider = orig


if __name__ == '__main__':
    unittest.main()


class TestOperand(unittest.TestCase):
    def test_model_as_operand(self):
        from backtestengine import strategy
        from backtestengine.strategy import Frame
        from ml import operand
        self.assertEqual(bts.operand({'model': 'm1', 'sh': 2}), {'model': 'm1', 'sh': 2})
        with self.assertRaises(bts.SpecError):
            bts.operand({'model': '../x'})
        store.DIR = tempfile.mkdtemp()
        c = candles()
        data.use(provider(AAAUSDT=c))
        d = defn()
        ds = dataset.build(d, d['train']['start'] * 1000, d['train']['end'] * 1000)
        m, s = train.train(d, ds, lambda e: None)
        store.save('u1', 'm1', d, m, s, [])
        old = strategy.MODEL_SERIES
        try:
            strategy.MODEL_SERIES = None
            fr = Frame('AAAUSDT', '1h', int(c.ts[1000]), int(c.ts[1500]))
            with self.assertRaises(ValueError):
                fr.series({'model': 'm1', 'sh': 0})                         # not in the ML service
            operand.install()
            operand.use_user('u2')
            with self.assertRaises(ValueError):
                Frame('AAAUSDT', '1h', int(c.ts[1000]), int(c.ts[1500])).series({'model': 'm1', 'sh': 0})   # another user's
            operand.use_user('u1')
            fr = Frame('AAAUSDT', '1h', int(c.ts[1000]), int(c.ts[1500]))
            p = fr.series({'model': 'm1', 'sh': 0})
            self.assertEqual(len(p), len(fr.c))
            X = np.column_stack([fr.series(o) for o in d['features']])
            np.testing.assert_allclose(p, m.predict(X))
            self.assertTrue(((p[fr.first:] > 0) & (p[fr.first:] < 1)).all())
            p1 = fr.series({'model': 'm1', 'sh': 1})
            np.testing.assert_allclose(p1[fr.first:], p[fr.first - 1:-1])
            data.use(provider(AAAUSDT=candles()))
            c4 = data.Candles('AAAUSDT', '4h', c.ts[::4], c.open[::4], c.high[::4], c.low[::4], c.close[::4], c.volume[::4])
            data.use(lambda s, tf: c4 if tf == '4h' else c)
            with self.assertRaises(ValueError) as e:
                Frame('AAAUSDT', '4h', int(c4.ts[300]), int(c4.ts[400])).series({'model': 'm1', 'sh': 0})
            self.assertIn('1h', str(e.exception))
        finally:
            strategy.MODEL_SERIES = old
            operand.use_user(None)
