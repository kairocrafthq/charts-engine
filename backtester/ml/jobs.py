"""Training jobs: one at a time per engine (a queue), each with its event log for the live training view."""
import itertools
import queue
import threading
import time
import traceback
from collections import OrderedDict

from bt import market
from backtestengine import data

from . import dataset, models, store, train

KEEP = 20            # finished jobs kept in memory (their events are also saved with the model)
_jobs = OrderedDict()
_q = queue.Queue()
_ids = itertools.count(1)
_lock = threading.Lock()
STEP_KEYS = ('trees', 'iterations', 'depth', 'k', 'epochs', 'episodes', 'generations')


class Job:
    def __init__(self, uid, mid, defn, src):
        self.id = f'j{next(_ids)}-{int(time.time())}'
        self.uid, self.mid, self.defn, self.src = uid, mid, defn, src
        self.status, self.error, self.summary = 'queued', None, None
        self.events, self.created, self.progress = [], time.time(), 0.0
        self.cancel = False
        p = defn['model']['params']
        self._steps = next((p[k] for k in STEP_KEYS if k in p), 1)
        self._folds = defn['train']['folds']

    def emit(self, e):
        if e['t'] == 'start':
            self._folds = e['folds']
        elif e['t'] == 'iter':
            k = self._folds if e['fold'] == 'final' else e['fold'] - 1
            self.progress = min(0.999, (k + min(1.0, e['step'] / max(self._steps, 1))) / (self._folds + 1))
        self.events.append(e)

    def view(self, since=0):
        return {'id': self.id, 'model': self.mid, 'status': self.status, 'progress': round(self.progress, 4),
                'error': self.error, 'summary': self.summary, 'events': self.events[since:], 'next': len(self.events),
                'queued': self.position()}

    def position(self):
        if self.status != 'queued':
            return 0
        return sum(1 for j in _jobs.values() if j.status == 'queued' and j.created <= self.created)


def submit(uid, mid, defn, src):
    with _lock:
        if any(j.uid == uid and j.mid == mid and j.status in ('queued', 'running') for j in _jobs.values()):
            raise ValueError('this model is training already')
        j = Job(uid, mid, defn, src)
        _jobs[j.id] = j
        while len(_jobs) > KEEP:
            old = next((k for k, v in _jobs.items() if v.status not in ('queued', 'running')), None)
            if old is None:
                break
            _jobs.pop(old)
    _q.put(j)
    return j


def get(uid, jid):
    j = _jobs.get(jid)
    return j if j and j.uid == uid else None


def of_user(uid):
    return [j for j in _jobs.values() if j.uid == uid]


def stop(uid, jid):
    j = get(uid, jid)
    if j:
        j.cancel = True
        if j.status == 'queued':
            j.status = 'stopped'
    return j


def run(job, compute_lock):
    if job.status != 'queued':
        return
    job.status = 'running'
    stop_ = lambda: job.cancel
    try:
        d = job.defn
        a_ms, b_ms = d['train']['start'] * 1000, d['train']['end'] * 1000
        with compute_lock:             # the backtester's caches are per process: build the set alone
            data.use(market.window_provider(job.src, a_ms, b_ms))
            ds = dataset.build(d, a_ms, b_ms, stop_, window=models.window_of(d))
        if ds is None:
            raise train.Stopped()
        job.emit({'t': 'log', 'msg': f'{len(ds):,} rows, {len(ds.names)} features'})
        model, summary = train.train(d, ds, job.emit, stop_)
        store.save(job.uid, job.mid, d, model, summary, job.events)
        job.summary, job.status, job.progress = summary, 'done', 1.0
    except train.Stopped:
        job.status = 'stopped'
    except (ValueError, market.CHError) as e:
        job.status, job.error = 'failed', str(e)
    except Exception as e:
        traceback.print_exc()
        job.status, job.error = 'failed', f'{type(e).__name__}: {e}'


def worker(compute_lock):
    while True:
        run(_q.get(), compute_lock)
