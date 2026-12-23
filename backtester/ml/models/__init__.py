"""Model types. Each type module defines a class with:

    name, label, family            registry key, the editor's name, the group in the editor
    PARAMS = {key: (default, lo, hi, 'int' | 'float' | 'choice', help)}   (choice: lo = the options)
    __init__(params, seed)
    fit(X, y, Xv, yv, report, stop)   report(step, {train_*, valid_*}) per iteration (Xv None: final fit, no valid)
    predict(X) -> probabilities (NaN where a feature is NaN)
    state() -> JSON-able dict; classmethod load(params, state)

Every type is scored the same way (ml/train.py): walk-forward out-of-sample, permutation importance.
"""
import importlib
import math

from bt.spec import SpecError

_TYPES = {}


def register(cls):
    _TYPES[cls.name] = cls
    return cls


def get(name):
    _load()
    return _TYPES.get(name)


def names():
    _load()
    return list(_TYPES)


def window_of(defn):
    """The window (bars) a sequence model reads, or None."""
    c = get(defn['model']['type'])
    return int(defn['model']['params'].get('window', 32)) if c is not None and getattr(c, 'sequence', False) else None


def catalog():
    _load()
    return [{'name': c.name, 'label': c.label, 'family': c.family, 'help': c.__doc__.strip().split('\n')[0],
             'sequence': bool(getattr(c, 'sequence', False)),
             'params': [{'key': k, 'default': d, 'lo': lo, 'hi': hi, 'kind': kd, 'help': h}
                        for k, (d, lo, hi, kd, h) in c.PARAMS.items()]} for c in _TYPES.values()]


def check_params(cls, p):
    if not isinstance(p, dict):
        raise SpecError('model parameters must be an object')
    out = {}
    for k, (d, lo, hi, kd, _) in cls.PARAMS.items():
        v = p.get(k, d)
        if kd == 'choice':
            if v not in lo:
                raise SpecError(f'{k}: one of {", ".join(map(str, lo))}')
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
                raise SpecError(f'{k}: a number in [{lo}, {hi}]')
            v = int(v) if kd == 'int' else float(v)
        out[k] = v
    return out


class Base:
    PARAMS = {}

    @classmethod
    def check(cls, p):
        return check_params(cls, p)

    def __init__(self, params, seed=1):
        self.p, self.seed = params, seed


def _load():
    if not _TYPES:
        for m in ('linear', 'trees', 'knn', 'regime', 'search'):   # they register themselves
            importlib.import_module(f'{__name__}.{m}')
        try:   # PyTorch: in the ML image only
            for m in ('deep', 'rl'):
                importlib.import_module(f'{__name__}.{m}')
        except ImportError:
            pass
