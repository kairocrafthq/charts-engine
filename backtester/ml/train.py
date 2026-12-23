"""Training: walk-forward out-of-sample scoring, then the final model on every labelled row.

train(defn, ds, emit, stop) -> (model, summary). emit(event) receives the training view's events:
    {'t': 'start', folds, rows, features, base_rate}
    {'t': 'iter', fold, step, train_loss, train_auc, train_acc, valid_loss, valid_auc, valid_acc}  (fold 'final': no valid)
    {'t': 'fold', fold, start, end, train_rows, test_rows, auc, loss, acc, base_rate}
    {'t': 'report', importance, confusion, histogram, calibration, lift, oos {auc, loss, acc, rows}}
"""
import time

import numpy as np

from backtestengine import data

from . import folds as F, metrics, models


class Stopped(Exception):
    pass


def _clean(d):
    return {k: (None if isinstance(v, float) and not np.isfinite(v) else v) for k, v in d.items()}


def train(defn, ds, emit, stop=lambda: False):
    typ = models.get(defn['model']['type'])
    params = defn['model']['params']
    X = ds.W if getattr(typ, 'sequence', False) else ds.X
    tf_ms = data.TF_MS[defn['tf']]
    ctxual = getattr(typ, 'context', False)     # reinforcement learning: the moves and the bars' order per symbol

    def ctx(tr, te=None):
        if not ctxual:
            return {}
        c = {'ctx': {'ret': ds.ret[tr], 'sym': ds.sym[tr], 'ts': ds.ts[tr], 'tf_ms': tf_ms}}
        if te is not None:
            c['ctx'].update(ret_v=ds.ret[te], sym_v=ds.sym[te], ts_v=ds.ts[te])
        return c

    def pred(m, rows):
        return (lambda Z: m.predict(Z, groups=ds.sym[rows])) if ctxual else m.predict
    purge = defn['target']['horizon'] * data.TF_MS[defn['tf']]
    splits = F.walk_forward(ds.ts, defn['train']['folds'], purge)
    if not splits:
        raise ValueError(f'not enough rows for walk-forward training ({len(ds):,}): a longer period or more symbols')
    emit({'t': 'start', 'folds': len(splits), 'rows': len(ds), 'features': ds.names, 'base_rate': float(ds.y.mean()),
          'type': typ.name, 'family': typ.family, 'params': params})
    oos_p, oos_i, last = [], [], None
    for k, (tr, te, (a, b)) in enumerate(splits, 1):
        if stop():
            raise Stopped()
        m = typ(params, seed=defn['seed'])
        m.fit(X[tr], ds.y[tr], X[te], ds.y[te],
              lambda step, r, k=k: emit(_clean({'t': 'iter', 'fold': k, 'step': step, **r})), stop, **ctx(tr, te))
        if stop():
            raise Stopped()
        p = pred(m, te)(X[te])
        s = metrics.scores(ds.y[te], p)
        emit(_clean({'t': 'fold', 'fold': k, 'start': a // 1000, 'end': b // 1000, 'train_rows': len(tr),
                     'test_rows': len(te), 'base_rate': float(ds.y[te].mean()), **s}))
        oos_p.append(p); oos_i.append(te); last = (m, te)
    p, i = np.concatenate(oos_p), np.concatenate(oos_i)
    y, ret = ds.y[i], ds.ret[i]
    m, te = last
    rep = {'t': 'report', 'oos': _clean({**metrics.scores(y, p), 'rows': len(i), 'base_rate': float(y.mean())}),
           'importance': metrics.permutation_importance(pred(m, te), X[te], ds.y[te], ds.names, seed=defn['seed']),
           'confusion': metrics.confusion(y, p), 'histogram': metrics.histogram(y, p),
           'calibration': metrics.calibration(y, p), 'lift': metrics.lift(ret, p)}
    if hasattr(m, 'gain'):
        g = np.asarray(m.gain, float)
        rep['gain'] = sorted(({'name': n, 'value': float(v / (g.sum() or 1))} for n, v in zip(ds.names, g)), key=lambda r: -r['value'])
    if hasattr(m, 'describe'):
        rep['grid'] = m.describe(ds.names)
    emit(rep)
    # the model to use: every labelled row
    final = typ(params, seed=defn['seed'])
    final.fit(X, ds.y, None, None, lambda step, r: emit(_clean({'t': 'iter', 'fold': 'final', 'step': step, **r})), stop, **ctx(np.arange(len(ds))))
    if stop():
        raise Stopped()
    summary = {'oos': rep['oos'], 'folds': len(splits), 'rows': len(ds), 'trained_until': int(ds.ts[-1] // 1000),
               'trained_at': int(time.time()), 'lift': rep['lift']}
    return final, summary
