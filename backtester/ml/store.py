"""Trained models on the engine's volume: MODELS_DIR/<user>/<model id>/model.json (definition, state, summary) and
events.jsonl (the training view of the last training). A model's files go with it (delete)."""
import json
import os
import shutil

from . import models
from .spec import ident

DIR = os.environ.get('MODELS_DIR', '/data/models')
VERSION = 1


def _dir(uid, mid):
    return os.path.join(DIR, ident(uid, 'user'), ident(mid, 'model id'))


def save(uid, mid, defn, model, summary, events):
    d = _dir(uid, mid)
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, 'model.json.tmp')
    with open(tmp, 'w') as f:
        json.dump({'version': VERSION, 'id': mid, 'defn': defn, 'state': model.state(), 'summary': summary}, f, separators=(',', ':'))
    os.replace(tmp, os.path.join(d, 'model.json'))
    with open(os.path.join(d, 'events.jsonl'), 'w') as f:
        for e in events:
            f.write(json.dumps(e, separators=(',', ':')) + '\n')


def _read(uid, mid):
    p = os.path.join(_dir(uid, mid), 'model.json')
    try:
        with open(p) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


_cache = {}   # (uid, mid) -> (mtime, model, defn)


def load(uid, mid):
    """(model, defn) of a trained model, or None."""
    p = os.path.join(_dir(uid, mid), 'model.json')
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return None
    c = _cache.get((uid, mid))
    if c and c[0] == mt:
        return c[1], c[2]
    j = _read(uid, mid)
    if j is None:
        return None
    defn = j['defn']
    typ = models.get(defn['model']['type'])
    m = typ.load(defn['model']['params'], j['state'])
    if len(_cache) > 50:
        _cache.clear()
    _cache[(uid, mid)] = (mt, m, defn)
    return m, defn


def events(uid, mid):
    try:
        with open(os.path.join(_dir(uid, mid), 'events.jsonl')) as f:
            return [json.loads(x) for x in f if x.strip()]
    except FileNotFoundError:
        return []


def listing(uid):
    d = os.path.join(DIR, ident(uid, 'user'))
    out = []
    for mid in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        j = _read(uid, mid)
        if j:
            out.append({'id': mid, 'name': j['defn']['name'], 'type': j['defn']['model']['type'], 'tf': j['defn']['tf'],
                        'summary': j['summary']})
    return out


def delete(uid, mid):
    shutil.rmtree(_dir(uid, mid), ignore_errors=True)
    _cache.pop((uid, mid), None)
