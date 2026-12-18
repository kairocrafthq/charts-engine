"""Market data sources configured from the UI (admin only).

A source is a ClickHouse server + database + one OHLCV table per native timeframe + column mapping.
Symbols are exposed as PREFIX:SYMBOL (e.g. BINANCE:BTCUSDT) so several sources can coexist.
Passwords are stored encrypted (engine/secretbox.py: Fernet with SECRET_KEY, kept outside the data volume).
"""
import json
import os
import re
import threading
import time
import uuid

from . import ch, config, live, localstore, secretbox
from . import events


# App timeframes: id -> seconds (1M is nominal)
APP_TFS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200,
    "4h": 14400, "12h": 43200, "1D": 86400, "1W": 604800, "1M": 2592000,
}
# order flow / derivatives tables (engine/flow.py, backtester/bt/flow.py): kind -> default name, required columns.
# A source's `flow` maps a kind to its table; a missing kind uses the default name, "" turns the kind off.
FLOW_TABLES = {"taker": "klines_1m_flow", "metrics": "futures_metrics_5m", "funding": "funding_rates",
               "liq": "liquidations_1m", "footprint": "footprint_1m", "depth": "book_depth",
               "seconds": "klines_1s"}
FLOW_COLUMNS = {
    "taker": ("symbol", "timestamp", "taker_buy_volume"),
    "metrics": ("symbol", "timestamp", "oi", "oi_usd", "top_account_lsr", "top_position_lsr", "global_lsr"),
    "funding": ("symbol", "funding_time", "funding_rate", "mark_price"),
    "liq": ("symbol", "timestamp", "long_usd", "long_count", "short_usd", "short_count"),
    # takers' volume per minute and price (the collector's trades dataset, from aggTrades): footprint on history
    "footprint": ("symbol", "timestamp", "price", "buy", "sell"),
    # order book depth snapshots (the collector's book dataset, Vision bookDepth)
    "depth": ("symbol", "timestamp", "percentage", "notional"),
    # 1-second bars (the collector's trades): seconds charts with history
    "seconds": ("symbol", "timestamp", "open", "high", "low", "close", "volume", "taker_buy_volume"),
}


def flow_tables(cfg_flow) -> dict:
    """kind -> table name ("" = off) of a source's flow setting."""
    f = cfg_flow if isinstance(cfg_flow, dict) else {}
    return {k: str(f[k]).strip() if k in f and f[k] is not None else d for k, d in FLOW_TABLES.items()}


DEFAULT_COLUMNS = {"symbol": "symbol", "time": "timestamp", "open": "open", "high": "high",
                   "low": "low", "close": "close", "volume": "volume"}

# --------------------------------------------------------------------------- secret handling


# Passwords and keys: engine/secretbox.py (Fernet, the key outside the data volume)
encrypt = secretbox.encrypt
decrypt = secretbox.decrypt


# --------------------------------------------------------------------------- source object


MAX_ADDRESSES = 4   # one ClickHouse at several addresses: on the local network, over a VPN, Tailscale, a public name
_active: dict = {}  # source id -> (its addresses, the index in use, verified): kept when the sources are rebuilt (30 s)


def addresses(cfg: dict) -> list[dict]:
    """A source's addresses [{url, label}], the first preferred; an older source has its url only."""
    out = [a for a in (cfg.get("addresses") or []) if isinstance(a, dict) and a.get("url")]
    return out or ([{"url": cfg["url"], "label": ""}] if cfg.get("url") else [])


def _where(url: str, label: str) -> str:
    host = url.split("//", 1)[-1]
    return f"{label} ({host})" if label else host


class Source:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.id = cfg["id"]
        self.prefix = cfg["prefix"]
        self.db = cfg["database"]
        self.tables: dict = cfg["tables"]
        self.cols = {**DEFAULT_COLUMNS, **(cfg.get("columns") or {})}
        adr = addresses(cfg)
        urls = [_url(a["url"]).rstrip("/") for a in adr]
        self.client = ch.Failover(urls, cfg["user"], cfg.get("password", ""), labels=[a.get("label") or "" for a in adr],
                                  on_switch=self._switched, server=cfg.get("server") or "")
        keep = _active.get(self.id)
        if keep and keep[0] == urls:
            self.client.i, self.client.verified = keep[1], keep[2]
            self.client.url = self.client.clients[keep[1]].url
        self.live = cfg.get("live") or ""
        self.flow = flow_tables(cfg.get("flow"))
        self.plan = self._plan()

    def _switched(self, old: int, new: int, why: str) -> None:
        c = self.client
        _active[self.id] = ([x.url for x in c.clients], new, True)
        frm, to = _where(c.clients[old].url, c.labels[old]), _where(c.clients[new].url, c.labels[new])
        if why == "preferred":
            msg = f"{self.prefix}: back to ClickHouse at {to} (it answers again)"
        elif why == "the first that answers":
            msg = f"{self.prefix}: ClickHouse at {to} ({frm} does not answer)"
        else:
            msg = f"{self.prefix}: ClickHouse at {to} now: {frm} stopped answering ({why})"
        events.log("datasource.address", msg, source=self.prefix)

    @property
    def url(self) -> str:
        """The address in use (the one that answers)."""
        return self.client.url

    def table(self, tf: str) -> str:
        return f"{ch.quote_ident(self.db)}.{ch.quote_ident(self.tables[tf])}"

    def col(self, k: str) -> str:
        return ch.quote_ident(self.cols[k])

    def _plan(self) -> dict:
        """app tf -> (native tf, bucket SQL or None, seconds)"""
        native = {tf: APP_TFS[tf] for tf in self.tables if tf in APP_TFS}
        t = self.col("time")
        plan = {}
        for tf, sec in APP_TFS.items():
            if tf in native:
                plan[tf] = (tf, None, sec)
                continue
            base_sec = 86400 if tf == "1M" else sec
            cands = [(s, n) for n, s in native.items() if s < base_sec and base_sec % s == 0]
            if not cands:
                continue
            s, ntf = max(cands)
            if tf == "1W":
                bucket = f"toDateTime(toMonday({t}))"
            elif tf == "1M":
                bucket = f"toDateTime(toStartOfMonth({t}))"
            else:
                unit = "MINUTE" if sec < 3600 else "HOUR" if sec < 86400 else "DAY"
                k = sec // {"MINUTE": 60, "HOUR": 3600, "DAY": 86400}[unit]
                bucket = f"toStartOfInterval({t}, INTERVAL {k} {unit})"
            plan[tf] = (ntf, bucket, sec)
        return plan

    def public(self) -> dict:
        c = {k: v for k, v in self.cfg.items() if k != "password"}
        c["has_password"] = bool(self.cfg.get("password"))
        c["flow"] = self.flow
        c["timeframes"] = list(self.plan.keys())
        c["collector"] = is_collector(self.cfg)
        c["addresses"] = addresses(self.cfg)
        c["active"] = self.client.url
        return c


COLLECTOR_SUFFIX = " (collector)"   # the name the collector registers its sources by (engine/collector/core.py MARKETS)


def is_collector(cfg: dict) -> bool:
    """A source the collector registered and keeps (it finds it by this name): shown with the collector on the engine's
    page, not under the user's own ClickHouse servers."""
    return str(cfg.get("name") or "").endswith(COLLECTOR_SUFFIX)


# --------------------------------------------------------------------------- persistence + cache

_lock = threading.Lock()
_cache: dict = {"at": 0.0, "sources": None}


def _insert(row: dict) -> None:
    """The data source row, in the engine's local file."""
    localstore.upsert("datasources", [{"deleted": 0, "sort": 0, "enabled": 1, **row}])


def _load_rows() -> list[dict]:
    rows = sorted((r for r in localstore.rows("datasources") if not int(r.get("deleted") or 0)),
                  key=lambda r: (int(r.get("sort") or 0), r.get("name") or ""))
    return _decode_rows(rows)


def _decode_rows(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        try:
            pw = decrypt(r["password_enc"])
        except ValueError:
            pw = ""
        out.append({
            "id": r["id"], "name": r["name"], "prefix": r["prefix"], "url": r["url"], "user": r["user"],
            "password": pw, "database": r["database"], "tables": json.loads(r["tables"] or "{}"),
            "columns": json.loads(r["columns"] or "{}"), "live": r["live"], "recent": r.get("recent") or "",
            "flow": _json_obj(r.get("flow")), "categories": _json_obj(r.get("categories")), "enabled": bool(int(r["enabled"])), "sort": int(r["sort"]),
            "addresses": _json_list(r.get("addresses")), "server": r.get("server") or "",
        })
    return out


def _json_list(v) -> list:
    try:
        o = json.loads(v or "[]")
    except ValueError:
        return []
    return o if isinstance(o, list) else []


def _json_obj(v) -> dict:
    try:
        o = json.loads(v or "{}")
    except ValueError:
        return {}
    return o if isinstance(o, dict) else {}


def bootstrap_default() -> None:
    """First run: register the existing kline tables from .env as the BINANCE source."""
    if _load_rows():
        return
    tables = {}
    try:
        names = {r["name"] for r in ch.app.query(   # the market tables of CH_URL, not the app database
            "SELECT name FROM system.tables WHERE database = {d:String}", {"d": config.CH_MARKET_DB})}
        for tf, t in (("1m", "backtest_1m_klines"), ("5m", "backtest_5m_klines"), ("15m", "backtest_15m_klines"),
                      ("1h", "backtest_1h_klines"), ("4h", "backtest_4h_klines"), ("1D", "backtest_1d_klines")):
            if t in names:
                tables[tf] = t
    except ch.CHError:
        return
    if tables:
        save({"name": "Binance (ClickHouse)", "prefix": "BINANCE", "url": config.CH_URL, "user": config.CH_USER,
              "password": config.CH_PASSWORD, "database": config.CH_MARKET_DB, "tables": tables,
              "columns": DEFAULT_COLUMNS, "live": "binance-futures", "enabled": True,
              "recent": RECENT_DEFAULT if RECENT_DEFAULT in names else ""})


RECENT_DEFAULT = "live_1m_klines"


def sources(enabled_only: bool = True) -> list[Source]:
    with _lock:
        if _cache["sources"] is None or time.time() - _cache["at"] > 30:
            built = []
            for cfg in _load_rows():
                try:
                    built.append(Source(cfg))
                except Exception as e:  # bad config must not break the app
                    events.log("datasource.error", f"The data source {cfg.get('prefix')} could not be loaded: {e}", level="warn", source=cfg.get("prefix"))
            _cache["sources"], _cache["at"] = built, time.time()
        return [s for s in _cache["sources"] if s.cfg["enabled"] or not enabled_only]


def invalidate() -> None:
    with _lock:
        _cache["sources"] = None


def by_prefix(prefix: str) -> Source | None:
    return next((s for s in sources() if s.prefix == prefix), None)


def resolve(key: str) -> tuple[Source, str] | None:
    """'BINANCE:BTCUSDT' -> (source, 'BTCUSDT'). A bare symbol resolves against the first source."""
    if ":" in key:
        p, sym = key.split(":", 1)
        s = by_prefix(p)
    else:
        all_ = sources()
        s, sym = (all_[0] if all_ else None), key
    return (s, sym) if s else None


_PREFIX_RE = re.compile(r"^[A-Z0-9_]{1,20}$")


def _url(url: str) -> str:
    url = str(url).strip()
    if not re.match(r"^https?://", url):
        url = "http://" + url
    if not re.search(r":\d+/?$", url.split("//", 1)[1]):
        url = url.rstrip("/") + ":8123"
    return url


def _addresses_in(cfg: dict) -> list[dict]:
    """The addresses a form sent ([{url, label}], or its url alone), normalized: at most MAX_ADDRESSES, no repeats."""
    raw = cfg.get("addresses") if isinstance(cfg.get("addresses"), list) and cfg.get("addresses") else [{"url": cfg.get("url", "")}]
    out = []
    for a in raw:
        a = a if isinstance(a, dict) else {"url": a}
        if not str(a.get("url") or "").strip():
            continue
        u = _url(a["url"]).rstrip("/")
        if u in (x["url"] for x in out):
            continue
        out.append({"url": u, "label": str(a.get("label") or "").strip()[:30]})
    if len(out) > MAX_ADDRESSES:
        raise ValueError(f"At most {MAX_ADDRESSES} addresses for one ClickHouse")
    return out


def _password(cfg: dict, url: str | list[str]) -> str:
    """The password given; none: the source's stored one when every address and the user are unchanged (a stored
    password goes to no new address: adding one asks for it again), or for a new source on the engine's own
    ClickHouse (its URL and user) the engine's (as its default source uses)."""
    urls = [_url(u).rstrip("/") for u in ([url] if isinstance(url, str) else url)]
    pw = cfg.get("password")
    if pw is not None:
        return pw
    prev = next((s for s in sources(enabled_only=False) if s.id == cfg.get("id")), None) if cfg.get("id") else None
    if prev:   # the stored password goes only where it was stored for: the same server and user
        had = {_url(a["url"]).rstrip("/") for a in addresses(prev.cfg)}
        if (prev.cfg.get("user") or "default") != (cfg.get("user") or "default"):
            return ""
        new = [u for u in urls if u not in had]
        if new and prev.cfg.get("password"):
            raise ValueError(f"Type the password again: the saved one is not sent to a new address ({', '.join(new)})")
        return prev.cfg.get("password", "")
    if len(urls) == 1 and urls[0].rstrip("/") == _url(config.CH_URL).rstrip("/") \
            and (cfg.get("user") or "default") == (config.CH_USER or "default"):
        return config.CH_PASSWORD
    return ""


def save(cfg: dict) -> dict:
    prefix = str(cfg.get("prefix", "")).strip().upper()
    if not _PREFIX_RE.match(prefix):
        raise ValueError("Prefix must be 1-20 chars of A-Z 0-9 _")
    adr = _addresses_in(cfg)
    if not adr or not cfg.get("database"):
        raise ValueError("An address and the database are required")
    cfg = {**cfg, "url": adr[0]["url"], "addresses": adr}
    tables = {tf: str(t).strip() for tf, t in (cfg.get("tables") or {}).items() if tf in APP_TFS and str(t or "").strip()}
    if not tables and not cfg.get("live"):
        raise ValueError("Select a table for at least one timeframe (or a live provider)")
    columns = {**DEFAULT_COLUMNS, **{k: str(v).strip() for k, v in (cfg.get("columns") or {}).items() if str(v or "").strip()}}
    recent = str(cfg.get("recent") or "").strip()
    if tables or recent:
        try:
            check_tables({**cfg, "id": cfg.get("id")}, {**tables, **({"recent 1m": recent} if recent else {})}, columns)
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(f"Could not check the tables: {e}")
    flow = flow_tables(cfg.get("flow"))
    try:
        check_flow_tables(cfg, flow)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"Could not check the order flow tables: {e}")
    sid = cfg.get("id") or uuid.uuid4().hex
    others = [s for s in sources(enabled_only=False) if s.id != sid]
    if any(s.prefix == prefix for s in others):
        raise ValueError("This prefix is used by another source")
    url = adr[0]["url"]
    password = _password({**cfg, "id": sid if cfg.get("id") else None}, [a["url"] for a in adr])
    server = ""
    if len(adr) > 1:   # several addresses: one server (checked on the ones that answer now; the others when used)
        reach = _reach(ch.Failover([a["url"] for a in adr], str(cfg.get("user") or "default"), password,
                                   labels=[a["label"] for a in adr]))
        if not any(r["ok"] for r in reach):
            raise ValueError("No address answers: " + "; ".join(f"{_where(r['url'], r['label'])}: {r['error']}" for r in reach))
        server = _one_server(reach)
    _insert({
        "id": sid, "name": str(cfg.get("name") or prefix)[:100], "prefix": prefix, "url": url,
        "addresses": json.dumps(adr), "server": server,
        "user": str(cfg.get("user") or "default"), "password_enc": encrypt(password),
        "database": str(cfg["database"]), "tables": json.dumps(tables),
        "columns": json.dumps(columns),
        "live": cfg.get("live") if cfg.get("live") in live.PROVIDERS else "",
        "recent": recent, "flow": json.dumps(flow),
        # symbol -> market (stock / forex / commodity) for a source without a live provider (the collector's plugins)
        "categories": json.dumps({str(k)[:40]: v for k, v in (cfg.get("categories") or {}).items()
                                  if v in ("stock", "forex", "commodity", "crypto", "preipo")}),
        "enabled": int(cfg.get("enabled", True)), "sort": int(cfg.get("sort") or 0),
        "updated_at": f"{time.time():.3f}",
    })
    invalidate()
    return next(s.public() for s in sources(enabled_only=False) if s.id == sid)


def delete(sid: str) -> None:
    _insert({"id": sid, "name": "", "prefix": "", "url": "", "user": "", "password_enc": "",
             "database": "", "tables": "{}", "columns": "{}", "deleted": 1, "updated_at": f"{time.time():.3f}"})
    invalidate()


# --------------------------------------------------------------------------- discovery (setup wizard)

_TF_PATTERNS = [
    ("1m", r"(^|[_\-])1m(in)?([_\-]|$)"), ("3m", r"(^|[_\-])3m(in)?([_\-]|$)"), ("5m", r"(^|[_\-])5m(in)?([_\-]|$)"),
    ("15m", r"(^|[_\-])15m(in)?([_\-]|$)"), ("30m", r"(^|[_\-])30m(in)?([_\-]|$)"),
    ("1h", r"(^|[_\-])(1h|60m|hour|hourly)([_\-]|$)"), ("2h", r"(^|[_\-])2h([_\-]|$)"),
    ("4h", r"(^|[_\-])4h([_\-]|$)"), ("12h", r"(^|[_\-])12h([_\-]|$)"),
    ("1D", r"(^|[_\-])(1d|d1|day|daily)([_\-]|$)"), ("1W", r"(^|[_\-])(1w|week|weekly)([_\-]|$)"),
]
_COL_GUESS = {
    "symbol": ["symbol", "ticker", "pair", "instrument", "sym"],
    "time": ["timestamp", "time", "ts", "open_time", "datetime", "date", "t"],
    "open": ["open", "o"], "high": ["high", "h"], "low": ["low", "l"], "close": ["close", "c"],
    "volume": ["volume", "vol", "v", "base_volume", "quote_volume"],
}


def _client(cfg: dict) -> ch.Client:
    adr = _addresses_in(cfg)
    if not adr:
        raise ValueError("Enter the ClickHouse server's address")
    urls = [a["url"] for a in adr]
    return ch.Failover(urls, cfg.get("user") or "default", _password(cfg, urls) or "", timeout=15,
                       labels=[a["label"] for a in adr])


def _reach(c: "ch.Failover") -> list[dict]:
    """Every address: whether it answers from the engine, and which ClickHouse server it is."""
    out = []
    for k, x in enumerate(c.clients):
        try:
            try:
                sid = ch.server_id(x, ch.Failover.PROBE)
            except ch.CHError as e:   # a ClickHouse without serverUUID() (before 20.x): answers, identity unknown
                if str(e).startswith("Connection error"):
                    raise
                x._request("SELECT 1", timeout=ch.Failover.PROBE)
                sid = ""
            out.append({"url": x.url, "label": c.labels[k], "ok": True, "server": sid})
        except ch.CHError as e:
            out.append({"url": x.url, "label": c.labels[k], "ok": False, "error": str(e)[:200]})
    return out


def _one_server(reach: list[dict]) -> str:
    """The addresses that answer must be one ClickHouse server (the engine moves between them as if they were):
    another server's data would mix with this one's. Its serverUUID()."""
    ids = [r for r in reach if r["ok"]]
    first = ids[0]
    other = [r for r in ids[1:] if r["server"] != first["server"]]
    if other:
        raise ValueError(f"{', '.join(_where(r['url'], r['label']) for r in other)} is another ClickHouse server than "
                         f"{_where(first['url'], first['label'])}: the addresses of a source must reach the same server "
                         "(add another server as its own data source)")
    return first["server"]


def test_connection(cfg: dict) -> dict:
    c = _client(cfg)
    # every address: which answer from here (one is enough; the first that answers is used)
    reach = _reach(c)
    if not any(r["ok"] for r in reach):
        raise ValueError("No address answers: " + "; ".join(f"{_where(r['url'], r['label'])}: {r['error']}" for r in reach))
    _one_server(reach)
    ver = c.query("SELECT version() AS v")[0]["v"]
    dbs = [r["name"] for r in c.query(
        "SELECT name FROM system.databases WHERE name NOT IN ('system','INFORMATION_SCHEMA','information_schema') ORDER BY name")]
    # A data source only reads: a user that can also write is worth a warning (its password is stored here). Not for
    # the engine's own ClickHouse (CH_URL with CH_USER): the collector writes there.
    own = c.clients[0].url == _url(config.CH_URL).rstrip("/") and (cfg.get("user") or "default") == config.CH_USER
    return {"version": ver, "databases": dbs, "own": own, "can_write": None if own else _can_write(c), "addresses": reach}


_WRITE_GRANTS = re.compile(r"\bGRANT\b.*\b(ALL|INSERT|ALTER|CREATE|DROP|TRUNCATE|OPTIMIZE|SYSTEM|ACCESS MANAGEMENT)\b", re.I)


def _can_write(c: "ch.Client") -> bool | None:
    """True when the user may change data (readonly = 0 and a write grant), False when not, None when unknown."""
    try:
        if int(c.query("SELECT getSetting('readonly') AS r")[0]["r"]) > 0:
            return False
        grants = [next(iter(r.values())) for r in c.query("SHOW GRANTS")]
    except (ch.CHError, KeyError, IndexError, ValueError, StopIteration):
        return None
    return any(_WRITE_GRANTS.search(str(g)) for g in grants)


def _kind(engine: str) -> str:
    return {"View": "view", "MaterializedView": "materialized view", "Dictionary": "dictionary"}.get(engine, "table")


def check_tables(cfg: dict, tables: dict, columns: dict) -> None:
    """Every selected table or view must exist and have the mapped columns (raises ValueError)."""
    c = _client(cfg)
    rows = c.query(
        "SELECT table, name FROM system.columns WHERE database = {d:String} AND table IN {t:Array(String)}",
        {"d": cfg["database"], "t": sorted(set(tables.values()))})
    have: dict = {}
    for r in rows:
        have.setdefault(r["table"], set()).add(r["name"])
    need = [columns[k] for k in ("symbol", "time", "open", "high", "low", "close", "volume")]
    for tf, t in tables.items():
        if t not in have:
            raise ValueError(f"{tf}: table or view {cfg['database']}.{t} does not exist")
        missing = [x for x in need if x not in have[t]]
        if missing:
            raise ValueError(f"{tf}: {t} has no column {', '.join(missing)} (see the column mapping below)")


def check_flow_tables(cfg: dict, flow: dict) -> None:
    """An order flow table that exists must have its columns; a name other than the default must exist (the default
    names are used only when they exist, as before). Raises ValueError."""
    named = {k: t for k, t in flow.items() if t}
    if not named:
        return
    c = _client(cfg)
    rows = c.query(
        "SELECT table, name FROM system.columns WHERE database = {d:String} AND table IN {t:Array(String)}",
        {"d": cfg["database"], "t": sorted(set(named.values()))})
    have: dict = {}
    for r in rows:
        have.setdefault(r["table"], set()).add(r["name"])
    for k, t in named.items():
        if t not in have:
            if t != FLOW_TABLES[k]:
                raise ValueError(f"Order flow ({k}): table or view {cfg['database']}.{t} does not exist")
            continue
        missing = [x for x in FLOW_COLUMNS[k] if x not in have[t]]
        if missing:
            raise ValueError(f"Order flow ({k}): {t} has no column {', '.join(missing)}")


def discover(cfg: dict) -> dict:
    """List tables in the database with OHLCV-like columns, guessing timeframe + column mapping."""
    c = _client(cfg)
    rows = c.query(
        "SELECT table, name, type FROM system.columns WHERE database = {d:String} ORDER BY table, position",
        {"d": cfg["database"]})
    engines = {r["name"]: r["engine"] for r in c.query(
        "SELECT name, engine FROM system.tables WHERE database = {d:String}", {"d": cfg["database"]})}
    tables: dict = {}
    for r in rows:
        tables.setdefault(r["table"], []).append({"name": r["name"], "type": r["type"]})
    out = []
    for t, cols in tables.items():
        names = {x["name"].lower(): x["name"] for x in cols}
        mapping = {}
        for k, cands in _COL_GUESS.items():
            mapping[k] = next((names[c_] for c_ in cands if c_ in names), None)
        ohlc = all(mapping[k] for k in ("time", "open", "high", "low", "close"))
        tf = next((tf for tf, pat in _TF_PATTERNS if re.search(pat, t, re.I)), None)
        lower = {x["name"] for x in cols}
        flow = [k for k, need in FLOW_COLUMNS.items() if all(n in lower for n in need)]
        out.append({"table": t, "columns": cols, "mapping": mapping, "ohlc": ohlc, "tf_guess": tf,
                    "kind": _kind(engines.get(t, "")), "flow": flow})
    out.sort(key=lambda x: (not x["ohlc"], x["table"]))
    return {"tables": out, "timeframes": list(APP_TFS.keys()), "flow_tables": FLOW_TABLES, "flow_columns": FLOW_COLUMNS}
