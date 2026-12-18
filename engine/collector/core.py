"""The User Engine's market data collector: Binance USDT-M
futures from Binance Vision into the engine's ClickHouse, caught up from REST, kept live from the websocket streams,
reconciled against Vision and checked for gaps. Optional markets (phase 4): COIN-M futures (the same datasets, their
own database `<database>_cm` and data source BINANCECM) and options (the BVOL volatility index as 1m bars, database
`<database>_options`, data source BVOL; Vision's daily files only, a day behind). A symbol's market is in its name.

Runs inside the engine (threads), so its REST calls share the engine's per-IP limiter (engine/live.py) and the
user's charts come first: the collector sends a REST request only while the IP's used weight is under its ceiling
(30 % while someone uses the engine, 60 % when idle). History comes from Vision (a CDN: no weight), live data from
websockets (no weight). It starts only with the engine licensed and the collector's terms accepted by its account
(recorded in the cloud: engine/collector/terms.py); it sends nothing else anywhere.
"""
import collections
import json
import threading
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

from .. import ch, config, live, localstore
from .. import events
from . import schema, vision
from .plugins import PLUGINS
from .ws import WebSocket, WSClosed

PROVIDER = "binance-futures"
STREAM = "wss://fstream.binance.com/market/stream"
# market -> its database suffix, REST provider, streams, data source (prefix, name)
MARKETS = {
    "um": {"suffix": "", "provider": PROVIDER, "stream": STREAM, "prefix": "BINANCE", "name": "Binance (collector)"},
    "cm": {"suffix": "_cm", "provider": "binance-coinm", "stream": "wss://dstream.binance.com/market/stream",
           "prefix": "BINANCECM", "name": "Binance COIN-M (collector)"},
    "options": {"suffix": "_options", "provider": None, "stream": None, "prefix": "BVOL", "name": "Binance options (collector)"},
}
OPTION_SYMBOLS = ["BTCBVOLUSDT", "ETHBVOLUSDT"]
# the source plugins (phase 5, plugins/): each in its own database, its data source registered by plugins/runner.py
for _pid, _P in PLUGINS.items():
    MARKETS[_pid] = {"suffix": f"_{_pid}", "provider": None, "stream": None, "prefix": _P.prefix, "name": f"{_P.name} (collector)", "plugin": True}
PERPETUALS = {("USDT", "PERPETUAL"), ("USDT", "TRADIFI_PERPETUAL")}   # the USDT-M universe's contracts
MASK = "••••••"   # a stored API key / secret as the settings show it
PLUGIN_KEYS = ("enabled", "symbols", "top_n", "start", "live", "exchange", "key", "secret", "feed", "rate", "datasets", "repair")


def market_of(symbol: str) -> str:
    """COIN-M contracts have an underscore (BTCUSD_PERP, BTCUSD_251226), the BVOL indexes end in BVOLUSDT."""
    return "options" if symbol.endswith("BVOLUSDT") else "cm" if "_" in symbol else "um"

TERMS_VERSION = "1"
MAX_STREAMS = 200            # per websocket connection
DEFAULTS = {
    "enabled": False, "database": "", "datasets": ["klines", "funding", "metrics", "liquidations"],
    "universe": "top", "top_n": 50, "symbols": [], "start": "", "live": True, "parallel": 3,
    "ceiling_busy": 0.3, "ceiling_idle": 0.6, "register_source": True,
    # gap repair (repair.py): "auto" (recommended: hourly) or "manual" (from the engine's page)
    "repair": "auto",
    # the trades dataset (footprint on history): only these symbols (aggTrades are large), kept this many days
    "trades_symbols": [], "trades_days": 30,
    # markets: um (USDT-M futures), cm (COIN-M futures: cm_symbols, empty = every perpetual), options (BVOL index)
    "markets": ["um"], "cm_symbols": [],
    # source plugins: id -> {enabled, symbols, top_n, start, live, exchange (CCXT), key / secret (encrypted), feed, rate}
    "plugins": {},
}
MAX_TRADES_SYMBOLS = 20
PER_SYMBOL = ("trades", "book")   # datasets for the trades symbols only, kept trades_days days
SOURCE_NAME = MARKETS["um"]["name"]

_lock = threading.RLock()
_st = {
    "state": "off", "error": "", "started_at": 0, "files_done": 0, "files_total": 0, "files_failed": 0,
    "bytes": 0, "rows": 0, "current": [], "queue": 0, "symbols": [], "catchup": "", "foreign": {},
    # the running backfill pass: its files and symbols, how many are left, its pace (the page's progress bar and ETA)
    "pass": None,
    # the listing of Vision's files before a pass (symbol and dataset pairs listed / to list): the planning's progress
    "listing": None,
    "live": {"connections": 0, "streams": 0, "messages": 0, "last_message": 0, "reconnects": 0, "bars": 0, "liqs": 0, "trades": 0},
    "rest": {"calls": 0, "refused": 0, "events": []}, "source": "", "reconciled_at": 0,
    "offline_until": 0,
}
_errors: collections.deque = collections.deque(maxlen=50)
_activity = {"at": 0.0}
_threads: dict = {}
_stop = threading.Event()
_wake = threading.Event()


# ------------------------------------------------------------------ settings, terms
def settings() -> dict:
    row = next((r for r in localstore.rows("collector") if r.get("id") == "settings"), None) or {}
    out = {**DEFAULTS, **{k: v for k, v in row.items() if k in DEFAULTS}}
    out["database"] = out["database"] or config.CH_MARKET_DB
    out["start"] = out["start"] or (datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%d")
    return out


def save_settings(patch: dict) -> dict:
    cur = settings()
    new = dict(cur)
    for k, v in (patch or {}).items():
        if k not in DEFAULTS:
            continue
        if k == "datasets":
            v = [d for d in v if d in schema.DATASETS]
        elif k == "trades_symbols":
            v = sorted({str(s).strip().upper() for s in (v if isinstance(v, list) else str(v).replace(",", " ").split()) if str(s).strip()})
            if len(v) > MAX_TRADES_SYMBOLS:
                raise ValueError(f"trades: at most {MAX_TRADES_SYMBOLS} symbols (aggTrades are large)")
        elif k == "trades_days":
            v = max(1, min(int(v), 365))
        elif k in ("symbols", "cm_symbols"):
            v = sorted({str(s).strip().upper() for s in (v if isinstance(v, list) else str(v).replace(",", " ").split()) if str(s).strip()})[:500]
            if k == "cm_symbols" and any(market_of(x) != "cm" for x in v):
                raise ValueError("cm_symbols: COIN-M contracts (BTCUSD_PERP, ETHUSD_251226 …)")
        elif k == "markets":
            v = [m for m in MARKETS if m in v and not MARKETS[m].get("plugin")] or ["um"]
        elif k == "plugins":
            v = _plugin_settings(cur.get("plugins") or {}, v)
        elif k == "repair" and v not in ("auto", "manual"):
            raise ValueError("repair: auto or manual")
        elif k == "universe" and v not in ("top", "all", "list"):
            raise ValueError("universe: top, all or list")
        elif k in ("top_n", "parallel"):
            v = max(1, min(int(v), 1000 if k == "top_n" else 8))
        elif k in ("ceiling_busy", "ceiling_idle"):
            v = max(0.05, min(float(v), 0.8))
        elif k == "start":
            v = str(v)[:10]
            datetime.strptime(v, "%Y-%m-%d")
        elif k == "database":
            v = str(v).strip()
            if v and not v.replace("_", "").isalnum():
                raise ValueError("database: letters, digits and _")
        new[k] = v
    localstore.upsert("collector", [{"id": "settings", **new}])
    if not new["enabled"]:   # paused: the plugins and the repairs stop now (not at the run loop's next pass)
        from .plugins import runner
        from . import repair
        runner.stop_all()
        repair.stop()
    _wake.set()
    return new


def _plugin_settings(cur: dict, patch: dict) -> dict:
    """The plugins' settings merged with a patch; API keys encrypted (the mask keeps the stored one)."""
    from .. import datasources
    out = {k: dict(v) for k, v in cur.items() if k in PLUGINS}
    for pid, pc in (patch or {}).items():
        if pid not in PLUGINS or not isinstance(pc, dict):
            continue
        c = out.setdefault(pid, {})
        for k, v in pc.items():
            if k not in PLUGIN_KEYS:
                continue
            if k in ("key", "secret"):
                if v == MASK:
                    continue
                v = datasources.encrypt(str(v).strip()) if v else ""
            elif k == "symbols":
                items = v if isinstance(v, list) else str(v).replace(",", " ").split()
                v = [str(x).strip() if pid == "hyperliquid" else str(x).strip().upper() for x in items if str(x).strip()][:200]
            elif k == "top_n":
                v = max(1, min(int(v), 200))
            elif k == "rate":
                v = max(1.0, min(float(v), 10000.0))
            elif k == "start":
                v = str(v)[:10]
                if v:
                    datetime.strptime(v, "%Y-%m-%d")
            elif k in ("enabled", "live"):
                v = bool(v)
            elif k == "exchange":
                v = str(v).strip().lower()
                if v and not v.replace("_", "").isalnum():
                    raise ValueError("exchange: a CCXT exchange id (e.g. kraken)")
            elif k == "repair":
                if v not in ("auto", "manual"):
                    raise ValueError("repair: auto or manual")
                if not PLUGINS[pid].repairable:
                    raise ValueError(f"{PLUGINS[pid].name}: no gap repair (market sessions: closed hours look like gaps)")
            elif k == "feed" and v not in ("iex", "sip"):
                raise ValueError("feed: iex or sip")
            elif k == "datasets":
                v = [d for d in v if d in ("klines", "funding")]
            c[k] = v
        if c.get("enabled") and pid == "ccxt" and not c.get("exchange"):
            raise ValueError("CCXT: choose an exchange (its CCXT id, e.g. kraken)")
    return out


def plugin_cfg(s: dict, pid: str) -> dict:
    """A plugin's settings with its keys decrypted (for the plugin only, never shown)."""
    from .. import datasources
    c = dict((s.get("plugins") or {}).get(pid) or {})
    for k in ("key", "secret"):
        if c.get(k):
            c[k] = datasources.decrypt(c[k])
    return c


def _masked(s: dict) -> dict:
    out = dict(s)
    out["plugins"] = {pid: {k: (MASK if k in ("key", "secret") and v else v) for k, v in c.items()} for pid, c in (s.get("plugins") or {}).items()}
    return out


_terms_cache = {"at": 0.0, "v": None}


def terms_accepted(fresh: bool = False) -> dict | None:
    """The account's acceptance of this terms version (asked from the cloud, cached 10 s)."""
    if not fresh and time.time() - _terms_cache["at"] < 10:
        return _terms_cache["v"]
    from . import terms
    from .. import cloudrpc
    v, answered = None, False
    for uid in cloudrpc.owners() or []:
        try:
            t = terms.accepted(uid)
        except Exception:   # noqa: BLE001  (the cloud not reachable)
            continue
        answered = True
        if t and t.get("version") == TERMS_VERSION:
            v = t
            break
    # the last answer is kept in the engine's store: while the cloud cannot be asked (an outage, a restart while it
    # is down) the collector goes on with it; the cloud's answer that they are not accepted removes it
    row = next((r for r in localstore.rows("collector") if r.get("id") == "terms"), None) or {}
    kept = row.get("accepted") if (row.get("accepted") or {}).get("version") == TERMS_VERSION else None
    if answered and v != kept:
        localstore.upsert("collector", [{"id": "terms", "accepted": v, "updated_at": time.time()}])
    elif not answered:
        v = kept
    _terms_cache.update(at=time.time(), v=v)
    return v


def note_activity() -> None:
    """A user is on the engine: the collector's REST ceiling drops to the busy share."""
    _activity["at"] = time.time()


# ------------------------------------------------------------------ helpers
def _client() -> ch.Client:
    return ch.app      # the engine's ClickHouse (CH_URL): its market tables


def _db(market: str = "um") -> str:
    return settings()["database"] + MARKETS[market]["suffix"]


def _t(name: str, market: str = "um") -> str:
    return f"{schema.q(_db(market))}.{schema.q(name)}"


def _foreign(table: str, market: str = "um"):
    """Why a market's table is not the collector's (another ingestion's), or None."""
    return _st["foreign"].get(table if market == "um" else f"{market}:{table}")


def _markets(s: dict) -> list[str]:
    return [m for m in MARKETS if m in s.get("markets", ["um"])]


def _err(msg: str) -> None:
    _errors.appendleft({"at": int(time.time()), "msg": msg[:300]})
    events.log("collector.error", f"Collector: {msg}", level="warn")


def _ceiling() -> float:
    s = settings()
    return s["ceiling_busy"] if time.time() - _activity["at"] < 300 else s["ceiling_idle"]


def _rest(path: str, provider: str = PROVIDER):
    """A REST GET within the collector's share of the IP's weight (waits for room; never retried in a loop)."""
    lim = live.PROVIDERS[provider]["weight_limit"]
    for _ in range(120):
        u = live.usage().get(provider) or {}
        fresh = time.time() - u.get("at", 0) < 60
        if time.time() < u.get("until", 0):
            _st["rest"]["events"] = (_st["rest"]["events"] + [{"at": int(time.time()), "what": "backing off (429 / 418)"}])[-20:]
        elif not fresh or u.get("used", 0) < lim * _ceiling():
            break
        _st["rest"]["refused"] += 1
        if _stop.wait(2):
            raise live.LiveError("stopped")
    else:
        raise live.RateLimited("the collector's share of the API weight stays used")
    _st["rest"]["calls"] += 1
    try:
        return live._get(provider, path, timeout=30)
    except live.LiveError as e:
        # the exchange dropped the connection (reset, timeout): once more after a pause, then reported. Not an HTTP
        # answer (a 4xx / 429 is not tried again here: the weight guard above handles the limits)
        if not _transport_error(e) or _stop.wait(3):
            raise
        _st["rest"]["calls"] += 1
        return live._get(provider, path, timeout=30)


def _transport_error(e: Exception) -> bool:
    s = str(e)
    return "HTTP " not in s and any(x in s for x in ("Errno 104", "Connection reset", "timed out", "Errno 110",
                                                     "Remote end closed", "EOF occurred", "Errno 32"))


_csize: dict = {"at": 0.0, "v": {}}   # COIN-M symbol -> contract size (USD), from exchangeInfo (hourly)


def contract_sizes() -> dict:
    if time.time() - _csize["at"] > 3600:
        try:
            info = live._get("binance-coinm", "/exchangeInfo", timeout=20)
            _csize.update(at=time.time(), v={x["symbol"]: float(x.get("contractSize") or 0) for x in info.get("symbols", [])})
        except live.LiveError as e:
            _err(f"COIN-M exchangeInfo: {e}")
            _csize["at"] = time.time() - 3000   # again in 10 minutes
    return _csize["v"]


def universe(s: dict) -> list[str]:
    """Every market's symbols: the USDT-M universe, the COIN-M list (or every perpetual), the BVOL indexes."""
    out = _um_universe(s) if "um" in _markets(s) else []
    if "cm" in _markets(s):
        if s["cm_symbols"]:
            out += list(s["cm_symbols"])
        else:
            assets = live._assets("binance-coinm")
            out += sorted(x for x in live.symbols("binance-coinm") if (assets.get(x) or ("", "", ""))[2] == "PERPETUAL")
    if "options" in _markets(s):
        out += OPTION_SYMBOLS
    return out


def _um_universe(s: dict) -> list[str]:
    if s["universe"] == "list":
        return list(s["symbols"])
    syms = live.symbols(PROVIDER)
    assets = live._assets(PROVIDER) if hasattr(live, "_assets") else {}
    # crypto and TradFi perpetuals (stocks, metals, FX: TRADIFI_PERPETUAL, 24/7 like the rest, in Vision from their
    # listing day); not the USDC / quarterly contracts
    perp = [x for x in syms if (assets.get(x) or ("", "USDT", "PERPETUAL"))[1:] in PERPETUALS]
    if s["universe"] == "all":
        return perp
    tick = live.tickers(PROVIDER)
    return sorted(perp, key=lambda x: -(tick.get(x) or {}).get("qvol", 0))[:s["top_n"]]


def _aggregate(symbol: str | None, start: str, end: str, market: str | None = None, tables=None) -> None:
    """1h / 4h / 1D bars from the 1m bars of [start, end), whole bars: the range is widened to the bar edges at both
    ends (a repaired hole rebuilds its whole day, never a day cut at the hole's end); without a symbol: every symbol
    of the market. The forming bar is written too (the chart shows it); the backtester skips it until it closes."""
    c = _client()
    m = market or (market_of(symbol) if symbol else "um")
    for table, sec in schema.AGG.items():
        if _foreign(table, m) or (tables is not None and table not in tables):
            continue
        cond = "symbol = {s:String} AND " if symbol else ""
        c.execute(
            f"INSERT INTO {_t(table, m)} SELECT symbol, toDateTime(intDiv(toUInt32(timestamp), {sec}) * {sec}) AS t, "
            f"argMin(open, timestamp), max(high), min(low), argMax(close, timestamp), sum(volume) "
            f"FROM {_t('backtest_1m_klines', m)} FINAL WHERE {cond}timestamp >= toDateTime(intDiv(toUInt32(toDateTime({{a:String}})), {sec}) * {sec}) "
            f"AND timestamp < toDateTime(intDiv(toUInt32(toDateTime({{b:String}})) + {sec - 1}, {sec}) * {sec}) GROUP BY symbol, t",
            {"s": symbol or "", "a": start, "b": end})


def _insert(rows: dict, market: str = "um") -> int:
    """Rows of one market's tables (rows of several symbols: grouped by market by the callers)."""
    n = 0
    for table, rs in rows.items():
        if rs and not _foreign(table, market):
            for i in range(0, len(rs), 50000):
                _client().insert(_t(table, market), rs[i:i + 50000])
            n += len(rs)
    return n


def _insert_by_market(table: str, rows: list) -> None:
    by: dict = {}
    for r in rows:
        by.setdefault(market_of(r["symbol"]), []).append(r)
    for m, rs in by.items():
        _insert({table: rs}, m)


# ------------------------------------------------------------------ backfill (Vision)
def _loaded() -> dict:
    return {r["path"]: r["etag"] for r in _client().query(f"SELECT path, etag FROM {_t('collector_files')} FINAL")}


# aggTrades CSV: agg_trade_id, price, quantity, first_trade_id, last_trade_id, transact_time (ms), is_buyer_maker
_AGG_IN = "id UInt64, price Float64, qty Float64, first UInt64, last UInt64, t UInt64, maker String"


def _load_trades(symbol: str, day: str, data: bytes, want=lambda tb: True) -> int:
    """A day of aggTrades summed per minute and price in ClickHouse (the CSV streamed, never parsed in Python):
    takers bought when the buyer is not the maker."""
    c, m = _client(), market_of(symbol)
    if want("footprint_1m"):
        c._request(
            f"INSERT INTO {_t('footprint_1m', m)} SELECT {{s:String}}, toStartOfMinute(toDateTime(intDiv(if(t > 100000000000000, intDiv(t, 1000), t), 1000))) AS m, "
            f"price, sumIf(qty, lower(maker) NOT IN ('true', '1')), sumIf(qty, lower(maker) IN ('true', '1')) "
            f"FROM input('{_AGG_IN}') GROUP BY m, price FORMAT CSV",
            {"s": symbol}, body=vision.csv_chunks(data), timeout=600)
    if want("klines_1s") and not _foreign("klines_1s", m):   # a second pass: 1-second bars (open / close by trade id)
        c._request(
            f"INSERT INTO {_t('klines_1s', m)} SELECT {{s:String}}, toDateTime(intDiv(if(t > 100000000000000, intDiv(t, 1000), t), 1000)) AS sec, "
            f"argMin(price, id), max(price), min(price), argMax(price, id), sum(qty), sumIf(qty, lower(maker) NOT IN ('true', '1')), "
            f"toUInt32(sum(last - first + 1)) FROM input('{_AGG_IN}') GROUP BY sec FORMAT CSV",
            {"s": symbol}, body=vision.csv_chunks(data), timeout=600)
    return int(c.query(f"SELECT count() AS n FROM {_t('footprint_1m', m)} FINAL WHERE symbol = {{s:String}} AND toDate(timestamp) = {{d:String}}",
                       {"s": symbol, "d": day})[0]["n"])


# BVOLIndex CSV: calc_time (ms), symbol, base_asset, quote_asset, index_value
_BVOL_IN = "t UInt64, sym String, base String, quote String, v Float64"


def _load_bvol(symbol: str, day: str, data: bytes) -> int:
    """A day of the BVOL index (a value per second) as 1m bars, summed in ClickHouse (the CSV streamed)."""
    _client()._request(
        f"INSERT INTO {_t('backtest_1m_klines', 'options')} SELECT {{s:String}}, toStartOfMinute(toDateTime(intDiv(t, 1000))) AS m, "
        f"argMin(v, t), max(v), min(v), argMax(v, t), 0 FROM input('{_BVOL_IN}') GROUP BY m FORMAT CSV",
        {"s": symbol}, body=vision.csv_chunks(data), timeout=300)
    return int(_client().query(f"SELECT count() AS n FROM {_t('backtest_1m_klines', 'options')} FINAL WHERE symbol = {{s:String}} "
                               f"AND toDate(timestamp) = {{d:String}}", {"s": symbol, "d": day})[0]["n"])


def _load_file(dataset: str, symbol: str, f: dict, only: set | None = None) -> None:
    """A Vision file into its dataset's tables; with `only`: into those tables only (a fill of chosen tables), and
    then marked loaded only when it went into every table of its dataset."""
    data = vision.download(f["key"])
    m = market_of(symbol)
    want = (lambda tb: True) if only is None else (lambda tb: tb in only)
    if dataset == "trades":
        n = _load_trades(symbol, f["start"], data, want)
    elif dataset == "bvol":
        n = _load_bvol(symbol, f["start"], data) if want("backtest_1m_klines") else 0
    else:
        rows = vision.parse(dataset, symbol, data, contract_sizes().get(symbol, 0.0) if m == "cm" else 0.0)
        n = _insert({k: v for k, v in rows.items() if want(k)}, m)
    day0 = f["start"]
    end = (datetime.strptime(day0, "%Y-%m-%d") + (timedelta(days=1) if f["period"] == "daily" else timedelta(days=32))).strftime("%Y-%m-%d")
    if f["period"] == "monthly":
        end = end[:8] + "01"
    if dataset in ("klines", "bvol"):
        _aggregate(symbol, day0 + " 00:00:00", end + " 00:00:00", tables=None if only is None else only)
    if dataset == "funding" and want("funding_rates") and not _foreign("funding_rates", m):
        # the mark price at the settlement: the minute's open (Vision's funding files carry none)
        _client().execute(
            f"INSERT INTO {_t('funding_rates', m)} SELECT f.symbol, f.funding_time, f.funding_rate, k.open FROM "
            f"{_t('funding_rates', m)} AS f FINAL INNER JOIN {_t('backtest_1m_klines', m)} AS k FINAL "
            f"ON k.symbol = f.symbol AND k.timestamp = f.funding_time WHERE f.symbol = {{s:String}} AND f.mark_price = 0",
            {"s": symbol})
    if only is None or all(tb in only for tb in schema.DATASETS[dataset]):
        _client().insert(_t("collector_files"), [{"path": f["key"], "etag": f["etag"], "rows": n,
                                                 "loaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")}])
    with _lock:
        _st["bytes"] += len(data)
        _st["rows"] += n
    _ov_cache["v"] = None   # the tables changed


_planned: dict = {}   # (symbol, dataset) -> the start its whole history was planned from


def _mark(s: dict, ds: str) -> str:
    """What a (symbol, dataset)'s whole history was planned from: a change plans it again."""
    return f"{s['start']}/{s['trades_days']}" if ds in PER_SYMBOL else s["start"]


def _pairs(s: dict, syms: list[str]) -> list[tuple]:
    """(symbol, dataset) to backfill: the universe's datasets (the BVOL indexes: their own), and trades only for the
    trades list (USDT-M or COIN-M contracts)."""
    out = [(x, d) for x in syms if market_of(x) != "options" for d in s["datasets"] if d not in PER_SYMBOL]
    out += [(x, "bvol") for x in syms if market_of(x) == "options"]
    out += [(x, d) for d in PER_SYMBOL if d in s["datasets"] for x in s["trades_symbols"] if market_of(x) in _markets(s) and market_of(x) != "options"]
    return out


LIST_PARALLEL = 8   # Vision listings at a time while planning (S3 list requests: no exchange API weight)


def _pool(items, n: int, fn, stop=None) -> None:
    """fn(item) for every item, n at a time (fewer while Vision pushes back: vision.allowed), until done or stopped."""
    work = collections.deque(items)
    wl = threading.Lock()

    def run(i):
        while not _stop.is_set() and not (stop and stop.is_set()):
            if i >= vision.allowed(n):   # Vision pushed back lately: this one waits
                time.sleep(2)
                continue
            with wl:
                if not work:
                    return
                item = work.popleft()
            fn(item)

    ts = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(max(1, n))]
    for x in ts:
        x.start()
    for x in ts:
        x.join()


def _pass_progress(symbols_left: int) -> None:
    """The pass after one more file (under _lock): what is left and, from the pace so far, about when it ends. Files
    differ in size (a month of 1m bars vs a day of metrics), so the estimate firms up as the pass goes."""
    p = _st["pass"]
    if not p:
        return
    p["files_left"] = max(0, p["files_left"] - 1)
    p["symbols_left"] = symbols_left
    done, spent = p["files"] - p["files_left"], time.time() - p["started"]
    p["eta"] = int(time.time() + spent / done * p["files_left"]) if done >= 5 and spent >= 10 and p["files_left"] else None


def _backfill(s: dict, syms: list[str]) -> None:
    """Loads the Vision files not loaded yet: a symbol's whole history once (from the start setting), afterwards only
    the last days (the daily files that appear a day later, re-published files: the reconcile)."""
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    recent = (now - timedelta(days=4)).strftime("%Y-%m-%d")
    done = _loaded()
    plan = []
    if _st["state"] == "starting":
        _st["state"] = "planning"   # listing Vision's files of every symbol and dataset (a few minutes the first time)
    pairs = [(sym, ds) for sym, ds in _pairs(s, syms)
             if ds in vision.PATHS and not any(_foreign(t, market_of(sym)) for t in schema.DATASETS[ds])]
    _st["listing"] = {"done": 0, "total": len(pairs)}
    found: dict = {}   # (symbol, dataset) -> its files to load

    def lister(pair):
        sym, ds = pair
        full = _planned.get((sym, ds)) != _mark(s, ds)
        start = s["start"] if full else max(s["start"], recent)
        if ds in PER_SYMBOL:   # their own window: the last trades_days days
            start = max(start, (now - timedelta(days=s["trades_days"])).strftime("%Y-%m-%d"))
        try:
            found[(sym, ds)] = [(ds, sym, f) for f in vision.files(ds, sym, start, today, market_of(sym))
                                if done.get(f["key"]) != f["etag"]]
            _planned[(sym, ds)] = _mark(s, ds)
        except Exception as e:   # noqa: BLE001 (Vision unreachable, an odd answer: listed again next pass)
            _err(f"listing {ds} {sym}: {e}")
        with _lock:
            if _st["listing"]:
                _st["listing"]["done"] += 1

    # listed side by side (one S3 listing is slow, hundreds of symbols took most of an hour one by one), kept in order
    try:
        _pool(pairs, LIST_PARALLEL, lister)
    finally:
        _st["listing"] = None
    if _stop.is_set():
        return
    for p in pairs:
        plan += found.get(p, [])
    left = collections.Counter(sym for _, sym, _ in plan)   # symbol -> its files still to load
    with _lock:
        _st.update(files_total=_st["files_done"] + len(plan), queue=len(plan), state="backfilling" if plan else _st["state"],
                   **{"pass": {"files": len(plan), "files_left": len(plan), "symbols": len(left), "symbols_left": len(left),
                               "universe": len({x for x, _ in pairs}), "loaded_before": sum(1 for v in done.values() if v),
                               "started": int(time.time()), "eta": None} if plan else None})
    q = collections.deque(plan)

    def worker(item):
        ds, sym, f = item
        name = f["key"].rsplit("/", 1)[-1]
        with _lock:
            _st["current"].append(name)
        try:
            _load_file(ds, sym, f)
            with _lock:
                _st["files_done"] += 1
        except Exception as e:   # noqa: BLE001
            with _lock:
                _st["files_failed"] += 1
            # listed in full again on the next pass (a few minutes later): a file that failed (the connection
            # dropped) is loaded then, even one older than the recent days an ordinary pass looks at
            _planned.pop((sym, ds), None)
            _err(f"{name}: {e}")
        finally:
            with _lock:
                _st["current"].remove(name)
                _st["queue"] = max(0, _st["queue"] - 1)
                left[sym] -= 1
                if left[sym] <= 0:
                    del left[sym]
                _pass_progress(len(left))

    _pool(q, s["parallel"], worker)
    with _lock:
        _st["pass"] = None
    if plan:   # new symbols or days: the app's symbol list (first / last bar) again
        from .. import market
        market.invalidate_symbols()


# ------------------------------------------------------------------ catch-up (REST): the hours Vision does not have yet
def _last_minute(sym: str) -> int:
    r = _client().query(f"SELECT toUnixTimestamp(max(timestamp)) AS t FROM {_t('backtest_1m_klines', market_of(sym))} WHERE symbol = {{s:String}}",
                        {"s": sym})
    return int(r[0]["t"]) if r and r[0]["t"] else 0


def _kline_rows(sym: str, rows: list) -> dict:
    k, f = [], []
    for r in rows:
        t = datetime.fromtimestamp(int(r[0]) // 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        k.append({"symbol": sym, "timestamp": t, "open": float(r[1]), "high": float(r[2]), "low": float(r[3]),
                  "close": float(r[4]), "volume": float(r[5])})
        f.append({"symbol": sym, "timestamp": t, "quote_volume": float(r[7]), "trades": int(r[8]),
                  "taker_buy_volume": float(r[9]), "taker_buy_quote_volume": float(r[10])})
    return {"backtest_1m_klines": k, "klines_1m_flow": f}


def catch_up(s: dict, syms: list[str]) -> None:
    """REST for the minutes after the newest bar (at most 36 hours: longer gaps wait for Vision's daily files), and
    the funding settlements after the newest one."""
    now = int(time.time()) // 60 * 60
    for i, sym in enumerate(syms):
        if _stop.is_set():
            return
        m = market_of(sym)
        prov = MARKETS[m]["provider"]
        if not prov:   # the BVOL indexes: Vision's daily files only
            continue
        _st["catchup"] = f"{sym} ({i + 1}/{len(syms)})"
        try:
            if "klines" in s["datasets"] and not _foreign("backtest_1m_klines", m):
                last = _last_minute(sym)
                start = max(last + 60, now - 36 * 3600) if last else now - 36 * 3600
                first = start
                while start < now - 60 and not _stop.is_set():
                    rows = _rest(f"/klines?symbol={sym}&interval=1m&startTime={start * 1000}&endTime={(now - 1) * 1000}&limit=1000", prov)
                    rows = [r for r in rows if int(r[6]) < time.time() * 1000]   # closed bars only
                    if not rows:
                        break
                    _insert(_kline_rows(sym, rows), m)
                    start = int(rows[-1][0]) // 1000 + 60
                if start > first:
                    _aggregate(sym, datetime.fromtimestamp(first, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                               datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
            if "funding" in s["datasets"] and not _foreign("funding_rates", m) and (m == "um" or sym.endswith("_PERP")):
                r = _client().query(f"SELECT toUnixTimestamp(max(funding_time)) AS t FROM {_t('funding_rates', m)} WHERE symbol = {{s:String}}", {"s": sym})
                since = int(datetime.strptime(s["start"], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
                last = int(r[0]["t"]) if r and r[0]["t"] else since - 1
                rows = _rest(f"/fundingRate?symbol={sym}&startTime={(last + 1) * 1000}&limit=1000", prov)
                _insert({"funding_rates": [{
                    "symbol": sym, "funding_time": datetime.fromtimestamp(int(x["fundingTime"]) // 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:00"),
                    "funding_rate": float(x["fundingRate"]), "mark_price": float(x.get("markPrice") or 0)} for x in rows]}, m)
        except live.LiveError as e:
            _err(f"catch-up {sym}: {e}")
    _st["catchup"] = ""
    _ov_cache["v"] = None


# ------------------------------------------------------------------ live (websockets)
_liq: dict = {}   # (symbol, minute) -> [long_usd, long_count, short_usd, short_count]
_liq_lock = threading.Lock()


def _flush_liqs(force: bool = False) -> None:
    cur = int(time.time()) // 60 * 60
    with _liq_lock:
        done = {k: v for k, v in _liq.items() if force or k[1] < cur}
        for k in done:
            _liq.pop(k)
    if done:
        _insert_by_market("liquidations_1m", [{"symbol": k[0], "timestamp": datetime.fromtimestamp(k[1], timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                                               "long_usd": v[0], "long_count": v[1], "short_usd": v[2], "short_count": v[3]}
                                              for k, v in done.items()])


_fp: dict = {}   # (symbol, minute) -> {price: [buy, sell]} from the aggTrade streams
_sec: dict = {}  # (symbol, second) -> [open, high, low, close, volume, taker buy, trades]
_fp_lock = threading.Lock()


def _flush_fp(force: bool = False) -> None:
    cur = int(time.time()) // 60 * 60
    with _fp_lock:
        done = {k: v for k, v in _fp.items() if force or k[1] < cur}
        for k in done:
            _fp.pop(k)
        secs = {k: v for k, v in _sec.items() if force or k[1] < cur}
        for k in secs:
            _sec.pop(k)
    if secs:
        _insert_by_market("klines_1s", [{"symbol": k[0], "timestamp": datetime.fromtimestamp(k[1], timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                                         "open": v[0], "high": v[1], "low": v[2], "close": v[3], "volume": v[4], "taker_buy_volume": v[5],
                                         "trades": v[6]} for k, v in secs.items()])
    if done:
        _insert_by_market("footprint_1m", [{"symbol": k[0], "timestamp": datetime.fromtimestamp(k[1], timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                                            "price": p, "buy": bs[0], "sell": bs[1]} for k, lv in done.items() for p, bs in lv.items()])


_gen = {"n": 0, "key": ""}   # the streams' generation: a new universe starts new streams, the old ones end


def _stream(streams: list[str], syms: set, idx: int, gap, gen: int, url: str = STREAM) -> None:
    delay = 1
    alive = lambda: not _stop.is_set() and _gen["n"] == gen   # noqa: E731
    while alive():
        try:
            ws = WebSocket(f"{url}?streams={'/'.join(streams)}", timeout=90)
        except Exception as e:   # noqa: BLE001
            _err(f"stream {idx}: {e}")
            if _stop.wait(min(60, delay)):
                return
            delay *= 2
            continue
        delay = 1
        _st["live"]["connections"] += 1
        events.log("collector.ws", f"Binance websocket {idx} open ({len(streams)} streams)"
                   + (" again: the missed minutes are filled from the REST API" if _st["live"]["reconnects"] else ""),
                   level="info", stream=idx)
        try:
            while alive():
                m = json.loads(ws.recv())
                L = _st["live"]
                L["messages"] += 1
                L["last_message"] = int(time.time())
                d = m.get("data") or {}
                if d.get("e") == "kline" and d["k"].get("x"):
                    k = d["k"]
                    _insert(_kline_rows(k["s"], [[k["t"], k["o"], k["h"], k["l"], k["c"], k["v"], k["T"], k["q"], k["n"], k["V"], k["Q"]]]), market_of(k["s"]))
                    L["bars"] += 1
                elif d.get("e") == "aggTrade":
                    key = (d["s"], int(d["T"]) // 60000 * 60)
                    p, qty = float(d["p"]), float(d["q"])
                    with _fp_lock:
                        c = _fp.setdefault(key, {}).setdefault(p, [0.0, 0.0])
                        c[1 if d.get("m") else 0] += qty
                        b = _sec.get((d["s"], int(d["T"]) // 1000))
                        if b is None:
                            _sec[(d["s"], int(d["T"]) // 1000)] = [p, p, p, p, qty, 0.0 if d.get("m") else qty, int(d["l"]) - int(d["f"]) + 1]
                        else:
                            b[1], b[2], b[3] = max(b[1], p), min(b[2], p), p
                            b[4] += qty
                            b[5] += 0.0 if d.get("m") else qty
                            b[6] += int(d["l"]) - int(d["f"]) + 1
                    L["trades"] = L.get("trades", 0) + 1
                elif d.get("e") == "forceOrder":
                    o = d["o"]
                    if o["s"] in syms:
                        qty = float(o.get("z") or o["q"])
                        # COIN-M: contracts of a fixed USD size
                        usd = qty * contract_sizes().get(o["s"], 0.0) if market_of(o["s"]) == "cm" else float(o.get("ap") or o["p"]) * qty
                        key = (o["s"], int(o["T"]) // 60000 * 60)
                        with _liq_lock:
                            v = _liq.setdefault(key, [0.0, 0, 0.0, 0])
                            if o["S"] == "SELL":   # a long position closed by the liquidation engine
                                v[0] += usd
                                v[1] += 1
                            else:
                                v[2] += usd
                                v[3] += 1
                        L["liqs"] += 1
        except (WSClosed, OSError, ValueError) as e:
            _err(f"stream {idx} closed: {e}")
        except Exception as e:   # noqa: BLE001  (ClickHouse refused a write, an odd message: reconnect, never end)
            _err(f"stream {idx}: {type(e).__name__}: {e}")
        finally:
            _st["live"]["connections"] -= 1
            ws.close()
        _st["live"]["reconnects"] += 1
        gap.set()   # the minutes the stream missed: catch up from REST
        if _stop.wait(1 + idx % 5) or not alive():
            return


def _start_live(s: dict, syms: list[str], gap) -> None:
    key = json.dumps([sorted(syms), sorted(s["datasets"]), s["trades_symbols"], _markets(s)])
    if _gen["key"] == key and any(n.startswith("collector-ws") and t.is_alive() for n, t in _threads.items()):
        return
    _gen["n"] += 1
    _gen["key"] = key
    for n in [n for n in _threads if n.startswith("collector-ws")]:
        _threads.pop(n)   # they end at their next message (the generation changed)
    _st["live"]["streams"] = 0
    idx = 0
    for m in _markets(s):
        if not MARKETS[m]["stream"]:
            continue   # the BVOL indexes: no stream
        ms = [x for x in syms if market_of(x) == m]
        streams = []
        if "klines" in s["datasets"]:
            streams += [f"{x.lower()}@kline_1m" for x in ms]
        if "liquidations" in s["datasets"] and not _foreign("liquidations_1m", m) and ms:
            streams.append("!forceOrder@arr")
        if "trades" in s["datasets"] and not _foreign("footprint_1m", m):
            streams += [f"{x.lower()}@aggTrade" for x in s["trades_symbols"] if market_of(x) == m]
        _st["live"]["streams"] += len(streams)
        for i in range(0, len(streams), MAX_STREAMS):
            t = threading.Thread(target=_stream, args=(streams[i:i + MAX_STREAMS], set(syms), idx, gap, _gen["n"], MARKETS[m]["stream"]),
                                 daemon=True, name=f"collector-ws-{_gen['n']}-{idx}")
            idx += 1
            t.start()
            _threads[t.name] = t
            time.sleep(1)   # connections opened slowly (the per-IP connection limit)


# ------------------------------------------------------------------ the data source in the app
def _register(s: dict) -> None:
    """A data source per market on its database (BINANCE, BINANCECM, BVOL), unless one with that prefix exists."""
    from .. import datasources
    if not s["register_source"]:
        return
    notes = []
    for m in _markets(s):
        M = MARKETS[m]
        if _foreign("backtest_1m_klines", m):
            continue
        mine = next((x for x in datasources.sources(enabled_only=False) if x.cfg.get("name") == M["name"]), None)
        other = next((x for x in datasources.sources(enabled_only=False) if x.cfg.get("prefix") == M["prefix"] and x is not mine), None)
        if other:
            notes.append(f"not registered: a {M['prefix']} data source exists (point it at the collector's database to use it)")
            continue
        cfg = {"name": M["name"], "prefix": M["prefix"], "url": config.CH_URL, "user": config.CH_USER,
               "password": config.CH_PASSWORD, "database": _db(m),
               "tables": {"1m": "backtest_1m_klines", "1h": "backtest_1h_klines", "4h": "backtest_4h_klines", "1D": "backtest_1d_klines"},
               "columns": dict(datasources.DEFAULT_COLUMNS), "live": M["provider"] or "", "enabled": True, "recent": "",
               # the BVOL indexes have no order flow tables
               "flow": {k: "" for k in datasources.FLOW_TABLES} if m == "options" else {}}
        if mine:
            if mine.cfg.get("database") == _db(m) and mine.cfg.get("prefix") == M["prefix"]:
                continue   # registered: the user's changes to it in the editor stay (no save on every pass)
            cfg["id"] = mine.cfg.get("id")
        try:
            datasources.save(cfg)
            notes.append(f"registered as {M['prefix']}")
            if not mine:   # a new source: its symbols now, not when the symbol list expires
                from .. import market
                market.invalidate_symbols()
        except ValueError as e:
            notes.append(f"{M['prefix']} not registered: {e}")
    _st["source"] = "; ".join(notes)


# ------------------------------------------------------------------ the run
def _retention(s: dict) -> None:
    """The trades table keeps the days from trades_days ago on (a ClickHouse TTL: whole daily partitions dropped)."""
    key = (s["database"], s["trades_days"], tuple(_markets(s)))
    if _st.get("ttl") == key:
        return
    # whole days, as the backfill loads them (from the day trades_days ago): a day goes after its last one
    for m in _markets(s):
        if m == "options":
            continue
        for t in schema.DATASETS["trades"] + schema.DATASETS["book"]:
            if not _foreign(t, m):
                _client().execute(f"ALTER TABLE {_t(t, m)} MODIFY TTL toStartOfDay(timestamp) + INTERVAL {int(s['trades_days']) + 1} DAY")
    _st["ttl"] = key


def _end_streams() -> None:
    """Off, no licence (a refusal, expiry) or the terms withdrawn: the live streams end now (they check the
    generation), not at the next restart."""
    if _gen["key"]:
        _gen.update(n=_gen["n"] + 1, key="")


_STARTED = time.time()
_down = {"since": 0.0, "told": False}   # ClickHouse unreachable: since when, whether the Activity was told
STARTUP_GRACE = 180   # s: right after a start or an update ClickHouse may still be starting (no warning for that)


def _ch_down(e: Exception) -> bool:
    """A pass that failed because ClickHouse did not answer: said in words once (not every 30 s), and not at all while
    the engine has just started (an update restarts ClickHouse too; it takes longer to come up than the engine)."""
    if not (isinstance(e, ch.CHError) and str(e).startswith("Connection error")):
        return False
    now = time.time()
    _down["since"] = _down["since"] or now
    if not _down["told"] and now - _STARTED > STARTUP_GRACE:
        _down["told"] = True
        _err(f"ClickHouse does not answer at {config.CH_URL} ({str(e).removeprefix('Connection error: ')}); "
             "trying again every 30 s. If it lasts, check its container (docker compose ps clickhouse)")
    return True


def _ch_up() -> None:
    if _down["since"]:
        if _down["told"]:
            events.log("collector.resumed", f"Collector: ClickHouse answers again (after {int(time.time() - _down['since'])} s); "
                       "the missed minutes are filled from the exchange")
        _down.update(since=0.0, told=False)


_runs = {"n": 0}   # the run loop's generation: a loop from before a pause ends at its next pass (one loop at a time)


def _run(me: int = 0) -> None:
    gap = threading.Event()
    while not _stop.is_set() and _runs["n"] == me:
        s = settings()
        try:
            from .. import licence
            from .plugins import runner
            if not s["enabled"]:
                _st.update(state="off", error="")
                runner.stop_all()
                _end_streams()
            elif not (lc := licence.collect_status())["ok"]:
                _st.update(state="waiting", error=lc["error"], offline_until=0)
                runner.stop_all()
                _end_streams()
            elif not terms_accepted():
                _st.update(state="waiting", error="the collector's terms are not accepted yet")
                runner.stop_all()
                _end_streams()
            else:
                # offline_until: collecting while the cloud is unreachable, until then (the API serves nothing)
                if lc["offline_until"] and not _st["offline_until"]:
                    events.log("collector.offline", "The cloud is not reachable: the collector goes on until "
                               f"{time.strftime('%Y-%m-%d %H:%M', time.gmtime(lc['offline_until']))} UTC (the engine serves "
                               "nothing until its licence renews)", level="warn")
                _st.update(error="", started_at=_st["started_at"] or int(time.time()), offline_until=lc["offline_until"])
                if _st["state"] in ("off", "waiting", "error"):
                    _st["state"] = "starting"   # the first pass: tables, symbols, streams, then the Vision plan (minutes)
                _st["foreign"] = {t: why for t, why in schema.ensure(_client(), s["database"]).items() if why}
                _ch_up()
                for m in _markets(s):   # the other markets' databases
                    if m != "um":
                        _st["foreign"].update({f"{m}:{t}": why for t, why in schema.ensure(_client(), _db(m)).items() if why})
                for why in _st["foreign"].values():
                    _err(why)
                _retention(s)
                runner.sync(s)   # the source plugins: their own threads
                syms = universe(s)
                _st["symbols"] = syms
                _register(s)
                if s["live"]:
                    _start_live(s, syms, gap)
                elif _gen["key"]:
                    _gen.update(n=_gen["n"] + 1, key="")   # live turned off: the streams end
                if time.time() - _st["reconciled_at"] > 3600 or any(p not in _planned for p in _pairs(s, syms) if p[1] in vision.PATHS) \
                        or any(v != _mark(s, k[1]) for k, v in _planned.items()):
                    _backfill(s, syms)
                    _st["reconciled_at"] = int(time.time())
                if _stop.is_set() or _runs["n"] != me:
                    return
                _st["state"] = "catching up"
                catch_up(s, syms)
                _st["state"] = "live" if s["live"] else "idle"
                _repair_auto(s, syms)
                # every few minutes (or on a stream's reconnect): new Vision files (reconcile), the current bars'
                # aggregates, the minutes a stream missed
                for _ in range(60):
                    _flush_liqs()
                    _flush_fp()
                    if _stop.wait(5) or _wake.is_set() or _runs["n"] != me:
                        break
                    if gap.is_set():
                        gap.clear()
                        catch_up(s, syms)
                    if _ % 12 == 0:
                        now = datetime.now(timezone.utc)
                        for m in _markets(s):
                            if m != "options":   # the BVOL indexes change only with Vision's files
                                _aggregate(None, (now - timedelta(hours=26)).strftime("%Y-%m-%d %H:00:00"), now.strftime("%Y-%m-%d %H:%M:%S"), m)
                _wake.clear()
                continue
        except Exception as e:   # noqa: BLE001
            if _ch_down(e):
                _st.update(state="waiting", error="ClickHouse does not answer yet; trying again every 30 s")
            else:
                _st.update(state="error", error=str(e)[:300])
                _err(f"run: {e}")
                traceback.print_exc()
        _wake.wait(30)
        _wake.clear()


def _repair_auto(s: dict, syms: list[str]) -> None:
    """The hourly gap repair of Binance's markets (repair.py), in its own thread, once the backfill has nothing left:
    before that, the days Vision has not loaded yet would look like holes."""
    from . import repair
    if repair.mode(s, repair.BINANCE) == "auto" and not _st["queue"] and repair.due(repair.BINANCE):
        repair.kick(repair.BINANCE, repair.BinanceSource(s), [x for x in syms if MARKETS[market_of(x)]["provider"]])


def repair_now(source: str, symbol: str = "") -> dict:
    """A repair pass started from the engine's page (whole history; the symbol's, or every symbol's of the source)."""
    from . import repair
    from .plugins import runner
    s = settings()
    if not repair.repairable(source):
        raise ValueError("this source has no gap repair (market sessions: closed hours look like gaps)")
    if not s["enabled"] or _st["state"] in ("off", "waiting", "paused"):
        raise ValueError("the collector is not running")
    if source == repair.BINANCE:
        if _st["queue"] or _st["state"] == "backfilling":
            raise ValueError("the backfill is still loading Binance Vision's files: repair once it is done")
        syms = [x for x in (_st["symbols"] or []) if MARKETS[market_of(x)]["provider"]]
        src = repair.BinanceSource(s)
    else:
        cfg = plugin_cfg(s, source)
        if not cfg.get("enabled"):
            raise ValueError("this source is not on")
        syms = (runner.status().get(source) or {}).get("symbols") or runner.stored_symbols(source, cfg)
        src = repair.PluginSource(source, cfg)
    if symbol:
        if symbol not in syms:
            raise ValueError(f"{symbol} is not one of this source's symbols")
        syms = [symbol]
    if not repair.kick(source, src, syms, full=True, manual=True):
        raise ValueError("a repair of this source is running")
    return repair.status().get(source) or {"state": "running"}


def start_loop() -> None:
    if _threads.get("collector") and _threads["collector"].is_alive():
        return
    _stop.clear()
    _runs["n"] += 1
    t = threading.Thread(target=_run, args=(_runs["n"],), daemon=True, name="collector")
    t.start()
    _threads["collector"] = t


def stop() -> None:
    """Stops the run and the streams (pause); start_loop() resumes."""
    _stop.set()
    _runs["n"] += 1   # a loop still busy (a long download) ends when it comes back, even if started again meanwhile
    _wake.set()
    from .plugins import runner
    from . import repair
    runner.stop_all()
    repair.stop()
    for t in list(_threads.values()):
        t.join(timeout=10)
    _threads.clear()
    _flush_liqs(force=True)
    _flush_fp(force=True)
    _wake.clear()
    _st["state"] = "paused"


# ------------------------------------------------------------------ the dashboard's data
_ov_cache = {"at": 0.0, "v": None}


def overview() -> list[dict]:
    """Per table: symbols, first / last time, rows, disk, the live lag (cached 20 s)."""
    if _ov_cache["v"] is not None and time.time() - _ov_cache["at"] < 20:
        return _ov_cache["v"]
    out = []
    try:
        s = settings()
        for m in _markets(s) + [p for p in PLUGINS if (s.get("plugins") or {}).get(p, {}).get("enabled")]:
            db = _db(m)
            parts = {r["table"]: r for r in _client().query(
                "SELECT table, sum(rows) AS rows, sum(bytes_on_disk) AS bytes FROM system.parts WHERE active AND database = {d:String} GROUP BY table",
                {"d": db})}
            for t in schema.TABLES:
                if t in ("collector_files", "collector_gaps") or t not in parts:
                    continue
                tc = "funding_time" if t == "funding_rates" else "timestamp"
                r = _client().query(f"SELECT uniqExact(symbol) AS symbols, toUnixTimestamp(min({tc})) AS first, toUnixTimestamp(max({tc})) AS last FROM {_t(t, m)}")[0]
                # the table name as the dashboard shows it: the other markets' with their market
                out.append({"table": t if m == "um" else f"{m}:{t}", "market": m, "rows": int(parts[t]["rows"]), "bytes": int(parts[t]["bytes"]),
                            "symbols": int(r["symbols"]), "first": int(r["first"] or 0), "last": int(r["last"] or 0),
                            "lag": int(time.time()) - int(r["last"]) if r["last"] else None, "ours": not _foreign(t, m)})
    except ch.CHError as e:
        out = [{"error": str(e)[:200]}]
    _ov_cache.update(at=time.time(), v=out)
    return out


def coverage(symbol: str, days: int = 90, source: str = "") -> dict:
    """1m bars per day of a symbol (1440 = complete), the gap days, and for the gap repair (repair.py): the holes left
    and the minutes the source did not have either. source: "" / binance (the market from the symbol) or a plugin."""
    from . import repair
    if source in ("", repair.BINANCE):
        m, source = market_of(symbol), repair.BINANCE
    elif source in PLUGINS:
        m = source
    else:
        raise ValueError("source: binance or a source plugin")
    rows = _client().query(
        f"SELECT toString(toDate(timestamp)) AS day, count() AS n FROM {_t('backtest_1m_klines', m)} FINAL "
        f"WHERE symbol = {{s:String}} AND timestamp >= now() - INTERVAL {int(days)} DAY GROUP BY day ORDER BY day",
        {"s": symbol})
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    have = {r["day"]: int(r["n"]) for r in rows}
    rep = {"repairable": repair.repairable(source) and bool(MARKETS[m].get("provider") or MARKETS[m].get("plugin")),
           "source": source, "holes": 0, "missing": 0, "unfillable": 0}
    if not have:
        return {"symbol": symbol, "days": [], "gaps": [], **rep}
    first = min(have)
    d = datetime.strptime(first, "%Y-%m-%d")
    out, gaps = [], []
    while d.strftime("%Y-%m-%d") < today:
        k = d.strftime("%Y-%m-%d")
        n = have.get(k, 0)
        out.append({"day": k, "bars": n})
        if n < 1440:
            gaps.append(k)
        d += timedelta(days=1)
    out.append({"day": today, "bars": have.get(today, 0)})
    since = int(datetime.strptime(first, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    holes = [h for h in repair.find(m, symbol, since) if h[1] <= time.time() - repair.SETTLE]
    gone = [(a, b) for a, b in repair.known(m, symbol, "klines") if b > since]
    left = repair.subtract(holes, gone)
    rep.update(holes=len(left), missing=repair.minutes(left), unfillable=repair.minutes(gone))
    return {"symbol": symbol, "days": out, "gaps": gaps, **rep}


def refetch(symbol: str, start: str, end: str) -> int:
    """Forget the Vision files of a symbol between two days so they load again (and REST fills today)."""
    keys = [r["path"] for r in _client().query(f"SELECT path FROM {_t('collector_files')} FINAL WHERE path LIKE {{p:String}}",
                                                {"p": f"%/{symbol}/%"})]
    drop = []
    for k in keys:
        name = k.rsplit("/", 1)[-1]
        d = name.rsplit("-", 3)
        day = "-".join(d[-3:])[:10] if len(d) >= 3 and len(d[-1]) == 6 else "-".join(d[-2:])[:7] + "-01"
        if start[:7] <= day[:7] and day <= end:
            drop.append(k)
    for k in [k for k in _planned if k[0] == symbol]:
        _planned.pop(k)   # its history is listed again
    if drop:
        _client().insert(_t("collector_files"), [{"path": k, "etag": "", "rows": 0,
                                                 "loaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")} for k in drop])
    _wake.set()
    return len(drop)


def drop_data() -> list[str]:
    """Drops the collector's own tables of its databases (every market's; another ingestion's tables are never
    touched) and the data sources it registered on them."""
    from .. import datasources
    gone = []
    for m in MARKETS:
        db = _db(m)
        for r in _client().query("SELECT name, comment FROM system.tables WHERE database = {d:String}", {"d": db}):
            if r["comment"] == schema.MARK:
                _client().execute(f"DROP TABLE IF EXISTS {schema.q(db)}.{schema.q(r['name'])}")
                gone.append(r["name"] if m == "um" else f"{m}:{r['name']}")
        if m != "um":   # the USDT-M source stays (the main database is the engine's market data too)
            for x in datasources.sources(enabled_only=False):
                if str(x.cfg.get("name") or "").endswith("(collector)") and x.cfg.get("database") == db:
                    datasources.delete(x.cfg["id"])
    _ov_cache["v"] = None
    _st.pop("ttl", None)   # made again with the tables
    _planned.clear()
    return gone


def status() -> dict:
    s = settings()
    with _lock:
        st = json.loads(json.dumps(_st))
    from . import terms as _terms
    u = live.usage().get(PROVIDER) or {}
    from .plugins import runner
    from . import repair
    from .. import datasources
    # the collector's own data sources (where its data is read: the engine's page shows them with the collector)
    own = [{"prefix": x.prefix, "name": x.cfg.get("name"), "url": x.cfg.get("url"), "database": x.cfg.get("database"),
            "tables": len(x.cfg.get("tables") or {}), "live": x.cfg.get("live") or "", "enabled": bool(x.cfg.get("enabled")),
            "bundled": x.cfg.get("url", "").rstrip("/") == "http://clickhouse:8123"}
           for x in datasources.sources(enabled_only=False) if datasources.is_collector(x.cfg)]
    from . import ranges
    return {**st, "sources": own, "job": ranges.status(), "range_tables": {m: ranges.tables(m) for m in _markets(s)},
            "settings": _masked(s), "plugins": runner.status(), "repair": repair.status(), "terms_version": TERMS_VERSION, "terms": terms_accepted(), "terms_text": _terms.TEXT,
            "errors": list(_errors)[:20], "overview": overview() if st["state"] not in ("off",) else [],
            "budget": {"used": u.get("used", 0) if time.time() - u.get("at", 0) < 60 else 0,
                       "limit": live.PROVIDERS[PROVIDER]["weight_limit"], "ceiling": _ceiling(),
                       "backoff_until": int(u.get("until", 0))}}
