"""Screener, strategy tester and the client of the backtester service.

The backtester (backtester/, its own container) runs the backtest engine: screens, backtests and paper-trading
steps. This module keeps the user-facing parts: the universe of a screen (all symbols of a data source, a
watchlist's symbols sent by the UI, or a list), plan limits, and the exchange's 24h statistics added to screener rows.
Saved screens and strategies live in the cloud (cloudrpc).

Screen spec (stored and sent by the UI):
    {source: 'BINANCE', tf: '1h', conds: [{a, op, b}], columns: [operand], universe: {type: 'all'} |
     {type: 'watchlist', id} | {type: 'symbols', symbols: [...]}, sort: {key, dir}}
    operand = {ind, p, f, tf, sh} | {px, tf, sh} | {const}; op = '<' | '>' | 'xup' | 'xdn' (crosses up / down)
"""
import json
import os
import threading
import time
import urllib.error
import urllib.request

from . import datasources, live, market, plans
from . import events
from .cloudrpc import user_fn

BT_URL = os.environ.get("BACKTESTER_URL", "http://127.0.0.1:8090").rstrip("/")
# the ML service (compose profile "ml"): it carries the backtester's code, so screens / backtests / paper steps whose
# conditions use a trained model ({"model": id}) go there, with the user whose models they may read
ML_URL = os.environ.get("ML_URL", "http://ml:8091").rstrip("/")
ML_ROUTES = ("/screen", "/backtest", "/optimize", "/paper")
ML_OFF = "Machine learning models run in the User Engine's ML service, which is not running (docker compose --profile ml up -d)"
MAX_NAME = 80


class BTError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def uses_model(o) -> bool:
    """Whether a strategy / screen / request names a trained model anywhere (operands nest in groups and exits)."""
    if isinstance(o, dict):
        return isinstance(o.get("model"), str) or any(uses_model(v) for v in o.values())
    if isinstance(o, list):
        return any(uses_model(v) for v in o)
    return False


def bt(path: str, body: dict | None = None, timeout: float = 120, uid: str | None = None, base: str | None = None) -> dict:
    url = base or BT_URL
    if base is None and path in ML_ROUTES and uses_model(body):
        if not uid:
            raise BTError(400, "A model needs the signed-in user")
        body, url = {**body, "uid": uid}, ML_URL
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json"}
    # the backtester checks the engine's licence on every call
    from . import licence
    headers["X-Licence"] = licence._tok.get("token") or ""
    req = urllib.request.Request(url + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or e.reason
        except Exception:
            msg = str(e.reason)
        raise BTError(400 if e.code == 400 else 502, msg) from None
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        if url == ML_URL:
            raise BTError(503, ML_OFF) from None
        raise BTError(503, f"The backtester is not reachable ({getattr(e, 'reason', e)})") from None


def source_cfg(src) -> dict:
    """What the backtester needs to read a data source (sent with each request; nothing is stored there)."""
    # url: the address that answers now (a source may have several: LAN, VPN)
    return {"prefix": src.prefix, "url": src.url, "user": src.cfg["user"], "password": src.cfg.get("password", ""),
            "db": src.db, "tables": src.tables, "cols": src.cols, "recent": src.cfg.get("recent") or "",
            "live": src.live, "flow": src.flow}


def _source(prefix: str | None):
    srcs = [s for s in datasources.sources() if s.tables]
    if not srcs:
        raise ValueError("No data source with ClickHouse tables")
    if not prefix:
        return srcs[0]
    s = next((x for x in srcs if x.prefix == prefix), None)
    if not s:
        raise ValueError(f"Unknown data source {prefix}")
    return s


_meta = {"at": 0.0, "v": None}


def meta() -> dict:
    if not _meta["v"] or time.time() - _meta["at"] > 600:
        _meta["v"], _meta["at"] = bt("/meta", timeout=10), time.time()
    srcs = [{"prefix": s.prefix, "name": s.cfg["name"], "recent": bool(s.cfg.get("recent"))}
            for s in datasources.sources() if s.tables]
    return {**_meta["v"], "sources": srcs}


# --------------------------------------------------------------------------- saved screens


@user_fn
def get_screen(uid: str, sid: str) -> dict | None:
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


def normalize_spec(spec: dict) -> dict:
    """Validated screen spec (the backtester checks conditions and columns)."""
    if not isinstance(spec, dict):
        raise ValueError("Invalid screen")
    src = _source(spec.get("source"))
    tf = spec.get("tf") or "1h"
    conds = spec.get("conds") or []
    cols = spec.get("columns") or []
    bt("/validate", {"tf": tf, "conds": conds, "columns": cols}, timeout=10)
    u = spec.get("universe") or {"type": "all"}
    if u.get("type") == "watchlist":
        u = {"type": "watchlist", "id": str(u.get("id") or ""),
             # the UI sends the list's symbols (the engine has no watchlists); never stored with a screen
             "symbols": [str(x)[:60] for x in (u.get("symbols") or [])][:2000]}
    elif u.get("type") == "category":
        if u.get("cat") not in live.CATEGORIES:
            raise ValueError("Unknown market")
        u = {"type": "category", "cat": u["cat"]}
    elif u.get("type") == "symbols":
        u = {"type": "symbols", "symbols": [str(x) for x in (u.get("symbols") or [])][:2000]}
    else:
        u = {"type": "all"}
    sort = spec.get("sort") if isinstance(spec.get("sort"), dict) else None
    return {"source": src.prefix, "tf": tf, "conds": conds, "columns": cols, "universe": u,
            "sort": {"key": str(sort.get("key", ""))[:40], "dir": 1 if sort.get("dir", 1) >= 0 else -1} if sort else None}


# --------------------------------------------------------------------------- saved strategies


@user_fn
def get_strategy(uid: str, sid: str) -> dict | None:
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


DEFAULT_PROPS = {"initial": 10000.0, "sizing": "fixed", "size": 1000.0, "fee": 0.05, "slip": 0.02, "stop_slip": 0.08,
                 "leverage": 1, "funding": True}


def normalize_props(p, size: float = 1000.0) -> dict:
    """Strategy properties: initial capital, order size (a fixed amount of the quote currency or a % of the
    equity), commission, slippage and the extra slippage of stop exits (% per side); perpetual futures: leverage
    (the order size is the position's value; isolated margin = value / leverage, liquidated at a loss of the
    margin) and funding payments (from the source's funding rates)."""
    p = p if isinstance(p, dict) else {}
    out = dict(DEFAULT_PROPS, size=size)
    try:
        if p.get("initial") is not None:
            out["initial"] = min(max(float(p["initial"]), 1.0), 1e12)
        if p.get("sizing") in ("fixed", "percent"):
            out["sizing"] = p["sizing"]
        if p.get("leverage") is not None:
            out["leverage"] = int(min(max(float(p["leverage"]), 1), 125))
        if p.get("funding") is not None:
            out["funding"] = bool(p["funding"])
        if p.get("size") is not None:
            # % of equity: the position's value, up to the leverage times the equity
            out["size"] = min(max(float(p["size"]), 0.01), 100.0 * out["leverage"] if out["sizing"] == "percent" else 1e12)
        for k in ("fee", "slip", "stop_slip"):
            if p.get(k) is not None:
                out[k] = min(max(float(p[k]), 0.0), 5.0)
    except (TypeError, ValueError):
        raise ValueError("Invalid strategy properties") from None
    return out


# --------------------------------------------------------------------------- running a screen

def universe_symbols(uid: str, src, u: dict) -> list[str] | None:
    """Engine symbol names of a universe (None = every symbol of the source)."""
    if not u or u.get("type") == "all":
        return None
    if u.get("type") == "category":
        # the source's symbols of one market (crypto, stocks, …) that have history: the engine reads ClickHouse
        names = [x["name"] for x in market.symbols() if x["source"] == src.prefix and x.get("history")
                 and x.get("cat", "crypto") == u["cat"]]
        if not names:
            raise ValueError(f"No {live.CATEGORIES[u['cat']]} symbol of {src.prefix} has ClickHouse history to screen")
        return names
    syms = u.get("symbols") or []   # a watchlist: the UI sends the list's symbols (the engine has no watchlists)
    out = []
    for k in syms:
        p, _, name = k.rpartition(":")
        if not p or p == src.prefix:
            out.append(name)
    return out


def run(uid: str, spec: dict, timeout: float = 120) -> dict:
    spec = normalize_spec(spec)
    src = _source(spec["source"])
    res = bt("/screen", {"source": source_cfg(src), "tf": spec["tf"], "conds": spec["conds"], "columns": spec["columns"],
                         "symbols": universe_symbols(uid, src, spec["universe"])}, timeout=timeout, uid=uid)
    tick = {}
    if src.live:
        try:
            tick = live.tickers(src.live)
        except Exception as e:  # the screen works without the exchange's 24h numbers
            events.log("screener.error", f"The screener could not load the tickers: {e}", level="warn")
    for r in res["rows"]:
        t = tick.get(r["symbol"])
        r["symbol"] = f"{src.prefix}:{r['symbol']}"
        if t:
            r["last"], r["chg24"], r["qvol24"] = t["last"], t["chgp"], t["qvol"]
    res["spec"] = spec
    return res


# --------------------------------------------------------------------------- strategy tester

def backtest(user, body: dict) -> dict:
    src = _source(body.get("source"))
    syms = [str(x).rpartition(":")[2] for x in (body.get("symbols") or [])]
    lim = plans.limits_of(user).get("backtest_symbols")
    if lim is not None and len(syms) > lim:
        raise plans.PlanLimit(f"Your {plans.plan_of(user)['name']} plan allows {lim} symbols per backtest run.")
    costs = None
    if isinstance(body.get("props"), dict):   # % per side -> fractions
        pr = normalize_props(body["props"])
        costs = {"fee": pr["fee"] / 100, "slip": pr["slip"] / 100, "stop_slip": pr["stop_slip"] / 100,
                 "leverage": pr["leverage"], "funding": pr["funding"]}
    res = bt("/backtest", {"source": source_cfg(src), "strategy": body.get("strategy"), "symbols": syms,
                           "start": body.get("start"), "end": body.get("end"), "size": body.get("size") or 1000,
                           "costs": costs, "max_symbols": max(len(syms), 1)}, timeout=300, uid=user.id)
    for s in res["symbols"]:
        s["symbol"] = f"{src.prefix}:{s['symbol']}"
    return res


MAX_OPTIMIZE_SYMBOLS = 10


def optimize(user, body: dict) -> dict:
    """Parameter optimization (backtester /optimize): a grid of values for up to 4 numbers of the strategy, in-sample
    / out-of-sample. Symbols: the plan's backtest limit, at most MAX_OPTIMIZE_SYMBOLS."""
    src = _source(body.get("source"))
    syms = [str(x).rpartition(":")[2] for x in (body.get("symbols") or [])]
    lim = plans.limits_of(user).get("backtest_symbols")
    cap = min(MAX_OPTIMIZE_SYMBOLS, lim) if lim is not None else MAX_OPTIMIZE_SYMBOLS
    if len(syms) > cap:
        raise plans.PlanLimit(f"An optimization runs on at most {cap} symbols.") if lim is not None and lim < MAX_OPTIMIZE_SYMBOLS \
            else ValueError(f"An optimization runs on at most {cap} symbols")
    costs = None
    if isinstance(body.get("props"), dict):
        pr = normalize_props(body["props"])
        costs = {"fee": pr["fee"] / 100, "slip": pr["slip"] / 100, "stop_slip": pr["stop_slip"] / 100,
                 "leverage": pr["leverage"], "funding": pr["funding"]}
    return bt("/optimize", {"source": source_cfg(src), "strategy": body.get("strategy"), "params": body.get("params"),
                            "symbols": syms, "start": body.get("start"), "end": body.get("end"),
                            "size": body.get("size") or 1000, "costs": costs, "oos": body.get("oos", 0.3),
                            "metric": body.get("metric") or "net", "max_symbols": max(len(syms), 1)}, timeout=300, uid=user.id)


# --------------------------------------------------------------------------- warm-up

def warm_up() -> None:
    """Fill the backtester's caches in the background after a start (the first screen reads every symbol)."""
    def go():
        time.sleep(20)
        try:
            src = _source(None)
            bt("/screen", {"source": source_cfg(src), "tf": "1h", "conds": [], "columns": []}, timeout=600)
        except Exception as e:
            events.log("screener.error", f"The screener's warm-up failed: {e}", level="warn")
    threading.Thread(target=go, name="screener-warmup", daemon=True).start()
