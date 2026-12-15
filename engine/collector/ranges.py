"""A time range of the collector's tables, deleted or filled (the engine page: Market Data Collector → Delete or fill
a range). One job at a time, in its own thread, beside the backfill; its progress in status()["job"].

  - Delete: the chosen tables' rows of [from, to] (whole UTC days, `to` included), for every symbol or a list. Then,
    as chosen each time, either left empty (the gap repair is told the minutes are gone on purpose, so it does not ask
    the exchange for them again; the files of those days stay marked loaded, so the backfill does not load them again;
    the live streams and the catch-up of the last 36 h still write the newest minutes) or filled again at once (a fill
    of the same tables and days).
  - Fill: the days of [from, to] the chosen tables do not have, from Binance Vision, into those tables only, whatever
    the History from and the datasets settings say. 1h / 4h / 1D are built from the 1m bars (no file of their own).
    Liquidations have no history on Vision (the live streams only): not fillable.

Only the collector's own tables (made by it: schema.MARK), never another ingestion's.
"""
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone

from . import core, schema, vision

TIME_COL = {"funding_rates": "funding_time"}
# table -> the Vision dataset whose files it is loaded from (per market: the options market's 1m bars are BVOL's)
SOURCE = {"backtest_1m_klines": "klines", "klines_1m_flow": "klines", "funding_rates": "funding", "futures_metrics_5m": "metrics",
          "footprint_1m": "trades", "klines_1s": "trades", "book_depth": "book"}
LIVE_ONLY = ("liquidations_1m",)
BOOKKEEPING = ("collector_files", "collector_gaps")
# a table whose rows the gap repair checks (its collector_gaps dataset): left empty on purpose, it is told so
REPAIRED = {"backtest_1m_klines": "klines", "funding_rates": "funding"}

_job: dict = {"v": None}
_lock = threading.Lock()
_cancel = threading.Event()


def _ours(market: str) -> set:
    """The market database's tables the collector made (their comment carries its mark): read from ClickHouse each
    time, never assumed. A table of the same name another ingestion made is not one of them, and a table not made yet
    is not either."""
    try:
        rows = core._client().query("SELECT name, comment FROM system.tables WHERE database = {d:String}", {"d": core._db(market)})
    except Exception:   # noqa: BLE001 (ClickHouse unreachable: nothing to offer)
        return set()
    return {r["name"] for r in rows if r.get("comment") == schema.MARK}


def tables(market: str = "um") -> list[dict]:
    """The market's tables a range can be deleted from or filled (the collector's own, made already): name, whether
    a fill can load it, from what."""
    out, ours = [], _ours(market)
    for t in schema.TABLES:
        if t in BOOKKEEPING or t not in ours:
            continue
        if market == "options" and t not in schema.DATASETS["bvol"]:
            continue
        src = "bvol" if market == "options" and t == "backtest_1m_klines" else SOURCE.get(t)
        out.append({"table": t, "fill": t not in LIVE_ONLY, "from": "1m bars" if t in schema.AGG else
                    ("live streams only" if t in LIVE_ONLY else f"Vision {src}")})
    return out


def status() -> dict | None:
    with _lock:
        return dict(_job["v"]) if _job["v"] else None


def cancel() -> None:
    _cancel.set()


def _days(start: str, end: str) -> tuple[str, str]:
    """[from 00:00, the day after `to` 00:00) of two YYYY-MM-DD days, checked."""
    try:
        a = datetime.strptime(start[:10], "%Y-%m-%d")
        b = datetime.strptime(end[:10], "%Y-%m-%d")
    except ValueError:
        raise ValueError("From and to: days as YYYY-MM-DD") from None
    if b < a:
        raise ValueError("To is before from")
    return a.strftime("%Y-%m-%d 00:00:00"), (b + timedelta(days=1)).strftime("%Y-%m-%d 00:00:00")


def _check(market: str, names: list[str], symbols: list[str], fill: bool) -> tuple[list[str], list[str]]:
    if market not in core.MARKETS or core.MARKETS[market].get("plugin"):
        raise ValueError("market: um, cm or options")
    ok = {t["table"]: t for t in tables(market)}
    names = list(dict.fromkeys(str(n) for n in names))
    if not names:
        raise ValueError("Choose at least one table")
    bad = [n for n in names if n not in ok]
    if bad:
        raise ValueError(f"Not a table of the collector's: {', '.join(bad)}")
    if fill and (live := [n for n in names if not ok[n]["fill"]]):
        raise ValueError(f"{', '.join(live)}: no history to fill from (the live streams only)")
    symbols = sorted({str(s).strip().upper() for s in symbols if str(s).strip()})
    if any(core.market_of(s) != market for s in symbols):
        raise ValueError(f"Symbols of the {market} market only")
    if fill and not symbols and any(SOURCE.get(n) in ("trades", "book") for n in names):
        raise ValueError(f"Trades and order book: a list of at most {core.MAX_TRADES_SYMBOLS} symbols (their files are large)")
    if fill and len(symbols) > core.MAX_TRADES_SYMBOLS and any(SOURCE.get(n) in ("trades", "book") for n in names):
        raise ValueError(f"Trades and order book: at most {core.MAX_TRADES_SYMBOLS} symbols")
    return names, symbols


def _start(kind: str, fn, **info) -> dict:
    with _lock:
        if _job["v"] and _job["v"]["state"] not in ("done", "error", "cancelled"):
            raise ValueError("Another delete or fill is running: wait for it, or cancel it")
        _cancel.clear()
        _job["v"] = {"kind": kind, "state": "starting", "started": int(time.time()), "files": 0, "files_done": 0,
                     "files_failed": 0, "rows_deleted": 0, "eta": None, "error": "", **info}

    def run():
        try:
            fn()
            _set(state="cancelled" if _cancel.is_set() else "done", ended=int(time.time()))
        except Exception as e:   # noqa: BLE001
            traceback.print_exc()
            _set(state="error", error=str(e)[:300], ended=int(time.time()))
        core._ov_cache["v"] = None
        from .. import market as _market
        _market.invalidate_symbols()

    threading.Thread(target=run, daemon=True, name=f"collector-{kind}").start()
    return status()


def _set(**kw) -> None:
    with _lock:
        if _job["v"]:
            _job["v"].update(kw)


def _sym_cond(symbols: list[str]) -> str:
    return " AND symbol IN {syms:Array(String)}" if symbols else ""


# ------------------------------------------------------------------ delete
def delete(market: str, names: list[str], symbols: list[str], start: str, end: str, refill: bool) -> dict:
    names, symbols = _check(market, names, symbols, fill=False)
    a, b = _days(start, end)
    fillable = [n for n in names if n not in LIVE_ONLY]
    if refill and fillable:   # checked now, not after the rows are gone (e.g. trades for every symbol)
        _check(market, fillable, symbols, fill=True)

    def job():
        c = core._client()
        _set(state="deleting")
        p = {"a": a, "b": b, "syms": symbols}
        touched: dict = {}   # table -> the symbols it had rows of in the range (the gap repair's notes)
        for n in names:
            tc = TIME_COL.get(n, "timestamp")
            where = f"{tc} >= toDateTime({{a:String}}) AND {tc} < toDateTime({{b:String}}){_sym_cond(symbols)}"
            if n in REPAIRED and not refill:
                touched[n] = [r["symbol"] for r in c.query(f"SELECT DISTINCT symbol FROM {core._t(n, market)} WHERE {where}", p)]
            cnt = int(c.query(f"SELECT count() AS n FROM {core._t(n, market)} WHERE {where}", p)[0]["n"])
            if cnt:
                c.execute(f"DELETE FROM {core._t(n, market)} WHERE {where}", p)
            with _lock:
                _job["v"]["rows_deleted"] += cnt
            if _cancel.is_set():
                return
        if refill and fillable:
            _fill_job(market, fillable, symbols, a, b)
        else:   # left empty on purpose: the gap repair does not ask the exchange for these minutes again
            from . import repair
            ta, tb = int(datetime.strptime(a, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()), \
                int(datetime.strptime(b, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
            for n, syms in touched.items():
                for s in syms:
                    repair.note(market, s, REPAIRED[n], [(ta, tb)])

    return _start("delete", job, market=market, tables=names, symbols=symbols, start=start[:10], end=end[:10], refill=bool(refill))


# ------------------------------------------------------------------ fill
def fill(market: str, names: list[str], symbols: list[str], start: str, end: str) -> dict:
    names, symbols = _check(market, names, symbols, fill=True)
    a, b = _days(start, end)
    if b[:10] > (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d"):
        raise ValueError("To is in the future")
    return _start("fill", lambda: _fill_job(market, names, symbols, a, b), market=market, tables=names, symbols=symbols,
                  start=start[:10], end=end[:10])


def _present(market: str, table: str, symbols: list[str], a: str, b: str) -> set:
    """(symbol, day) the table has rows of in [a, b)."""
    tc = TIME_COL.get(table, "timestamp")
    rows = core._client().query(
        f"SELECT symbol, toString(toDate({tc})) AS d FROM {core._t(table, market)} WHERE {tc} >= toDateTime({{a:String}}) "
        f"AND {tc} < toDateTime({{b:String}}){_sym_cond(symbols)} GROUP BY symbol, d", {"a": a, "b": b, "syms": symbols})
    return {(r["symbol"], r["d"]) for r in rows}


def _fill_job(market: str, names: list[str], symbols: list[str], a: str, b: str) -> None:
    days = []
    d = datetime.strptime(a[:10], "%Y-%m-%d")
    while d.strftime("%Y-%m-%d 00:00:00") < b:
        days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # dataset -> its chosen tables (the files to load); the 1h / 4h / 1D chosen are built from the 1m bars after
    by_ds: dict = {}
    for n in names:
        if n in schema.AGG:
            continue
        ds = "bvol" if market == "options" and n == "backtest_1m_klines" else SOURCE[n]
        by_ds.setdefault(ds, []).append(n)
    # every symbol: the collector's universe (only when files are to be loaded: 1h / 4h / 1D alone need none)
    syms = symbols or ([x for x in core.universe(core.settings()) if core.market_of(x) == market] if by_ds else [])
    _set(state="checking")
    # (symbol, dataset) -> the days a chosen table of it lacks
    missing: dict = {}
    for ds, tbs in by_ds.items():
        have = [_present(market, t, symbols, a, b) for t in tbs]
        for x in syms:
            lack = {day for day in days if day < today and any((x, day) not in h for h in have)}
            if lack:
                missing[(x, ds)] = lack
    if _cancel.is_set():
        return
    # the files covering those days (listed side by side)
    _set(state="listing", listed=0, to_list=len(missing))
    files: list = []
    fl = threading.Lock()

    def lister(key):
        x, ds = key
        try:
            got = vision.files(ds, x, a[:10], b[:10], market)
        except Exception as e:   # noqa: BLE001
            core._err(f"fill: listing {ds} {x}: {e}")
            got = []
        need = []
        for f in got:
            if f["period"] == "daily":
                hit = f["start"] in missing[key]
            else:   # a month: any of its days missing
                hit = any(day[:7] == f["start"][:7] for day in missing[key])
            if hit:
                need.append((ds, x, f))
        with fl:
            files.extend(need)
        with _lock:
            _job["v"]["listed"] += 1

    core._pool(sorted(missing), core.LIST_PARALLEL, lister, stop=_cancel)
    if _cancel.is_set():
        return
    files.sort(key=lambda it: (it[1], it[0], it[2]["start"]))
    _set(state="loading", files=len(files), started_load=int(time.time()))

    def loader(it):
        ds, x, f = it
        try:
            core._load_file(ds, x, f, only=set(by_ds[ds]) | ({n for n in names if n in schema.AGG}))
            with _lock:
                _job["v"]["files_done"] += 1
        except Exception as e:   # noqa: BLE001
            with _lock:
                _job["v"]["files_failed"] += 1
            core._err(f"fill: {f['key'].rsplit('/', 1)[-1]}: {e}")
        with _lock:
            j = _job["v"]
            n, spent = j["files_done"] + j["files_failed"], time.time() - j["started_load"]
            j["eta"] = int(time.time() + spent / n * (j["files"] - n)) if n >= 5 and spent >= 10 and j["files"] > n else None

    core._pool(files, core.settings()["parallel"], loader, stop=_cancel)
    if _cancel.is_set():
        return
    agg = {n for n in names if n in schema.AGG}
    if agg:   # 1h / 4h / 1D of the range from the 1m bars (also where no file was needed)
        _set(state="aggregating")
        for x in (symbols or [None]):
            core._aggregate(x, a, b, market, tables=agg)
    # filled on purpose: the minutes the gap repair was told were gone may be asked again
    gone = {REPAIRED[n] for n in names if n in REPAIRED}
    if gone and not core._foreign("collector_gaps", market):
        core._client().execute(
            f"DELETE FROM {core._t('collector_gaps', market)} WHERE start_time < toDateTime({{b:String}}) AND end_time > toDateTime({{a:String}}) "
            f"AND dataset IN {{ds:Array(String)}}{_sym_cond(symbols)}", {"a": a, "b": b, "ds": sorted(gone), "syms": symbols})
