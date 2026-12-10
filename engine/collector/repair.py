"""Gap repair: the minutes missing inside a symbol's history, filled from the source's REST API.

Binance Vision's files and the live streams can leave holes: minutes a daily file does not have, minutes a stream
missed while newer bars were already written. The catch-up fills only after the newest bar, so nothing else fills
them. A repair pass, per source and symbol:
  1. finds the holes inside the 1m bars (between the first and the last bar; the newest minutes are left to the
     streams and the catch-up) and, where the source has funding, the missing settlements; the ranges the source did
     not have before are left out;
  2. fetches them from the source's REST API, several holes per request where they fit in one page (Binance:
     /klines and /fundingRate within the collector's share of the IP's weight; the other sources: their plugin,
     within its rate);
  3. writes what came back, aggregates 1h / 4h / 1D again over those windows, and records the minutes the source
     does not have either (an exchange outage, minutes without trades) in collector_gaps, so they are not asked again.

Each source has a mode: "auto" (the default, recommended: a pass every hour over the last days, the whole history
once a day) or "manual" (only from the engine's page: Coverage → Repair). Sources with market sessions (Alpaca,
Polygon, Yahoo) are not repaired: their closed hours and minutes without trades look like holes.
"""
import threading
import time
import traceback
from datetime import datetime, timezone

from . import core

MODES = ("auto", "manual")
EVERY = 3600              # an automatic pass at most this often (per source)
FULL_EVERY = 86400        # the whole history scanned this often; between, the last RECENT seconds
RECENT = 3 * 86400
SETTLE = 180              # the newest minutes: the streams' and the catch-up's
MAX_REQUESTS = 300        # per source and pass (the next pass goes on)
BINANCE = "binance"       # the main collector's markets (USDT-M, COIN-M; the BVOL indexes have no REST)

_lock = threading.Lock()
_st: dict = {}            # source -> status
_full: dict = {}          # (source, symbol) -> when its whole history was last scanned
_runs: dict = {}          # source -> {"t": Thread, "stop": Event}


def _ts(t: int) -> str:
    return datetime.fromtimestamp(int(t), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ------------------------------------------------------------------ ranges (half-open [a, b), UTC seconds)
def subtract(holes: list, known: list) -> list:
    """The holes without the known ranges (both sorted by start)."""
    out = []
    for a, b in holes:
        cur = a
        for x, y in known:
            if y <= cur or x >= b:
                continue
            if x > cur:
                out.append((cur, x))
            cur = max(cur, y)
            if cur >= b:
                break
        if cur < b:
            out.append((cur, b))
    return out


def windows(holes: list, span: int) -> list:
    """The holes grouped into fetch windows of at most `span` seconds: [(start, end, [holes in it])]; a hole longer
    than a window is split."""
    out: list = []
    for a, b in holes:
        while a < b:
            e = min(b, a + span)
            if out and e - out[-1][0] <= span:
                ws, _, hs = out[-1]
                out[-1] = (ws, e, hs + [(a, e)])
            else:
                out.append((a, e, [(a, e)]))
            a = e
    return out


def unfilled(holes: list, got) -> list:
    """The minutes of the holes the source did not return, as ranges."""
    got, out = set(got), []
    for a, b in holes:
        run = None
        for t in range(a, b, 60):
            if t in got:
                if run is not None:
                    out.append((run, t))
                    run = None
            elif run is None:
                run = t
        if run is not None:
            out.append((run, b))
    return out


def funding_holes(times: list) -> list:
    """Missing settlements: a step longer than 1.5 × the symbol's usual one (the median: 8 h, 4 h or 1 h)."""
    steps = sorted(b - a for a, b in zip(times, times[1:]) if b > a)
    if len(steps) < 2:
        return []
    usual = steps[len(steps) // 2]
    return [(a + 60, b) for a, b in zip(times, times[1:]) if b - a > 1.5 * usual]


def minutes(ranges: list) -> int:
    return sum((b - a) // 60 for a, b in ranges)


# ------------------------------------------------------------------ the tables
def find(m: str, sym: str, since: int) -> list:
    """The holes inside a symbol's 1m bars from `since` on (duplicates before a merge are 0 apart: not holes)."""
    rows = core._client().query(
        "SELECT toUInt32(p) + 60 AS a, toUInt32(t) AS b FROM (SELECT timestamp AS t, lagInFrame(timestamp) OVER "
        "(ORDER BY timestamp ASC ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS p "
        f"FROM {core._t('backtest_1m_klines', m)} WHERE symbol = {{s:String}} AND timestamp >= toDateTime({{f:String}})) "
        "WHERE toUInt32(p) > 0 AND toUInt32(t) - toUInt32(p) > 60 ORDER BY a", {"s": sym, "f": _ts(since)})
    return [(int(r["a"]), int(r["b"])) for r in rows]


def funding_times(m: str, sym: str) -> list:
    rows = core._client().query(f"SELECT DISTINCT toUInt32(funding_time) AS t FROM {core._t('funding_rates', m)} "
                                "WHERE symbol = {s:String} ORDER BY t", {"s": sym})
    return [int(r["t"]) for r in rows]


def known(m: str, sym: str, ds: str) -> list:
    """The ranges the source did not have when asked."""
    if core._foreign("collector_gaps", m):
        return []
    rows = core._client().query(
        f"SELECT toUInt32(start_time) AS a, toUInt32(end_time) AS b FROM {core._t('collector_gaps', m)} FINAL "
        "WHERE symbol = {s:String} AND dataset = {d:String} ORDER BY a", {"s": sym, "d": ds})
    return [(int(r["a"]), int(r["b"])) for r in rows]


def note(m: str, sym: str, ds: str, ranges: list) -> None:
    if ranges and not core._foreign("collector_gaps", m):
        now = _ts(time.time())
        core._client().insert(core._t("collector_gaps", m), [
            {"symbol": sym, "dataset": ds, "start_time": _ts(a), "end_time": _ts(b), "minutes": (b - a) // 60, "checked_at": now}
            for a, b in ranges])


# ------------------------------------------------------------------ the sources' REST
class _Out(Exception):
    """The pass's requests are used up: the next pass goes on."""


class Source:
    """How a source fetches a window: Binance's REST (USDT-M / COIN-M) or a plugin."""
    span = 1000 * 60
    floor = 0            # no 1m bars before this (sources that keep 1m only briefly)

    def __init__(self):
        self.requests = 0

    def count(self) -> None:
        if self.requests >= MAX_REQUESTS:
            raise _Out()
        self.requests += 1

    def market(self, sym: str) -> str | None: ...
    def has_funding(self, sym: str) -> bool: ...
    def klines(self, sym: str, a: int, b: int) -> list[int]: ...
    def funding(self, sym: str, a: int, b: int) -> list[int]: ...


class BinanceSource(Source):
    def __init__(self, s: dict):
        super().__init__()
        self.s = s

    def market(self, sym):
        m = core.market_of(sym)
        return None if not core.MARKETS[m]["provider"] or core._foreign("backtest_1m_klines", m) else m

    def has_funding(self, sym):
        m = core.market_of(sym)
        return "funding" in self.s["datasets"] and not core._foreign("funding_rates", m) and (m == "um" or sym.endswith("_PERP"))

    def klines(self, sym, a, b):
        self.count()
        m = core.market_of(sym)
        rows = core._rest(f"/klines?symbol={sym}&interval=1m&startTime={a * 1000}&endTime={(b - 1) * 1000}&limit=1000",
                          core.MARKETS[m]["provider"])
        rows = [r for r in rows if int(r[6]) < time.time() * 1000]
        if rows:
            core._insert(core._kline_rows(sym, rows), m)
        return [int(r[0]) // 1000 for r in rows]

    def funding(self, sym, a, b):
        self.count()
        m = core.market_of(sym)
        rows = core._rest(f"/fundingRate?symbol={sym}&startTime={a * 1000}&endTime={(b - 1) * 1000}&limit=1000",
                          core.MARKETS[m]["provider"])
        recs = [{"symbol": sym, "funding_time": _ts(int(x["fundingTime"]) // 1000 // 60 * 60), "funding_rate": float(x["fundingRate"]),
                 "mark_price": float(x.get("markPrice") or 0)} for x in rows]
        core._insert({"funding_rates": recs}, m)
        return [int(x["fundingTime"]) // 1000 for x in rows]


class PluginSource(Source):
    def __init__(self, pid: str, cfg: dict):
        super().__init__()
        from .plugins import PLUGINS
        self.pid, self.cfg, self.P = pid, cfg, PLUGINS[pid]
        self.span = self.P.page_minutes * 60
        self.floor = int(time.time()) - self.P.recent_1m + 3600 if self.P.recent_1m else 0

    def market(self, sym):
        return None if core._foreign("backtest_1m_klines", self.pid) else self.pid

    def has_funding(self, sym):
        return bool(self.P.capabilities().get("funding")) and "funding" in (self.cfg.get("datasets") or ["klines", "funding"]) \
            and not core._foreign("funding_rates", self.pid)

    def klines(self, sym, a, b):
        from .plugins import runner
        got, t = [], a
        while t < b:
            self.count()
            bars = [x for x in self.P.klines(self.cfg, sym, t, b) if t <= x[0] < b]
            if not bars:
                break
            core._insert({"backtest_1m_klines": runner._rows(sym, bars)}, self.pid)
            got += [x[0] for x in bars]
            t = bars[-1][0] + 60
        return got

    def funding(self, sym, a, b):
        from .plugins import runner
        self.count()
        rows = [r for r in self.P.funding(self.cfg, sym, a - 1) if a <= r[0] < b]
        if rows:
            core._insert({"funding_rates": [{"symbol": sym, "funding_time": _ts(t // 60 * 60), "funding_rate": f, "mark_price": 0.0}
                                            for t, f in rows]}, self.pid)
            runner.mark_prices(self.pid, sym)
        return [r[0] for r in rows]


def repairable(source: str) -> bool:
    if source == BINANCE:
        return True
    from .plugins import PLUGINS
    return source in PLUGINS and PLUGINS[source].repairable


def mode(s: dict, source: str) -> str:
    c = s if source == BINANCE else (s.get("plugins") or {}).get(source) or {}
    return c.get("repair") if c.get("repair") in MODES else "auto"


# ------------------------------------------------------------------ a pass
def _status(source: str, **kw) -> None:
    with _lock:
        _st.setdefault(source, {"state": "idle", "at": 0, "started_at": 0, "holes": 0, "filled": 0, "unfillable": 0,
                                "requests": 0, "more": False, "current": "", "error": "", "manual": False})
        _st[source].update(kw)


def run(source: str, src: Source, symbols: list[str], *, full: bool = False, stop: threading.Event | None = None,
        manual: bool = False) -> dict:
    """One repair pass over the symbols of a source; its counts."""
    stop = stop or threading.Event()
    now = int(time.time())
    top = now // 60 * 60 - SETTLE
    tot = {"holes": 0, "filled": 0, "unfillable": 0}
    _status(source, state="running", started_at=now, current="", error="", manual=manual, more=False, **tot, requests=0)
    try:
        for sym in symbols:
            if stop.is_set() or core._stop.is_set():
                break
            try:   # one symbol's failure (delisted, a 400) is noted; the others are repaired
                m = src.market(sym)
                if not m:
                    continue
                _status(source, current=sym)
                whole = full or now - _full.get((source, sym), 0) > FULL_EVERY
                holes = [(max(a, src.floor), min(b, top)) for a, b in find(m, sym, 0 if whole else now - RECENT)]
                holes = subtract([h for h in holes if h[0] < h[1]], known(m, sym, "klines"))
                tot["holes"] += len(holes)
                for ws, we, hs in windows(holes, src.span):
                    if stop.is_set():
                        break
                    got = src.klines(sym, ws, we)
                    miss = unfilled(hs, got)
                    note(m, sym, "klines", miss)
                    tot["filled"] += minutes(hs) - minutes(miss)
                    tot["unfillable"] += minutes(miss)
                    if got:
                        core._aggregate(sym, _ts(ws), _ts(we), m)
                    _status(source, requests=src.requests, **tot)
                if src.has_funding(sym):
                    fh = subtract(funding_holes(funding_times(m, sym)), known(m, sym, "funding"))
                    tot["holes"] += len(fh)
                    for a, b in fh:
                        if stop.is_set():
                            break
                        if not src.funding(sym, a, b):
                            note(m, sym, "funding", [(a, b)])
                if whole and not stop.is_set():
                    _full[(source, sym)] = now
            except _Out:
                raise
            except Exception as e:   # noqa: BLE001
                _status(source, error=f"{sym}: {e}"[:300])
        _status(source, state="idle", at=int(time.time()), current="", requests=src.requests, **tot)
    except _Out:
        _status(source, state="idle", at=int(time.time()), current="", more=True, requests=src.requests, **tot)
    except Exception as e:   # noqa: BLE001
        _status(source, state="error", at=int(time.time()), current="", error=str(e)[:300], requests=src.requests, **tot)
        core._err(f"repair {source}: {e}")
        traceback.print_exc()
    return tot


def due(source: str) -> bool:
    st = _st.get(source) or {}
    return st.get("state") != "running" and (st.get("more") or time.time() - st.get("at", 0) > EVERY)


def running(source: str) -> bool:
    r = _runs.get(source)
    return bool(r and r["t"].is_alive())


def kick(source: str, src: Source, symbols: list[str], *, full: bool = False, manual: bool = False) -> bool:
    """A pass in its own thread (one per source at a time); False when one is running."""
    with _lock:
        if running(source):
            return False
        ev = threading.Event()
        t = threading.Thread(target=run, args=(source, src, symbols), kwargs={"full": full, "stop": ev, "manual": manual},
                             daemon=True, name=f"collector-repair-{source}")
        _runs[source] = {"t": t, "stop": ev}
        t.start()
    return True


def stop(source: str | None = None) -> None:
    for k, r in list(_runs.items()):
        if source is None or k == source:
            r["stop"].set()


def status() -> dict:
    with _lock:
        return {k: dict(v) for k, v in _st.items()}
