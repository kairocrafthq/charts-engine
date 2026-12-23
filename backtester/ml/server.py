"""ML service of the User Engine (its own image: the backtester's code + the ML libraries; compose profile `ml`).

It answers every backtester route (/screen, /backtest, /optimize, /paper, /validate: the engine sends here the
requests whose strategy or screen uses a trained model) and:

GET  /ml/catalog                         -> model types, their families and parameters
POST /ml/train   {uid, id, model, source}  -> a training job (queued; one runs at a time)
POST /ml/job     {uid, job, since}         -> status, progress, events since the cursor (the live training view)
POST /ml/stop    {uid, job}
POST /ml/models  {uid}                     -> trained models with their out-of-sample summary
POST /ml/model   {uid, id}                 -> one model's definition, summary and training events
POST /ml/delete  {uid, id}

Like the backtester, every POST needs the engine's licence JWT (licence_gate).
"""
import json
import os
import threading
import traceback
from http.server import ThreadingHTTPServer

import licence_gate
import server as bts
from bt import market, spec as btspec

from . import jobs, models, operand, spec, store


def handle(path, body):
    if not path.startswith('/ml/'):
        operand.use_user(spec.ident(body['uid'], 'user') if body.get('uid') else None)
        return bts.handle(path, body)
    uid = spec.ident(body.get('uid'), 'user')
    if path == '/ml/train':
        mid = spec.ident(body.get('id'), 'model id')
        defn = spec.model_def(body.get('model'))
        j = jobs.submit(uid, mid, defn, bts._source(body.get('source')))
        return j.view()
    if path == '/ml/job':
        j = jobs.get(uid, str(body.get('job') or ''))
        if not j:
            raise btspec.SpecError('no such training job')
        return j.view(max(0, int(body.get('since') or 0)))
    if path == '/ml/stop':
        j = jobs.stop(uid, str(body.get('job') or ''))
        return j.view(len(j.events)) if j else {'status': 'gone'}
    if path == '/ml/models':
        running = {j.mid: j.view(len(j.events)) for j in jobs.of_user(uid) if j.status in ('queued', 'running')}
        return {'models': store.listing(uid), 'jobs': running}
    if path == '/ml/model':
        mid = spec.ident(body.get('id'), 'model id')
        m = store._read(uid, mid)
        if not m:
            raise btspec.SpecError('no such model (not trained yet)')
        return {'id': mid, 'defn': m['defn'], 'summary': m['summary'], 'events': store.events(uid, mid)}
    if path == '/ml/delete':
        store.delete(uid, spec.ident(body.get('id'), 'model id'))
        return {'ok': True}
    return None


class Handler(bts.Handler):
    def do_GET(self):
        if self.path == '/ml/catalog':
            return self._send(200, {'types': models.catalog()})
        return super().do_GET()

    def do_POST(self):
        try:
            why = licence_gate.check(self.headers.get('X-Licence') or '')
            if why:
                return self._send(403, {'error': why})
            n = int(self.headers.get('Content-Length') or 0)
            if n > 2_000_000:
                return self._send(413, {'error': 'Request too large'})
            body = json.loads(self.rfile.read(n) or b'{}')
            if self.path.startswith('/ml/'):
                res = handle(self.path, body)        # quick: training runs in the worker
            else:
                with bts._compute:
                    res = handle(self.path, body)
            if res is None:
                return self._send(404, {'error': 'Not found'})
            self._send(200, res)
        except (btspec.SpecError, ValueError) as e:
            self._send(400, {'error': str(e)})
        except market.CHError as e:
            self._send(502, {'error': f'Data error: {e}'})
        except Exception as e:
            traceback.print_exc()
            self._send(500, {'error': f'{type(e).__name__}: {e}'})


def main():
    host, port = os.environ.get('HOST', '0.0.0.0'), int(os.environ.get('PORT', 8091))
    operand.install()
    threading.Thread(target=jobs.worker, args=(bts._compute,), daemon=True).start()
    print(f'ml on {host}:{port}', flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == '__main__':
    main()
