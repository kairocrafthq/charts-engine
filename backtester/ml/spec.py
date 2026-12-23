"""Validation of a model definition (from the app, through the engine).

    {name, tf (app timeframe), symbols [...], features [operand, ...] (bt/spec.py operands),
     target {kind: 'up' | 'down', horizon: bars, threshold: fraction (0.01 = 1 %)},
     model {type, params {...}}, train {start, end (epoch s), folds}, seed}

Nothing here runs code: operands are the screener's (known indicators, bounded numbers), model types and their
parameters come from the registry with ranges.
"""
import re

from bt import spec as bts

from . import models

MAX_FEATURES = 40
MAX_SYMBOLS = 20
MAX_HORIZON = 500
ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
TARGETS = ('up', 'down')


def ident(v, what):
    if not isinstance(v, str) or not ID_RE.match(v):
        raise bts.SpecError(f'{what}: letters, digits, _ and - only (1 to 64)')
    return v


def model_def(d):
    if not isinstance(d, dict):
        raise bts.SpecError('model must be an object')
    tfe = bts.tf(d.get('tf'), 'model timeframe')
    syms = bts.symbols(d.get('symbols') or [], MAX_SYMBOLS)
    if not syms:
        raise bts.SpecError('choose at least one symbol to train on')
    feats = d.get('features')
    if not isinstance(feats, list) or not 1 <= len(feats) <= MAX_FEATURES:
        raise bts.SpecError(f'features: 1 to {MAX_FEATURES} operands')
    fs = []
    for o in feats:
        e = bts.operand(o, tfe)
        if 'const' in e:
            raise bts.SpecError('a constant is not a feature')
        if e not in fs:
            fs.append(e)
    t = d.get('target') or {}
    if t.get('kind') not in TARGETS:
        raise bts.SpecError(f'target: one of {", ".join(TARGETS)}')
    target = {'kind': t['kind'], 'horizon': int(bts._num(t.get('horizon', 12), 'horizon', 1, MAX_HORIZON)),
              'threshold': float(bts._num(t.get('threshold', 0.0), 'threshold', 0, 1))}
    m = d.get('model') or {}
    typ = models.get(m.get('type'))
    if typ is None:
        raise bts.SpecError(f'model type: one of {", ".join(models.names())}')
    params = typ.check(m.get('params') or {})
    tr = d.get('train') or {}
    a = int(bts._num(tr.get('start'), 'training start', 1, 4_102_444_800))
    b = int(bts._num(tr.get('end'), 'training end', 1, 4_102_444_800))
    if b <= a:
        raise bts.SpecError('training: the end must be after the start')
    folds = int(bts._num(tr.get('folds', 5), 'folds', 2, 20))
    seed = int(bts._num(d.get('seed', 1), 'seed', 0, 2**31 - 1))
    return {'name': str(d.get('name') or 'Model')[:80], 'tf': tfe, 'symbols': syms, 'features': fs, 'target': target,
            'model': {'type': typ.name, 'params': params}, 'train': {'start': a, 'end': b, 'folds': folds}, 'seed': seed}
