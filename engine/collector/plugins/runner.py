"""Runs the enabled source plugins (base.py) inside the collector: per plugin a thread that backfills its symbols'
1m bars from the start setting (older higher-timeframe candles where the source keeps 1m only briefly), catches up
every minute (the polling plugins' "live"), keeps a websocket of closed bars where the plugin has one, aggregates
1h / 4h / 1D, loads funding, and registers a data source on the plugin's database (`<database>_<id>`, prefix
BYBIT, OKX, HYPERLIQUID, the CCXT exchange's id, ALPACA, POLYGON). Started and stopped by the collector's run
(core._run): only while the collector runs (licence, terms)."""
import threading
import time
import traceback
from datetime import datetime, timezone

from .. import core, schema
from ... import events
from . import PLUGINS
from .base import PluginError

MAX_PAGES = 300          # klines pages per symbol and pass (the others' turn, the live bars)
POLL = 60                # seconds between catch-up passes
_threads: dict = {}      # pid -> {"thread", "stop": Event, "ws": Thread | None}
_st: dict = {}           # pid -> status
_lock = threading.Lock()


def _ts(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def stored_symbols(pid: str, cfg: dict) -> list[str]:
    """The symbols as stored (and in the data source): CCXT / Polygon tickers without their separators."""
    from .ccxtsrc import stored as ccxt_stored
    from .stocks import stored as poly_stored
    from .yahoo import stored as yahoo_stored
    f = {"ccxt": ccxt_stored, "polygon": poly_stored, "yahoo": yahoo_stored}.get(pid, lambda x: x)
    return [f(x) for x in cfg.get("symbols") or []]


def prefix_of(pid: str, cfg: dict) -> str:
    P = PLUGINS[pid]
    return P.prefix_of(cfg) if pid == "ccxt" else P.prefix


def source_name(pid: str, cfg: dict) -> str:
    return f"{cfg.get('exchange') or 'CCXT'} via CCXT (collector)" if pid == "ccxt" else f"{PLUGINS[pid].name} (collector)"


# ------------------------------------------------------------------ tables
def _last(table: str, col: str, sym: str, m: str) -> int:
    r = core._client().query(f"SELECT toUnixTimestamp(max({col})) AS t FROM {core._t(table, m)} WHERE symbol = {{s:String}}", {"s": sym})
    return int(r[0]["t"]) if r and r[0]["t"] else 0


def _rows(sym: str, bars) -> list[dict]:
    return [{"symbol": sym, "timestamp": _ts(b[0]), "open": b[1], "high": b[2], "low": b[3], "close": b[4], "volume": b[5]} for b in bars]


def _start_of(cfg: dict) -> int:
    s = cfg.get("start") or core.settings()["start"]
    return int(datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def catch_up(pid: str, cfg: dict, sym: str, stop) -> tuple[int, bool]:
    """The 1m bars after the newest one (from the start setting the first time; older higher-timeframe candles where
    1m does not go back); 1h / 4h / 1D aggregated from them. Returns the bars written and whether it reached now
    (MAX_PAGES per pass: a long history takes several passes)."""
    P, m = PLUGINS[pid], pid
    now = int(time.time()) // 60 * 60
    last = _last("backtest_1m_klines", "timestamp", sym, m)
    start = last + 60 if last else max(_start_of(cfg), P.first(cfg, sym) // 60 * 60)
    agg_from = start
    if not last and "deep" in type(P).__dict__:   # the plugin keeps older candles on higher timeframes
        first_1m = now - P.recent_1m
        agg_from = -(-max(start, first_1m) // 86400) * 86400   # whole days from the 1m bars; the source's candles before
        for tf, table in (("1D", "backtest_1d_klines"), ("4h", "backtest_4h_klines"), ("1h", "backtest_1h_klines")):
            t, sec = start, {"1D": 86400, "4h": 14400, "1h": 3600}[tf]
            while t < agg_from and not stop.is_set():
                bars = P.deep(cfg, sym, tf, t, agg_from)
                if not bars:
                    break
                core._insert({table: _rows(sym, bars)}, m)
                t = bars[-1][0] + sec
    n, pages = 0, 0
    while start < now - 60 and pages < MAX_PAGES and not stop.is_set():
        bars = P.klines(cfg, sym, start, now)
        pages += 1
        if bars:
            core._insert({"backtest_1m_klines": _rows(sym, bars)}, m)
            n += len(bars)
            start = bars[-1][0] + 60
        else:   # none in this page (a market closed, a gap): the next one
            start = min(now, start + P.page_minutes * 60)
    if n:
        core._aggregate(sym, _ts(max(agg_from, last + 60 if last else agg_from)), _ts(now), m)
    return n, start >= now - 60


def load_funding(pid: str, cfg: dict, sym: str, stop) -> int:
    P, m = PLUGINS[pid], pid
    since = _last("funding_rates", "funding_time", sym, m) or _start_of(cfg) - 1
    n = 0
    for _ in range(50):
        if stop.is_set():
            break
        rows = [r for r in P.funding(cfg, sym, since) if r[0] > since]
        if not rows:
            break
        core._insert({"funding_rates": [{"symbol": sym, "funding_time": _ts(t // 60 * 60), "funding_rate": f, "mark_price": 0.0} for t, f in rows]}, m)
        n += len(rows)
        since = rows[-1][0]
    if n:
        mark_prices(m, sym)
    return n


def mark_prices(m: str, sym: str) -> None:
    """The mark price at the settlements that have none: the minute's open."""
    core._client().execute(
        f"INSERT INTO {core._t('funding_rates', m)} SELECT f.symbol, f.funding_time, f.funding_rate, k.open FROM "
        f"{core._t('funding_rates', m)} AS f FINAL INNER JOIN {core._t('backtest_1m_klines', m)} AS k FINAL "
        f"ON k.symbol = f.symbol AND k.timestamp = f.funding_time WHERE f.symbol = {{s:String}} AND f.mark_price = 0", {"s": sym})


# ------------------------------------------------------------------ the data source
def register(pid: str, cfg: dict, syms: list[str]) -> str:
    from ... import datasources, market
    P = PLUGINS[pid]
    prefix, name = prefix_of(pid, cfg), source_name(pid, cfg)
    if not prefix:
        return "no prefix"
    mine = next((x for x in datasources.sources(enabled_only=False) if x.cfg.get("name") == name), None)
    other = next((x for x in datasources.sources(enabled_only=False) if x.cfg.get("prefix") == prefix and x is not mine), None)
    if other:
        return f"not registered: a {prefix} data source exists"
    cats = {s: P.category(s) for s in syms if P.category(s) != "crypto"}
    flow = {k: "" for k in datasources.FLOW_TABLES}
    if P.capabilities().get("funding"):
        flow["funding"] = "funding_rates"
    cfg_src = {"name": name, "prefix": prefix, "url": core.config.CH_URL, "user": core.config.CH_USER, "password": core.config.CH_PASSWORD,
               "database": core._db(pid), "tables": {"1m": "backtest_1m_klines", "1h": "backtest_1h_klines", "4h": "backtest_4h_klines", "1D": "backtest_1d_klines"},
               "columns": dict(datasources.DEFAULT_COLUMNS), "live": "", "enabled": True, "recent": "", "flow": flow, "categories": cats}
    if mine:
        if all(mine.cfg.get(k) == cfg_src[k] for k in ("database", "prefix", "flow", "categories")):
            return f"registered as {prefix}"
        cfg_src["id"] = mine.cfg.get("id")
    datasources.save(cfg_src)
    market.invalidate_symbols()
    return f"registered as {prefix}"


# ------------------------------------------------------------------ the loops
def _status(pid: str, **kw) -> None:
    with _lock:
        _st.setdefault(pid, {"state": "starting", "error": "", "symbols": [], "bars": 0, "live_bars": 0, "funding": 0, "source": "", "at": 0})
        _st[pid].update(kw, at=int(time.time()))


def _live(pid: str, cfg: dict, syms: list[str], stop) -> None:
    """The plugin's websocket of closed bars, reconnected with a backoff; bars written as they come."""
    P, m, delay = PLUGINS[pid], pid, 1

    def ws(**kw):   # the websocket's state for the setup page's Status (engine/health.py)
        with _lock:
            _st.setdefault(pid, {}).setdefault("ws", {"state": "connecting", "seen": 0, "last": 0, "reconnects": 0}).update(kw)

    def on_bar(sym, bar):
        if sym in syms:
            core._insert({"backtest_1m_klines": _rows(sym, [bar])}, m)
            with _lock:
                _st[pid]["live_bars"] += 1
            ws(last=time.time())

    def alive():   # the plugin asks between messages: the socket is open
        with _lock:
            was = (_st.get(pid, {}).get("ws") or {}).get("state")
        if was != "open":
            events.log("collector.ws", f"{P.name} websocket open ({len(syms)} symbols)", plugin=pid)
        ws(state="open", seen=time.time())
        return not stop.is_set()
    while not stop.is_set():
        ws(state="connecting")
        try:
            P.live(cfg, syms, on_bar, alive)
            delay = 1
        except PluginError as e:
            _status(pid, error=f"live: {e}")
            events.log("collector.ws", f"{P.name} websocket closed: {e}; reconnecting in {min(60, delay)} s", level="warn", plugin=pid)
        with _lock:
            w = _st.get(pid, {}).get("ws")
            if w:
                w.update(state="reconnecting", reconnects=w["reconnects"] + 1)
        if stop.wait(min(60, delay)):
            return
        delay *= 2


def _loop(pid: str, stop) -> None:
    P, m = PLUGINS[pid], pid
    ws, ws_key, syms_at, syms = None, None, 0, []
    while not stop.is_set():
        cfg = core.plugin_cfg(core.settings(), pid)
        try:
            core._st["foreign"].update({f"{m}:{t}": why for t, why in schema.ensure(core._client(), core._db(m)).items() if why})
            if hasattr(P, "setup"):
                P.setup(cfg)
            if time.time() - syms_at > 3600 or not syms:
                syms = stored_symbols(pid, cfg) or P.symbols(cfg)
                syms_at = time.time()
            if not syms:
                raise PluginError("no symbols: list them in the settings")
            _status(pid, state="catching up", symbols=syms, error="")
            complete = True
            failed = []
            for sym in syms:
                if stop.is_set():
                    return
                try:   # one bad symbol (a typo, delisted) is noted; the others are collected and go live
                    n, done = catch_up(pid, cfg, sym, stop)
                    f = load_funding(pid, cfg, sym, stop) if P.capabilities().get("funding") and "funding" in (cfg.get("datasets") or ["klines", "funding"]) else 0
                except Exception as e:   # noqa: BLE001
                    failed.append(f"{sym}: {e}"[:120])
                    continue
                complete = complete and done
                with _lock:
                    _st[pid]["bars"] += n
                    _st[pid]["funding"] += f
            if failed:
                _status(pid, error="; ".join(failed)[:300])
            _status(pid, source=register(pid, cfg, syms))
            if not complete:   # the history is not loaded up to now yet: the next pass goes on (no live bars before:
                continue       # the catch-up goes on from the newest bar, so a live bar would leave the rest a hole)
            from .. import repair
            if P.repairable and repair.mode(core.settings(), pid) == "auto" and repair.due(pid):
                repair.kick(pid, repair.PluginSource(pid, cfg), syms)
            live = P.capabilities().get("live") == "ws" and cfg.get("live", True)
            key = (tuple(syms), live)
            if live and (ws is None or not ws["t"].is_alive() or ws_key != key):
                if ws:
                    ws["stop"].set()
                ev = threading.Event()
                t = threading.Thread(target=_live, args=(pid, cfg, syms, ev), daemon=True, name=f"collector-{pid}-ws")
                t.start()
                ws, ws_key = {"t": t, "stop": ev}, key
            _status(pid, state="live" if live else "polling")
            # every minute: the polling plugins' new bars, the gaps of a websocket, the live bars' aggregates
            if stop.wait(POLL):
                break
            if live:
                now = int(time.time())
                core._aggregate(None, _ts(now // 3600 * 3600 - 86400), _ts(now), m)
        except PluginError as e:
            _status(pid, state="error", error=str(e)[:300])
            if stop.wait(POLL):
                break
        except Exception as e:   # noqa: BLE001
            _status(pid, state="error", error=str(e)[:300])
            traceback.print_exc()
            if stop.wait(POLL):
                break
    if ws:
        ws["stop"].set()


def sync(s: dict) -> None:
    """Start the enabled plugins' threads, stop the others (called by the collector's run every few minutes)."""
    want = {pid for pid in PLUGINS if (s.get("plugins") or {}).get(pid, {}).get("enabled")}
    for pid in list(_threads):
        th = _threads[pid]
        if pid not in want or not th["t"].is_alive() or th["key"] != _key(s, pid):
            th["stop"].set()
            _threads.pop(pid)
    for pid in want - set(_threads):
        ev = threading.Event()
        t = threading.Thread(target=_loop, args=(pid, ev), daemon=True, name=f"collector-{pid}")
        t.start()
        _threads[pid] = {"t": t, "stop": ev, "key": _key(s, pid)}


def _key(s: dict, pid: str) -> str:
    """A settings change of a plugin restarts it."""
    import json
    return json.dumps((s.get("plugins") or {}).get(pid), sort_keys=True) + s["database"]


def stop_all() -> None:
    from .. import repair
    for pid, th in _threads.items():
        th["stop"].set()
        repair.stop(pid)
    _threads.clear()


def status() -> dict:
    with _lock:
        out = {pid: dict(v) for pid, v in _st.items() if pid in _threads}
    for pid, P in PLUGINS.items():
        out.setdefault(pid, {"state": "off"})
        out[pid]["capabilities"] = P.capabilities()
        out[pid]["needs"] = list(P.needs)
        out[pid]["name"] = P.name
        out[pid]["repairable"] = P.repairable
    return out
