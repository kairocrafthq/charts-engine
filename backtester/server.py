"""Backtester HTTP service (internal: only the backend calls it; no published port).

POST /screen    {source, tf, conds, columns, symbols?, regime?}            -> screener rows
POST /backtest  {source, strategy, symbols, start, end, size?}            -> trades and metrics per symbol
POST /paper     {source, strategy, symbols, state, start, size?}          -> paper-trading step
POST /optimize  {source, strategy (app), params [{path, values}], symbols, start, end, oos?, metric?} -> grid
GET  /meta                                                                -> indicators, fields, timeframes
GET  /health

The engine keeps module-level caches, so requests are computed one at a time (a lock); the host has few cores
and the screener / paper engine work in short bursts.
"""
import json
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bt import market, screen, spec, tester
import licence_gate

_compute = threading.Lock()
_sources = {}
MAX_SCREEN_SYMBOLS = 5000
MAX_BACKTEST_SECONDS = 240


def _source(cfg):
    if not isinstance(cfg, dict) or not cfg.get('url') or not cfg.get('cols'):
        raise spec.SpecError('source is required')
    s = market.Source(cfg)
    old = _sources.setdefault(s.key, s)
    # the caches stay with the source; its address (LAN / VPN: the engine sends the one that answers) and password follow
    old.url, old._auth = s.url, s._auth
    return old


def _time(v, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v < 4_102_444_800:
        raise spec.SpecError(f'{what}: invalid time')
    return int(v)


def _costs(c):
    """{fee, slip, stop_slip}: fractions per side, 0 .. 5%."""
    if not c:
        return None
    if not isinstance(c, dict):
        raise spec.SpecError('costs must be an object')
    out = {}
    for k in ('fee', 'slip', 'stop_slip'):
        if c.get(k) is None:
            continue
        v = c[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 0.05:
            raise spec.SpecError(f'{k}: 0 .. 5%')
        out[k] = float(v)
    if c.get('leverage') is not None:   # perpetual futures: isolated margin, liquidation
        v = c['leverage']
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 1 <= v <= 125:
            raise spec.SpecError('leverage: 1 .. 125')
        out['leverage'] = float(v)
    if c.get('funding') is not None:    # funding payments while a position is open (the source's funding rates)
        out['funding'] = bool(c['funding'])
    return out


def handle(path, body):
    if path == '/screen':
        src = _source(body.get('source'))
        tf = spec.tf(body.get('tf'))
        conds = spec.conds(body.get('conds') or [], tf_engine=tf)
        cols = spec.columns(body.get('columns') or [], tf)
        syms = spec.symbols(body.get('symbols'), MAX_SCREEN_SYMBOLS)
        return screen.run(src, tf, conds, cols, syms, regime=bool(body.get('regime', True)))
    if path == '/backtest':
        src = _source(body.get('source'))
        st = spec.strategy(body.get('strategy'))
        syms = spec.symbols(body.get('symbols') or [], int(body.get('max_symbols') or 50))
        if not syms:
            raise spec.SpecError('choose at least one symbol')
        a, b = _time(body.get('start'), 'start'), _time(body.get('end'), 'end')
        if b <= a:
            raise spec.SpecError('the end must be after the start')
        size = float(body.get('size') or 1000)
        return tester.backtest(src, st, syms, a, b, size, deadline=time.time() + MAX_BACKTEST_SECONDS,
                               costs=_costs(body.get('costs')))
    if path == '/optimize':
        src = _source(body.get('source'))
        app_st = body.get('strategy')
        spec.strategy(app_st)   # the base strategy must be valid
        params = body.get('params')
        if not isinstance(params, list) or not 1 <= len(params) <= 4:
            raise spec.SpecError('optimize 1 to 4 parameters')
        clean = []
        for p in params:
            path, values = (p or {}).get('path'), (p or {}).get('values')
            if not isinstance(path, list) or not path or not all(isinstance(k, (str, int)) and not isinstance(k, bool) for k in path):
                raise spec.SpecError('a parameter needs a path (keys and indexes into the strategy)')
            if not isinstance(values, list) or not 1 <= len(values) <= 100 or \
                    not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
                raise spec.SpecError('a parameter needs 1 to 100 numeric values')
            clean.append({'path': path, 'values': values})
        syms = spec.symbols(body.get('symbols') or [], int(body.get('max_symbols') or 10))
        if not syms:
            raise spec.SpecError('choose at least one symbol')
        a, b = _time(body.get('start'), 'start'), _time(body.get('end'), 'end')
        if b <= a:
            raise spec.SpecError('the end must be after the start')
        oos = body.get('oos', 0.3)
        if isinstance(oos, bool) or not isinstance(oos, (int, float)) or not 0 <= oos <= 0.8:
            raise spec.SpecError('out-of-sample share: 0 .. 80%')
        metric = body.get('metric') or 'net'
        if metric not in tester.METRICS:
            raise spec.SpecError(f'metric: one of {", ".join(tester.METRICS)}')
        try:
            return tester.optimize(src, app_st, clean, syms, a, b, float(body.get('size') or 1000), _costs(body.get('costs')),
                                   float(oos), metric, deadline=time.time() + MAX_BACKTEST_SECONDS, validate=spec.strategy)
        except ValueError as e:
            raise spec.SpecError(str(e)) from None
    if path == '/paper':
        src = _source(body.get('source'))
        st = spec.strategy(body.get('strategy'))
        syms = spec.symbols(body.get('symbols') or [], MAX_SCREEN_SYMBOLS)
        state = {}
        for k, v in (body.get('state') or {}).items():
            if isinstance(v, list) and len(v) == 2 and all(x is None or isinstance(x, (int, float)) for x in v):
                state[str(k)] = [None if x is None else int(x) for x in v]
        return {'symbols': tester.paper_step(src, st, syms, state, _time(body.get('start'), 'start'),
                                             float(body.get('size') or 1000), costs=_costs(body.get('costs')))}
    if path == '/validate':
        out = {}
        if 'strategy' in body:
            out['strategy'] = spec.strategy(body['strategy'])
        tfe = spec.tf(body['tf']) if 'tf' in body else None
        if 'conds' in body:
            out['conds'] = spec.conds(body['conds'], tf_engine=tfe)
        if 'columns' in body:
            out['columns'] = spec.columns(body['columns'], tfe)
        return out
    return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, status, obj):
        b = json.dumps(obj, separators=(',', ':')).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == '/health':
            return self._send(200, {'ok': True})
        if self.path == '/meta':
            return self._send(200, spec.meta())
        self._send(404, {'error': 'Not found'})

    def do_POST(self):
        try:
            why = licence_gate.check(self.headers.get('X-Licence') or '')
            if why:
                return self._send(403, {'error': why})
            n = int(self.headers.get('Content-Length') or 0)
            if n > 2_000_000:
                return self._send(413, {'error': 'Request too large'})
            body = json.loads(self.rfile.read(n) or b'{}')
            with _compute:
                res = handle(self.path, body)
            if res is None:
                return self._send(404, {'error': 'Not found'})
            self._send(200, res)
        except (spec.SpecError, ValueError) as e:
            self._send(400, {'error': str(e)})
        except market.CHError as e:
            self._send(502, {'error': f'Data error: {e}'})
        except Exception as e:
            traceback.print_exc()
            self._send(500, {'error': f'{type(e).__name__}: {e}'})


def main():
    host, port = os.environ.get('HOST', '0.0.0.0'), int(os.environ.get('PORT', 8090))
    print(f'backtester on {host}:{port}', flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == '__main__':
    main()
