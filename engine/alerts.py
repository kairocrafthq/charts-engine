"""Alerts: the evaluation loop. The alerts, their history and the deliveries live in the cloud (cloudrpc).

Alert kinds
  price      spec = {"price": float}
  drawing    spec = {"drawing_id": str}            (geometry is read live from the drawings)
  indicator  spec = {"type" (builtin name or "custom"), "script_id"?, "params", "plot",
                    "target": {"type": "value", "value": x} | {"type": "plot", "plot": k} | {"type": "price"}, "tz"}
             (price: the symbol's close / high / low against the series, e.g. the price crossing an SMA)
             Indicators are computed by the same JS as the browser (jsrunner -> Node worker).
  screener   spec = {"screen_id", "name"}, cond "entered": fires on each closed bar of the screen's timeframe
             when symbols newly match the saved screen (backtester service); symbol = "<source>:*"
  strategy   spec = {"strategy_id", "name", "symbols", "events": ["entry", "exit"], "sig", "started", "state"},
             cond "order": the saved strategy is run forward on the symbols like a paper-trading strategy (closed
             bars, backtest rules); fires on simulated entries and / or exits (TP / SL). state = per symbol
             {resume, last, open}; a change of the strategy (sig) or the symbols starts it again from now.
             symbol = the symbol, or "<source>:*" for several

Conditions: crossing, crossing_up, crossing_down, greater, less, entering, exiting (two-level targets),
            closed_above, closed_below (the close of a closed bar; the forming bar is skipped),
            signal (a custom plotshape() condition is true on the bar)
Timeframe : every alert is evaluated on bars of its own timeframe (the dialog defaults to the chart's)
Frequency : once (deactivates after firing) | once_per_bar

The engine re-evaluates every bar whose time >= alert.last_bar, so the newest (possibly still forming)
bar is checked on every pass; an alert fires at most once per bar (last_fired).
"""
import bisect
import json
import math
import threading
import time
import traceback

from . import flow, jsrunner, market, screener, store
from . import events
from .cloudrpc import account_fn, ready, user_fn

POLL_SECONDS = 20
# the loop's last pass (engine/health.py: the setup page's Status)
LAST = {"started": False, "at": 0.0, "ms": 0, "error": ""}
WARMUP_BARS = 600

CONDS = {"crossing", "crossing_up", "crossing_down", "greater", "less", "closed_above", "closed_below",
         "entering", "exiting", "signal", "entered", "order"}
CLOSED_CONDS = {"closed_above", "closed_below"}  # only bars that have closed
LINE_TOOLS = {"trend", "ray", "extended", "hline", "hray"}
ZONE_TOOLS = {"rect", "channel"}

COND_TEXT = {
    "crossing": "crossing", "crossing_up": "crossing up", "crossing_down": "crossing down",
    "greater": "greater than", "less": "less than", "closed_above": "closed above", "closed_below": "closed below",
    "entering": "entering channel", "exiting": "exiting channel",
    "signal": "signal", "entered": "new matches",
}

_COLS = ("id, symbol, tf, kind, cond, spec, frequency, message, channels, active, last_bar, last_fired, fired_count, "
         "toUnixTimestamp64Milli(created_at) AS created_ms, toUnixTimestamp64Milli(updated_at) AS updated_ms")


MAX_ALSO = 4
INDICATOR_KEYS = ("type", "params", "plot", "target", "name", "script_id", "tz", "src")


# --------------------------------------------------------------------------- geometry

class BarIndex:
    """Maps a time to a (fractional) bar index the way the chart does (drawings.js _barsIdx): the chart
    lays bars out by index, so a gap in the data takes no room on screen and a line drawn across it is
    straight in bar index, not in time. Before the first / after the last known bar, one bar per
    timeframe step."""

    def __init__(self, times: list[int], sec: int):
        self.t, self.sec = times, sec

    def __call__(self, t: float) -> float:
        ts, sec = self.t, self.sec
        n = len(ts)
        if not n:
            return t / sec
        if t <= ts[0]:
            return (t - ts[0]) / sec
        if t >= ts[-1]:
            return n - 1 + (t - ts[-1]) / sec
        hi = bisect.bisect_right(ts, t)
        lo = hi - 1
        return lo + (t - ts[lo]) / (ts[hi] - ts[lo])


def _interp(p0, p1, t, log=False, idx=None):
    """Price of the line through p0 and p1 at time t, in bar index space (idx, see BarIndex; plain time
    without it). On a log scale the line on screen is straight in log(price), so it is interpolated there
    (only when both prices are positive)."""
    x0, x1, x = (p0["t"], p1["t"], t) if idx is None else (idx(p0["t"]), idx(p1["t"]), idx(t))
    if x1 == x0:
        return None
    k = (x - x0) / (x1 - x0)
    if log and p0["p"] > 0 and p1["p"] > 0:
        return math.exp(math.log(p0["p"]) + (math.log(p1["p"]) - math.log(p0["p"])) * k)
    return p0["p"] + (p1["p"] - p0["p"]) * k


def drawing_levels(d: dict, t: int, log: bool = False, idx=None):
    """Return (lo, hi) for zone tools, (v, v) for line tools, or None if not defined at time t.
    log: the chart is on a log scale; idx: time -> bar index (BarIndex). Both make the level follow the
    line as it is drawn on screen."""
    tool, pts = d.get("tool"), d.get("points") or []
    st = d.get("style") or {}
    if tool in ("hline", "crossline") and pts:
        v = pts[0]["p"]; return (v, v)
    if tool == "hray" and pts:
        return (pts[0]["p"],) * 2 if t >= pts[0]["t"] else None
    if len(pts) < 2:
        return None
    p0, p1 = pts[0], pts[1]
    lo_t, hi_t = min(p0["t"], p1["t"]), max(p0["t"], p1["t"])
    if tool == "trend":
        # "Extend left / right" of the trend line: left / right on the chart, whatever the point order
        if (t < lo_t and not st.get("extendLeft")) or (t > hi_t and not st.get("extend")):
            return None
    elif tool == "ray":
        if (t - p0["t"]) * (p1["t"] - p0["t"]) < 0:
            return None
    elif tool == "rect":
        return (min(p0["p"], p1["p"]), max(p0["p"], p1["p"]))
    elif tool == "channel":
        if len(pts) < 3 or (t < lo_t and not st.get("extendLeft")) or (t > hi_t and not st.get("extend")):
            return None
        base = _interp(p0, p1, t, log, idx)
        at2 = _interp(p0, p1, pts[2]["t"], log, idx)
        if base is None or at2 is None:
            return None
        if log and base > 0 and at2 > 0 and pts[2]["p"] > 0:
            other = base * (pts[2]["p"] / at2)  # parallel on screen = constant ratio on a log scale
        else:
            other = base + (pts[2]["p"] - at2)
        return (min(base, other), max(base, other))
    elif tool != "extended":
        return None
    v = _interp(p0, p1, t, log, idx)
    return None if v is None else (v, v)


# --------------------------------------------------------------------------- evaluation

def _check(cond, prev_x, x, x_hi, x_lo, prev_lv, lv):
    """prev_x/x: value at previous/current bar (close or indicator); x_hi/x_lo: intrabar extremes.
    prev_lv/lv: (lo, hi) target levels."""
    if lv is None:
        return False
    lo, hi = lv
    if cond == "greater":
        return x > hi
    if cond == "less":
        return x < lo
    if cond == "closed_above":  # the caller only passes closed bars
        return x > hi
    if cond == "closed_below":
        return x < lo
    if prev_lv is None or prev_x is None:
        return False
    plo, phi = prev_lv
    if cond in ("crossing", "crossing_up") and prev_x < phi and x_hi >= hi:
        return True
    if cond in ("crossing", "crossing_down") and prev_x > plo and x_lo <= lo:
        return True
    inside_prev, inside = plo <= prev_x <= phi, lo <= x <= hi
    if cond == "entering":
        return not inside_prev and inside
    if cond == "exiting":
        return inside_prev and not inside
    return False


def _bars_dicts(rows):
    return [{"time": int(r[0]), "open": r[1], "high": r[2], "low": r[3], "close": r[4], "volume": r[5]} for r in rows]


def _smartfib_level(alert: dict, d: dict, drawings: dict, raw_bars, bars: list[dict]):
    """level(i) of a Smart Fib drawing's chosen level: computed with the chart's code (jsworker smartFibLevels) on
    the alert's bars, from the bar the fib was chosen on; None when it has no fib."""
    tf = alert["tf"]
    lines = [x["points"][0]["p"] for x in drawings.values()
             if x.get("tool") in ("hline", "hray") and x.get("points") and not x.get("hidden")]
    anchor = d.get("anchor") or {"t": d["points"][0]["t"], "p": d["points"][0]["p"]}
    req = {"kind": "smartfib", "tz": 0, "anchor": anchor, "tfSec": market.TIMEFRAMES[tf], "lines": lines,
           "update": (d.get("style") or {}).get("sfUpdate") is not False,
           "htf": {h: market.recent_bars(alert["symbol"], h, 1000) for h in _smartfib_htf(tf)}}
    # its own history: the top and the leg before it may lie before the bars this pass checks
    res = jsrunner.compute(req, market.recent_bars(alert["symbol"], tf, 1500))
    want = float(alert["spec"].get("level", 0.618))
    lv = next((x["price"] for x in res.get("levels") or [] if abs(x["r"] - want) < 1e-9), None)
    if lv is None or res.get("from") is None:
        return None
    frm = res["from"]
    return lambda i: (lv, lv) if bars[i]["time"] >= frm else None


def _smartfib_htf(tf: str) -> list[str]:
    """The higher timeframes Auto Smart Fib searches (smartfib.js htfFor): the first two at least 4× the chart's."""
    sec = market.TIMEFRAMES.get(tf, 0)
    return [t for t in ("15m", "1h", "4h", "1D", "1W") if t in market.TIMEFRAMES and market.TIMEFRAMES[t] >= 4 * sec][:2]


def script_symbol(raw: str, chart_symbol: str) -> str | None:
    """A symbol as a script names it ("BTCUSDT", "BINANCE:BTCUSDT", "binance:btcusdt") -> a symbol key of the market
    (as the browser's app.js resolveSymbol): the key itself, else by name, on the source the prefix names, else on the
    chart symbol's source, else the first."""
    s = str(raw).strip()
    syms = market.symbols()
    keys = [x["symbol"] for x in syms]
    if s in keys:
        return s
    low = s.lower()
    for k in keys:
        if k.lower() == low:
            return k
    pre, name = (s.split(":", 1)[0].lower(), s.split(":", 1)[1].upper()) if ":" in s else ("", s.upper())
    named = [x for x in syms if x["name"].upper() == name]
    if pre:
        for x in named:
            if x["source"].lower().startswith(pre):
                return x["symbol"]
    chart_src = chart_symbol.split(":", 1)[0] if ":" in chart_symbol else ""
    for x in named:
        if x["source"] == chart_src:
            return x["symbol"]
    return named[0]["symbol"] if named else None


def _indicator_plots(alert: dict, raw_bars: list[list], depth: int = 0) -> dict | None:
    spec = alert["spec"]
    req = {"params": spec.get("params") or {}, "tz": int(spec.get("tz", 0))}
    src = spec.get("src")
    if isinstance(src, dict) and depth < 5:   # its source is another indicator's plot (roadmap 30): that one first
        sp = _indicator_plots({**alert, "spec": {**src, "tz": spec.get("tz", 0)}}, raw_bars, depth + 1)
        if sp is None:
            return None
        if src.get("plot") not in sp:
            raise ValueError(f"the source indicator has no plot {src.get('plot')}")
        req["source"] = sp[src["plot"]]
    if spec.get("type") == "custom":
        sc = store.get_script(alert["user_id"], str(spec.get("script_id", "")))
        if not sc:
            return None
        tf = alert["tf"]
        env = {"tf": tf, "tfSec": market.TIMEFRAMES[tf], "tfSecs": market.TIMEFRAMES, "htf": {},
               "symbol": alert["symbol"], "tzOffset": int(spec.get("tz", 0))}
        req.update(kind="custom", code=sc["code"], env=env)
        for _ in range(4):
            res = jsrunner.compute(req, raw_bars)
            if not res.get("requests"):
                return res["plots"]
            for htf in res["requests"]:
                if str(htf).startswith("flow:"):   # derivative() data (the ChartScript function)
                    kind = htf[5:]
                    env.setdefault("flow", {})[kind] = (
                        {"takerBuy": [r[6] if len(r) > 6 else None for r in raw_bars]} if kind == "taker"
                        else flow.columns(alert["symbol"], tf, kind, raw_bars) if kind in flow.FIELDS
                        else None)
                    if env["flow"][kind] is None:
                        raise ValueError(f"derivative(): unknown data {kind}")
                    continue
                if str(htf).startswith("sym:"):   # another symbol's bars (request.security() of the v5 / v6 format)
                    raw, _, otf = str(htf)[4:].rpartition("@")
                    key = script_symbol(raw, alert["symbol"])
                    if not key:
                        raise ValueError(f'request.security(): the symbol "{raw}" is not available')
                    if otf not in market.TIMEFRAMES:
                        raise ValueError(f"request.security(): unknown timeframe {otf}")
                    env["htf"][htf] = market.recent_bars(key, otf, 1500)
                    continue
                if htf not in market.TIMEFRAMES:
                    raise ValueError(f"security(): unknown timeframe {htf}")
                env["htf"][htf] = market.recent_bars(alert["symbol"], htf, 1500)
        raise ValueError("security() data unavailable")
    req.update(kind="builtin", type=spec["type"])
    if spec["type"] in flow.DATA_TYPES:   # derivatives: ClickHouse + Binance REST after its newest row
        req["flow"] = flow.columns(alert["symbol"], alert["tf"], flow.DATA_TYPES[spec["type"]], raw_bars)
    if spec["type"] == "smartfib":   # leg starts and past support / resistance on the higher timeframes (smartfib.js)
        req["htf"] = {tf: market.recent_bars(alert["symbol"], tf, 1000) for tf in _smartfib_htf(alert["tf"])}
    return jsrunner.compute(req, raw_bars)["plots"]


def _user_view(uid: str) -> tuple[bool, str]:
    """The user's chart (the active workspace's layout): log scale?, timeframe. Lines are followed as drawn there."""
    try:
        layout = store.active_layout(uid)
    except Exception:
        layout = {}
    tf = layout.get("tf") if layout.get("tf") in market.TIMEFRAMES else "1h"
    return int(layout.get("scaleMode") or 0) == 1, tf


def _tester(alert: dict, bars: list[dict], drawings: dict, raw_bars=None, log: bool = False, idx=None):
    """One condition of an alert on these bars: test(i) -> the reason when it holds on bar i, else None.
    None when the alert's script or drawing is gone (the caller deactivates)."""
    spec, kind, cond = alert["spec"], alert["kind"], alert["cond"]
    never = lambda i: None   # noqa: E731
    if kind == "indicator":
        out = _indicator_plots(alert, raw_bars)
        if out is None:
            return None
        series = out.get(spec.get("plot"))
        if series is None:
            return never
        if cond == "signal":
            return lambda i: (f"{spec.get('plot')} signal on the bar of {_utc(bars[i]['time'])} (close {_v(bars[i]['close'])})"
                              if series[i] else None)
        tgt = spec.get("target") or {}
        if tgt.get("type") == "price":
            # the symbol's price against the series (close; crossing also intrabar, like a price alert)
            level = lambda i: None if series[i] is None else (series[i], series[i])  # noqa: E731
            xs = [b["close"] for b in bars]
            his = [b["high"] for b in bars]
            los = [b["low"] for b in bars]
        else:
            if tgt.get("type") == "plot":
                other = out.get(tgt.get("plot")) or [None] * len(bars)
                level = lambda i: None if other[i] is None else (other[i], other[i])  # noqa: E731
            else:
                v = float(tgt.get("value", 0))
                level = lambda i: (v, v)  # noqa: E731
            xs = series
            his = los = series
    else:
        xs = [b["close"] for b in bars]
        his = [b["high"] for b in bars]
        los = [b["low"] for b in bars]
        if kind == "price":
            v = float(spec["price"])
            level = lambda i: (v, v)  # noqa: E731
        else:
            d = drawings.get(spec.get("drawing_id"))
            if d is None:
                return None
            if d.get("tool") == "smartfib":
                level = _smartfib_level(alert, d, drawings, raw_bars, bars)
                if level is None:
                    return never
            else:
                level = lambda i: drawing_levels(d, bars[i]["time"], log, idx)  # noqa: E731

    def test(i):
        x = xs[i]
        if x is None:
            return None
        lv = level(i)
        if _check(cond, xs[i - 1], x, his[i], los[i], level(i - 1), lv):
            return _reason(alert, cond, bars[i], xs[i - 1], x, his[i], los[i], lv)
        return None
    return test


def _sub_alert(alert: dict, sub: dict) -> dict:
    """One of the extra conditions (spec.also) as an alert of its own kind, on the alert's symbol and timeframe."""
    return {**alert, "kind": sub.get("kind"), "cond": sub.get("cond"), "spec": sub}


def _evaluate(alert: dict, bars: list[dict], drawings: dict, raw_bars=None, log: bool = False, idx=None):
    """Return ([(bar_time, price)], new_last_bar). With extra conditions (spec.also) the alert fires on a
    bar where all of them (spec.join "all", the default) or any of them ("any") hold."""
    if len(bars) < 2:
        return [], alert["last_bar"]
    why = alert.setdefault("_why", [])   # reasons of the fires, in order (run_once adds them to the message)
    why.clear()
    start = next((i for i, b in enumerate(bars) if b["time"] >= alert["last_bar"]), len(bars))
    start = max(start, 1)
    also = [s for s in (alert["spec"].get("also") or []) if isinstance(s, dict)]
    conds = [alert, *[_sub_alert(alert, s) for s in also]]
    tests = []
    for c in conds:
        t = _tester(c, bars, drawings, raw_bars, log, idx)
        if t is None:
            return None, bars[-1]["time"]  # script or drawing deleted -> caller deactivates
        tests.append(t)
    any_ = alert["spec"].get("join") == "any"
    fired = []
    # "closed above / below": a bar counts once it has closed; the forming bar stays >= last_bar and is
    # evaluated again on a later pass, after its close
    closed = any(c["cond"] in CLOSED_CONDS for c in conds)
    closed_until = time.time() - market.TIMEFRAMES.get(alert["tf"], 60) if closed else None
    for i in range(start, len(bars)):
        if bars[i]["time"] == alert["last_fired"]:
            continue
        if closed_until is not None and bars[i]["time"] > closed_until:
            break
        rs = [t(i) for t in tests]
        hit = any(rs) if any_ else all(rs)
        if hit:
            fired.append((bars[i]["time"], bars[i]["close"]))
            why.append((" or " if any_ else " and ").join(r for r in rs if r))
            if alert["frequency"] == "once":
                break
    return fired, bars[-1]["time"]


def _v(x) -> str:
    return "—" if x is None else f"{x:.6g}"


def _utc(t) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(t)))


def _reason(alert, cond, bar, prev_x, x, hi, lo, lv) -> str:
    """The values behind a trigger, for the notification (spec.reason)."""
    spec, kind = alert["spec"], alert["kind"]
    tgt = spec.get("target") or {}
    lo_l, hi_l = lv if lv else (None, None)
    level = _v(lo_l) if lo_l == hi_l else f"{_v(lo_l)} … {_v(hi_l)}"
    if kind == "indicator" and tgt.get("type") != "price":
        subj = f"{spec.get('name') or spec.get('type')}.{spec.get('plot')}"
        other = f"{tgt.get('plot')} {level}" if tgt.get("type") == "plot" else level
        return (f"{subj} {COND_TEXT.get(cond, cond)} {other}: {subj} {_v(x)} (previous bar {_v(prev_x)}), "
                f"bar {_utc(bar['time'])}")
    what = (f"{spec.get('name') or spec.get('type')}.{spec.get('plot')}" if kind == "indicator" else
            f"the drawing ({spec.get('tool') or '?'})" if kind == "drawing" else "the level")
    return (f"price {COND_TEXT.get(cond, cond)} {what} at {level}: close {_v(x)} (previous bar {_v(prev_x)}), "
            f"high {_v(hi)}, low {_v(lo)}, bar {_utc(bar['time'])}")


def _default_message(alert):
    msg = _default_message1(alert)
    also = alert["spec"].get("also") or []
    if also:
        msg += f" {'or' if alert['spec'].get('join') == 'any' else 'and'} {len(also)} more condition{'s' if len(also) > 1 else ''}"
    return msg


def _default_message1(alert):
    spec = alert["spec"]
    c = COND_TEXT.get(alert["cond"], alert["cond"])
    if alert["kind"] == "screener":
        return f"Screen {spec.get('name', '')} ({alert['tf']}): new matches"
    if alert["kind"] == "strategy":
        what = " and ".join({"entry": "entries", "exit": "exits"}[e] for e in spec.get("events", []))
        return f"Strategy {spec.get('name', '')} ({alert['tf']}): {what} on {len(spec.get('symbols', []))} symbols"
    if alert["kind"] == "watchlist":
        return f"Watchlist {spec.get('name', '')} ({alert['tf']}): " + _default_message1(
            {**alert, "kind": "indicator", "symbol": "", "tf": "", "spec": spec.get("ind") or {}}).strip()
    if alert["kind"] == "price":
        return f"{alert['symbol']} {alert['tf']} price {c} {spec['price']}"
    if alert["kind"] == "drawing":
        return f"{alert['symbol']} {alert['tf']} drawing ({spec.get('tool', '')}) {c}"
    tgt = spec.get("target") or {}
    name = spec.get("name") or spec.get("type", "").upper()
    if tgt.get("type") == "price":
        return f"{alert['symbol']} {alert['tf']} price {c} {name}.{spec.get('plot')}"
    rhs = "" if alert["cond"] == "signal" else tgt.get("plot") if tgt.get("type") == "plot" else tgt.get("value")
    return f"{alert['symbol']} {alert['tf']} {name}.{spec.get('plot')} {c} {rhs}".strip()


_last_eval: dict = {}  # alert id -> last evaluation time (plan-based evaluation interval)


@account_fn
def engine_alerts(uids: list[str] | None = None) -> dict:
    """The active alerts the engine evaluates and their users' plan limits (all users on one host; on a User
    Engine the cloud passes the engine's users)."""
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


def _due_alerts(alerts_: list[dict], limits: dict) -> list[dict]:
    """Apply plan limits in the engine: evaluation interval and max active alerts per user
    (oldest alerts win if a user was downgraded below their current alert count)."""
    by_user: dict = {}
    for a in sorted(alerts_, key=lambda x: x["created_ms"]):
        by_user.setdefault(a["user_id"], []).append(a)
    now = time.time()
    due = []
    for uid, lst in by_user.items():
        lim = limits.get(uid)
        if lim is None:
            continue
        cap = lim.get("active_alerts")
        interval = lim.get("alert_interval_sec") or POLL_SECONDS
        for a in lst[:cap] if cap is not None else lst:
            if now - _last_eval.get(a["id"], 0) >= interval - 1:
                _last_eval[a["id"]] = now
                due.append(a)
    return due


_SLOPED = ("trend", "ray", "extended", "channel")
_HIST_TTL = 600
_hist_times: dict = {}  # (symbol, tf) -> (fetched_at, oldest time needed, ClickHouse bar times)
_indexes: dict = {}  # (symbol, tf) -> (built_at, oldest time covered, BarIndex)
_INDEX_TTL = 300
INDEX_RECENT_BARS = 500  # the chart starts with the exchange's latest 500 bars (REST default) + history


def _bar_index(symbol: str, tf: str, since: int) -> BarIndex | None:
    """Bar index of the chart the user looks at (timeframe tf): the exchange's latest bars plus the
    ClickHouse history before them, back to `since` (the oldest drawing point; at most market.MAX_LIMIT
    bars). Gaps in this data take no room on the chart, so the line crosses them in one bar. Latest
    bars come from the live provider's cache (incremental after the first call); the history is
    cached for a while."""
    sec = market.TIMEFRAMES[tf]
    try:
        recent = [int(r[0]) for r in market.recent_bars(symbol, tf, INDEX_RECENT_BARS)]
    except Exception as e:
        events.log("alerts.error", f"Alerts: the bars of {symbol} {tf} could not be indexed: {e}", level="warn", symbol=symbol, tf=tf)
        return None
    if not recent:
        return None
    first = recent[0]
    if since >= first:
        return BarIndex(recent, sec)
    key = (symbol, tf)
    c = _hist_times.get(key)
    if not c or time.time() - c[0] > _HIST_TTL or c[1] > since:
        want = min(market.MAX_LIMIT, int((first - since) / sec) + 2)
        try:
            hist = [int(r[0]) for r in market.bars(symbol, tf, first, want)]
        except Exception as e:
            events.log("alerts.error", f"Alerts: the history of {symbol} {tf} could not be read: {e}", level="warn", symbol=symbol, tf=tf)
            hist = []
        c = (time.time(), since, hist)
        _hist_times[key] = c
    return BarIndex([t for t in c[2] if t < first] + recent, sec)


def run_once() -> int:
    if not ready():   # a User Engine without a key
        return 0
    work = engine_alerts()
    if not work["alerts"]:
        return 0
    alerts_ = _due_alerts(work["alerts"], work["limits"])
    fired_total = _run_screener_alerts([a for a in alerts_ if a["kind"] == "screener"])
    fired_total += _run_strategy_alerts([a for a in alerts_ if a["kind"] == "strategy"])
    fired_total += _run_watchlist_alerts([a for a in alerts_ if a["kind"] == "watchlist"])
    groups: dict[tuple, list] = {}
    for a in alerts_:
        if a["kind"] not in ("screener", "strategy", "watchlist"):
            groups.setdefault((a["symbol"], a["tf"]), []).append(a)

    for (symbol, tf), group in groups.items():
        sec = market.TIMEFRAMES[tf]
        oldest = min(a["last_bar"] for a in group)
        # One request per (symbol, tf) group: bars since the oldest evaluated bar, plus indicator warmup.
        # The live provider keeps a bar cache, so after the first pass only the newest bars are fetched.
        has_ind = any(a["kind"] == "indicator" or any(s.get("kind") == "indicator" for s in a["spec"].get("also") or [])
                      for a in group)
        need = int((time.time() - oldest) / sec) + 2 if oldest else 2
        limit = max(10, min(1500, need + (WARMUP_BARS if has_ind else 2)))
        try:
            raw = market.recent_bars(symbol, tf, limit)
        except Exception as e:
            events.log("alerts.error", f"Alerts: the bars of {symbol} {tf} could not be read: {e}", level="warn", symbol=symbol, tf=tf)
            continue
        if not raw:
            continue
        bars = _bars_dicts(raw)

        drawings, view = {}, {}
        for a in group:
            if a["kind"] == "drawing" and a["user_id"] not in drawings:
                drawings[a["user_id"]] = {d["id"]: d for d in store.list_drawings(a["user_id"], symbol)}
                view[a["user_id"]] = _user_view(a["user_id"])

        # Sloped lines are straight in bar index on the user's chart (gaps take no room): map times the
        # same way, on the timeframe the user looks at. The index is kept for a few minutes (no extra
        # exchange request per pass); after its last bar it steps one bar per timeframe, as the chart.
        def index_for(a):
            d = drawings.get(a["user_id"], {}).get(a["spec"].get("drawing_id"))
            if a["kind"] != "drawing" or not d or d.get("tool") not in _SLOPED or not d.get("points"):
                return None
            key = (symbol, view[a["user_id"]][1])
            since = int(min(p["t"] for p in d["points"]))
            c = _indexes.get(key)
            if not c or c[1] > since or time.time() - c[0] > _INDEX_TTL:
                c = _indexes[key] = (time.time(), since, _bar_index(symbol, key[1], since))
            return c[2]

        for a in group:
            try:
                fired, new_last = _evaluate(a, bars, drawings.get(a["user_id"], {}), raw,
                                            log=view.get(a["user_id"], (False,))[0], idx=index_for(a))
            except Exception:
                traceback.print_exc()
                continue
            deactivate = fired is None
            fired = fired or []
            if not fired and new_last == a["last_bar"] and not deactivate:
                continue
            msg = a["message"] or _default_message(a)
            if fired and a["spec"].get("reason") and a.get("_why"):
                msg += "\nReason: " + "\n".join(a["_why"][-5:])
            reason = "the drawing was deleted" if a["kind"] == "drawing" else "the custom indicator was deleted"
            fired_total += _finish({**a, "tf": tf}, fired, new_last, deactivate, msg, symbol, {"reason": reason})
    return fired_total


def _finish(a: dict, fired: list, new_last: int, deactivate: bool, msg: str, symbol: str, payload: dict) -> int:
    """Record a pass of one alert (on the cloud when this is a User Engine)."""
    a = {k: v for k, v in a.items() if k != "_why"}
    if fired:
        events.log("alerts.fired", f"Alert fired: {symbol} {a.get('tf') or ''}".rstrip()
                   + (f" ({len(fired)} times)" if len(fired) > 1 else ""), alert=a.get("id"), symbol=symbol)
    return record_pass(a["user_id"], a, [list(x) for x in fired], new_last, deactivate, msg, symbol, payload)


STATEFUL = ("strategy", "watchlist")
MAX_WATCHLIST_FIRES = 100
STATE_KEYS = ("state", "sig", "started", "name")


@user_fn
def record_pass(uid: str, a: dict, fired: list, new_last: int, deactivate: bool, msg: str, symbol: str,
                payload: dict) -> int:
    """Record a pass of one alert: events, log, notifications, the alert row (skipped when the user changed the
    alert meanwhile). fired = [(bar_time, price)]."""
    # the stored alert, not the caller's copy (a User Engine only says which alert and version it evaluated)
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


BROWSER_KINDS = ("price", "drawing", "indicator")
MAX_BROWSER_FIRES = 20


def _run_screener_alerts(lst: list[dict]) -> int:
    """Screener alerts: one screen run per (user, screen) and pass; fires on a new closed bar with new matches."""
    total = 0
    for a in lst:
        sc = screener.get_screen(a["user_id"], a["spec"].get("screen_id", ""))
        if not sc:
            total += _finish(a, [], a["last_bar"], True, a["message"] or _default_message(a), a["symbol"],
                             {"reason": "the saved screen was deleted"})
            continue
        sec = market.TIMEFRAMES.get(sc["spec"].get("tf") or "", 0)
        if a["last_bar"] and sec and time.time() < a["last_bar"] + 2 * sec:
            continue   # no newer bar can have closed yet: no screen run (the backtester is shared with backtests)
        spec = sc["spec"]
        u = spec.get("universe") or {}
        if u.get("type") == "watchlist":   # a saved screen keeps the list's id only: its symbols now, from the cloud
            wl = next((w for w in store.list_watchlists(a["user_id"]) if w["id"] == u.get("id")), None)
            if not wl:
                total += _finish(a, [], a["last_bar"], True, a["message"] or _default_message(a), a["symbol"],
                                 {"reason": "the screen's watchlist was deleted"})
                continue
            spec = {**spec, "universe": {**u, "symbols": [x for x in wl["symbols"] if not str(x).startswith("###")]}}
        try:
            res = screener.run(a["user_id"], spec, timeout=60)
        except Exception as e:
            events.log("alerts.error", f"A screener alert could not be checked: {e}", level="error", alert=a["id"])
            continue
        t = res.get("time")
        if not t or t <= a["last_bar"]:
            continue
        new = [r for r in res["rows"] if r["entered"]]
        a = {**a, "tf": sc["spec"]["tf"], "spec": {**a["spec"], "name": sc["name"]}}
        names = ", ".join(r["symbol"].rpartition(":")[2] for r in new[:30]) + (f" and {len(new) - 30} more" if len(new) > 30 else "")
        msg = (a["message"] + "\n" if a["message"] else "") + f"Screen {sc['name']} ({a['tf']}): {len(new)} new: {names}"
        fired = [(t, new[0]["close"])] if new else []
        total += _finish(a, fired, t, False, msg, new[0]["symbol"] if new else a["symbol"],
                         {"title": f"Screen {sc['name']}", "symbols": [r["symbol"] for r in new]})
    return total


def _strategy_sig(strategy: dict) -> str:
    """A digest of the whole strategy (its rules are not stored again in plain text next to the encrypted strategy)."""
    import hashlib   # noqa: PLC0415
    return "h1:" + hashlib.sha256(json.dumps(strategy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _same_strategy(strategy: dict, sig) -> bool:
    """The stored signature is this strategy's: the digest, or (alerts saved before the digest) the strategy's JSON."""
    return sig == _strategy_sig(strategy) or sig == json.dumps(strategy, sort_keys=True, separators=(",", ":"))


def _px(x) -> str:
    return "—" if x is None else f"{x:.6g}"


STRATEGY_EVERY = 15          # seconds between two runs of one strategy alert (a step is cheap without a new bar)
_strategy_eval: dict = {}


def _run_strategy_alerts(lst: list[dict]) -> int:
    """Strategy alerts: the saved strategy stepped forward on the alert's symbols (backtester /paper, like paper
    trading); fires on simulated entries and / or exits on closed bars."""
    total, now = 0, time.time()
    for a in lst:
        if now - _strategy_eval.get(a["id"], 0) < STRATEGY_EVERY - 1:
            continue
        _strategy_eval[a["id"]] = now
        sp = a["spec"]
        stg = screener.get_strategy(a["user_id"], sp.get("strategy_id", ""))
        if not stg:
            total += _finish(a, [], a["last_bar"], True, a["message"] or _default_message(a), a["symbol"],
                             {"reason": "the saved strategy was deleted"})
            continue
        strategy = stg["spec"]["strategy"]
        sig = _strategy_sig(strategy)
        # the strategy was edited (the signature is the whole strategy, its timeframe too): start again from now. Not
        # on the alert's own tf: the cloud keeps the one it was made with, so comparing it reset the alert every pass
        if not _same_strategy(strategy, sp.get("sig")):
            sp = {**sp, "sig": sig, "started": int(now), "state": {}}
        sp = {**sp, "sig": sig}   # an older plain-text signature becomes the digest
        a = {**a, "tf": strategy["tf"]}
        sp = {**sp, "name": stg["name"]}
        try:
            src = screener._source(sp["symbols"][0].rpartition(":")[0])
            state = sp.get("state") or {}
            res = screener.bt("/paper", {"source": screener.source_cfg(src), "strategy": strategy,
                                         "symbols": [x.rpartition(":")[2] for x in sp["symbols"]],
                                         "state": {k: [v.get("resume"), v.get("last")] for k, v in state.items() if v.get("resume")},
                                         "start": sp["started"], "size": stg["spec"].get("size") or 1000}, timeout=120,
                                        uid=a["user_id"])["symbols"]
        except Exception as e:
            events.log("alerts.error", f"A strategy alert could not be checked: {e}", level="error", alert=a["id"])
            continue
        hits, new_state, changed, last = [], {}, False, a["last_bar"]
        want = set(sp.get("events") or [])
        side = lambda x: "Long" if x > 0 else "Short"
        for name, r in res.items():
            old = state.get(name, {})
            st = r.get("status")
            if st not in ("ok", "gap"):   # skip (no new bar), waiting for the first bar, no data: nothing to store
                new_state[name] = old
                continue
            changed = True
            last = max(last, int(r.get("last_ts") or 0))
            if st == "ok":
                prev = old.get("open") or {}
                for t in r["trades"]:
                    if "entry" in want and t["entry_ts"] != prev.get("entry_ts"):
                        hits.append((t["entry_ts"], t["entry_px"], f"{side(t['side'])} entry {name} at {_px(t['entry_px'])}"
                                       f" · stop {_px(t.get('stop'))} · TP {_px(t.get('tp'))}"))
                    if "exit" in want:
                        hits.append((t["exit_ts"], t["exit_px"], f"{side(t['side'])} exit {name} at {_px(t['exit_px'])} "
                                       f"({(t.get('reason') or '').upper() or 'exit'}): {t['net']:+.2f}"))
                op = r.get("open")
                if op and "entry" in want and op["entry_ts"] != prev.get("entry_ts"):
                    hits.append((op["entry_ts"], op["entry_px"], f"{side(op['side'])} entry {name} at {_px(op['entry_px'])}"
                                   f" · stop {_px(op.get('stop'))} · TP {_px(op.get('tp'))}"))
                new_state[name] = {"resume": r["resume"], "last": r["last_ts"],
                                   "open": {"side": op["side"], "entry_ts": op["entry_ts"]} if op else None}
            elif st == "gap" and not old.get("open"):
                new_state[name] = {**old, "resume": r["last_ts"], "last": r["last_ts"]}
            else:
                new_state[name] = old
        if not changed and sp == a["spec"]:
            continue
        hits.sort(key=lambda e: e[0])
        a = {**a, "spec": {**sp, "state": new_state}}
        head = f"Strategy {sp['name']} ({a['tf']})"
        lines = [e[2] for e in hits]
        msg = (a["message"] + "\n" if a["message"] else "") + head + ": " + (
            "\n".join(lines[:20]) + (f"\n… and {len(lines) - 20} more" if len(lines) > 20 else ""))
        fired = [(hits[-1][0], hits[-1][1])] if hits else []
        sym = a["symbol"]
        if hits and len(sp["symbols"]) > 1:
            first = hits[-1][2].split(" ")[2]
            sym = next((x for x in sp["symbols"] if x.rpartition(":")[2] == first), sym)
        total += _finish(a, fired, last, False, msg, sym, {"title": head, "events": lines})
    return total


WATCHLIST_MAX = 300   # symbols evaluated per watchlist alert


_wl_polled: dict = {}   # (alert id, symbol) -> when its bars were last fetched


def _run_watchlist_alerts(lst: list[dict]) -> int:
    """Watchlist alerts: the alert's indicator condition on every symbol of the watchlist, each symbol
    with its own last bar / last fire (spec.state); one event and one notification per symbol and bar."""
    total = 0
    for a in lst:
        sp, tf = a["spec"], a["tf"]
        wl = next((w for w in store.list_watchlists(a["user_id"]) if w["id"] == sp.get("watchlist_id")), None)
        if not wl:
            total += _finish(a, [], a["last_bar"], True, a["message"] or _default_message(a), a["symbol"],
                             {"reason": "the watchlist was deleted"})
            continue
        sec = market.TIMEFRAMES[tf]
        state, fires, gone = dict(sp.get("state") or {}), [], False
        # each symbol at most every sec / 10 (20 s on 1m, 90 s on 15m, 2 min from 20m up): a large list on a long
        # timeframe does not spend the exchange's rate limit (shared with the chart and the collector) every 20 s
        every = min(120, max(20, sec / 10))
        if len(_wl_polled) > 20000:   # deleted alerts' entries
            _wl_polled.clear()
        for sym in [x for x in wl["symbols"] if not x.startswith("###")][:WATCHLIST_MAX]:   # not the section headers
            if time.time() - _wl_polled.get((a["id"], sym), 0) < every:
                continue
            _wl_polled[(a["id"], sym)] = time.time()
            last_bar, last_fired = (state.get(sym) or [a["last_bar"], -1])[:2]
            need = int((time.time() - last_bar) / sec) + 2 if last_bar else 2
            try:
                raw = market.recent_bars(sym, tf, max(10, min(1500, need + WARMUP_BARS)))
            except Exception as e:   # noqa: BLE001
                events.log("alerts.error", f"A watchlist alert could not check {sym}: {e}", level="error", alert=a["id"], symbol=sym)
                continue
            if not raw:
                continue
            sub = {**a, "kind": "indicator", "symbol": sym, "spec": sp.get("ind") or {}, "last_bar": last_bar,
                   "last_fired": last_fired, "frequency": "once_per_bar"}
            try:
                fired, new_last = _evaluate(sub, _bars_dicts(raw), {}, raw)
            except Exception:
                traceback.print_exc()
                continue
            if fired is None:
                gone = True
                break
            if fired:
                t, p = fired[-1]
                why = sub.get("_why") or []
                head = a["message"] or f"{sym.rpartition(':')[2]} {tf}: " + _default_message1(
                    {**sub, "symbol": "", "tf": ""}).strip()
                fires.append({"symbol": sym, "t": int(t), "p": float(p),
                              "msg": head + (f"\nReason: {why[-1]}" if sp.get("reason") and why else "") + f"\nWatchlist {wl['name']}"})
                last_fired = int(t)
            state[sym] = [int(new_last), int(last_fired)]
        if gone:
            total += _finish(a, [], a["last_bar"], True, a["message"] or _default_message(a), a["symbol"],
                             {"reason": "the custom indicator was deleted"})
            continue
        state = {k: v for k, v in state.items() if k in set(wl["symbols"])}
        if not fires and state == (sp.get("state") or {}):
            continue
        a = {**a, "spec": {**sp, "state": state, "name": wl["name"]}}
        new_last = max([a["last_bar"]] + [v[0] for v in state.values()])
        total += _finish(a, [], new_last, False, a["message"] or _default_message(a), a["symbol"],
                         {"title": f"Watchlist {wl['name']}", "fires": fires})
    return total


def start_engine() -> None:
    def loop():
        LAST["started"] = True
        while True:
            t = time.time()
            try:
                run_once()
                LAST.update(error="")
            except Exception as e:  # keep the engine alive on transient DB errors
                events.log("alerts.error", f"The alert check failed (tried again in {POLL_SECONDS} s): {e}", level="error")
                LAST.update(error=str(e)[:200])
            LAST.update(at=time.time(), ms=int((time.time() - t) * 1000))
            time.sleep(POLL_SECONDS)
    threading.Thread(target=loop, name="alert-engine", daemon=True).start()
