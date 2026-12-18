"""Paper trading: strategies of the backtest engine run forward on new closed bars, on a paper account.

Each paper strategy trades a list of symbols with the engine's rules (signal at a bar's close, fill at the next
open, one position per symbol, stop / take-profit) and its properties (like the strategy tester): order size (a
fixed amount, or a % of the account balance at the entry; the initial capital is not used here), commission and
slippage per side, extra slippage of stop exits (for the strategy's own record; the account applies its own fees). The backtester returns each trade's return
per 1 of size (`ret`); the size of a trade is fixed at its entry and stored with it. The engine loop
asks the backtester to advance every active strategy (POST /paper) with its state per symbol:
    {symbol: {resume, last, open, last_close, status}}
`resume` is the first bar whose signal is not yet acted on (the signal bar of the open position, or the last
processed bar). Closed trades go to the cloud (record_step); the open position is kept in the state and
marked to the last close. Changing the strategy or the symbols starts a new run; earlier runs' trades are kept.

A strategy trades on one of the user's paper accounts (engine/trading.py; `account_id`, empty = the first one) with a
leverage: each entry is a market fill on the account at the strategy's entry price (refused, and skipped, when the
account's available balance is short), each exit closes that quantity at the exit price. The account applies its own
fees, margin and liquidation; a % of equity is a % of the account's balance at the entry. The account part of an open
position is kept in the state (`acct`: entry_ts, side, qty, usd). Pausing, restarting, deleting or moving the strategy
to another account closes its open positions on the account at the last price.
"""
import sys
import threading
import time
import traceback

from . import cloudrpc, datasources, screener, trading
from . import events
from .cloudrpc import account_fn, ready, user_fn

POLL_SECONDS = 15
MAX_NAME = 80

_COLS = ("id, name, source, strategy, symbols, size, props, channels, active, run, started_at, state, account_id, leverage, "
         "toUnixTimestamp64Milli(created_at) AS created_ms, toUnixTimestamp64Milli(updated_at) AS updated_ms")


@user_fn
def get_paper(uid: str, pid: str) -> dict | None:
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


def account_of(uid: str, p: dict) -> dict:
    """The paper account the strategy trades on (its own, else the user's first)."""
    accs = trading.ensure_accounts(uid)
    return next((a for a in accs if a["id"] == p.get("account_id")), accs[0])


# --------------------------------------------------------------------------- engine

def _fmt(x: float) -> str:
    return f"{x:.6g}"


UNIT = 1000.0   # the size the backtester computes with; trades are rescaled to their own size


def _costs(props: dict) -> dict:
    return {"fee": props["fee"] / 100, "slip": props["slip"] / 100, "stop_slip": props["stop_slip"] / 100}


# fills made on the account whose pass was not recorded yet (record_step failed: an outage): (paper id, run, symbol,
# entry time, "open" | "close") -> the account position. The next pass finds them and does not fill again.
_filled: dict = {}


def step(p: dict, uid: str) -> None:
    src = datasources.by_prefix(p["source"])
    if not src:
        return
    props = p["props"]
    names = [s.rpartition(":")[2] for s in p["symbols"]]
    state = {s.rpartition(":")[2]: v for s, v in p["state"].items()}
    res = screener.bt("/paper", {"source": screener.source_cfg(src), "strategy": p["strategy"], "symbols": names,
                                 "state": {k: [v.get("resume"), v.get("last")] for k, v in state.items() if v.get("resume")},
                                 "start": p["started_at"], "size": UNIT, "costs": _costs(props)}, timeout=120)["symbols"]
    if all(r.get("status") in ("skip", None) for r in res.values()):
        return
    # the user changed the strategy meanwhile: nothing is traded on the account
    cur = get_paper(uid, p["id"])
    if not cur or cur["updated_ms"] != p["updated_ms"] or not cur["active"]:
        return
    acc = account_of(uid, p)
    aid, tag, lev = acc["id"], f"paper:{p['id']}", p["leverage"]

    def size_at(entry_ts: int) -> float:
        """The position value of an entry: a fixed amount or a % of the account's balance now."""
        if props["sizing"] == "fixed":
            return props["size"]
        a = next((x for x in trading.accounts(uid) if x["id"] == aid), None)
        return max(0.0, a["balance"] if a else 0.0) * props["size"] / 100

    def open_on_account(key: str, side: int, px: float, entry_ts: int) -> dict:
        done = _filled.get((p["id"], p["run"], key, entry_ts, "open"))
        if done:   # filled in a pass whose record_step failed: not filled twice
            return done
        usd = size_at(entry_ts)
        try:
            qty = trading.strategy_open(uid, aid, key, side, usd, lev, px, tag)
            acct = {"entry_ts": entry_ts, "side": side, "qty": qty, "usd": usd}
            _filled[(p["id"], p["run"], key, entry_ts, "open")] = acct
            return acct
        except trading.TradeError as e:
            events.append(f"Skipped {'long' if side > 0 else 'short'} {key} on {acc['name']}: {e}")
            return {"entry_ts": entry_ts, "side": side, "qty": 0, "usd": 0, "error": str(e)}

    new_state, new_trades, events = {}, [], []
    tf = p["strategy"].get("tf")
    pending = []   # (name, r) with status ok: trades are sized in the order of their entries
    for name, r in res.items():
        if r.get("status") == "ok":
            pending.extend((t["entry_ts"], name, t) for t in r["trades"])
    for _, name, t in sorted(pending, key=lambda x: x[0]):
        key = f"{src.prefix}:{name}"
        # on the account: close the position it holds for this entry, or (opened and closed between two passes) both
        acct = (state.get(name) or {}).get("acct")
        if not acct or acct.get("entry_ts") != t["entry_ts"]:
            acct = open_on_account(key, t["side"], t["entry_px"], t["entry_ts"])
        if acct.get("qty") and (p["id"], p["run"], key, t["entry_ts"], "close") not in _filled:
            trading.strategy_close(uid, aid, key, acct["side"], acct["qty"], t["exit_px"], tag, t.get("reason") or "close")
            _filled[(p["id"], p["run"], key, t["entry_ts"], "close")] = acct
        sz = acct.get("usd") or 0.0
        net = t["ret"] * sz
        new_trades.append({"user_id": uid, "paper_id": p["id"], "run": p["run"], "symbol": key, "side": t["side"],
                           "entry_time": t["entry_ts"], "exit_time": t["exit_ts"], "entry_price": t["entry_px"],
                           "exit_price": t["exit_px"], "net": net, "size": sz, "reason": t.get("reason", ""),
                           "stop": t.get("stop"), "tp": t.get("tp")})
        events.append(f"Closed {'long' if t['side'] > 0 else 'short'} {key} at {_fmt(t['exit_px'])} "
                      f"({(t.get('reason') or 'exit').upper()}): {net:+.2f}")
    for name, r in res.items():
        key = f"{src.prefix}:{name}"
        old = state.get(name, {})
        st = r.get("status")
        if st in ("skip", None):
            new_state[key] = old
            continue
        if st == "ok":
            op = r.get("open")
            acct = None
            if op:
                # the account position of this entry: kept while the same position is open, else opened now
                old_acct = old.get("acct")
                if old_acct and old_acct.get("entry_ts") == op["entry_ts"]:
                    acct = old_acct
                else:
                    acct = open_on_account(key, op["side"], op["entry_px"], op["entry_ts"])
                    if acct.get("qty"):
                        events.append(f"Opened {'long' if op['side'] > 0 else 'short'} {key} at {_fmt(op['entry_px'])} "
                                      f"(size {acct['usd']:.2f}) on {acc['name']}")
                sz = acct.get("usd") or 0.0
                op = {**op, "size": sz, "upnl": op["upnl"] / UNIT * sz}
            new_state[key] = {"resume": r["resume"], "last": r["last_ts"], "open": op, "last_close": r["last_close"],
                              "status": "ok", "acct": acct}
        elif st == "gap" and not old.get("open"):
            # a gap in the data: skip past it rather than stall (no position is affected)
            new_state[key] = {**old, "resume": r["last_ts"], "last": r["last_ts"], "status": "gap"}
        else:
            new_state[key] = {**old, **{k: r[k] for k in ("last_close",) if k in r}, "status": st}
    if new_state == p["state"] and not new_trades:
        return
    msg = ""
    if events:
        msg = "\n".join(events[:20]) + (f"\n… and {len(events) - 20} more" if len(events) > 20 else "")
    if record_step(uid, p["id"], p["updated_ms"], new_state, new_trades, msg):
        for k in [k for k in _filled if k[0] == p["id"]]:   # recorded: the state on the cloud has them now
            _filled.pop(k, None)


@user_fn
def record_step(uid: str, pid: str, updated_ms: int, state: dict, new_trades: list, msg: str) -> bool:
    """Record a pass of a paper strategy: its closed trades, its new state, the notification. Skipped (False) when
    the user changed the strategy meanwhile; only the state and the trades come from the caller (the engine)."""
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


@account_fn
def active_papers(uids: list[str] | None = None) -> list[dict]:
    """The active paper strategies, with their user ids (on a User Engine: the engine's users)."""
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


def run_once() -> None:
    if not ready():   # a User Engine without a key
        return
    for p in active_papers():
        try:
            step(p, p["user_id"])
        except screener.BTError as e:
            events.log("paper.error", f"A paper strategy could not step: {e}", level="error", strategy=p["id"])
        except Exception as e:
            if cloudrpc.quiet_outage("Paper strategies", e):
                continue
            traceback.print_exc()


def start_engine() -> None:
    def loop():
        time.sleep(15)
        while True:
            try:
                run_once()
                cloudrpc.outage_over("Paper strategies")
            except Exception as e:
                if not cloudrpc.quiet_outage("Paper strategies", e):   # the cloud restarting (an update): quiet a while
                    events.log("paper.error", f"The paper strategies' pass failed: {e}", level="error")
            time.sleep(POLL_SECONDS)
    threading.Thread(target=loop, name="paper-engine", daemon=True).start()
