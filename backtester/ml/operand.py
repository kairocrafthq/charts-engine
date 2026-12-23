"""A trained model as an operand of strategies and screens: its probability on every bar of a Frame, from its
features computed on that Frame (the same values it was trained on)."""
import threading

import numpy as np

from backtestengine import strategy

from . import dataset, models, store

_ctx = threading.local()


def use_user(uid):
    """The user whose models the current request may read (the engine sends it; set per request)."""
    _ctx.uid = uid


def series(frame, mid):
    uid = getattr(_ctx, 'uid', None)
    got = store.load(uid, mid) if uid else None
    if got is None:
        raise ValueError(f'model {mid}: not trained yet on this engine (train it in the Machine Learning tab)')
    m, d = got
    if d['tf'] != frame.tf:
        raise ValueError(f'the model "{d["name"]}" is trained on {d["tf"]} bars: use it on {d["tf"]}')
    X = np.column_stack([np.asarray(frame.series(o), float) for o in d['features']])
    L = models.window_of(d)
    return m.predict(dataset.windows(X, L) if L else X)


def install():
    strategy.MODEL_SERIES = series
