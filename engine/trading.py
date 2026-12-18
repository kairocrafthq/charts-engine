"""Paper trading accounts: manual orders with leverage and isolated margin, executed by the server.

An account has a wallet balance (USDT). Positions are one-way per (account, symbol): side +1 long / -1 short, quantity,
average entry, leverage and isolated margin (= entry notional / leverage). Orders: market (filled at once at the last
price with slippage), limit (filled at the limit when the price trades through it), stop (stop-market: triggered when
the price reaches the stop, filled there with slippage). A position's take profit / stop loss are reduce-only orders
(purpose 'tp' / 'sl'). The engine thread checks open orders and positions every few seconds against the 1m bars since
the last check (high / low), in a conservative order: liquidation, stop loss, take profit, then other orders.

Fees: taker 0.05 % (market, stop, take profit / stop loss), maker 0.02 % (limit); slippage 0.02 % on market / stop fills.
Liquidation price (isolated, maintenance margin rate MMR):
    long  = entry × (1 − 1 / leverage) / (1 − MMR)
    short = entry × (1 + 1 / leverage) / (1 + MMR)
A liquidated position loses its margin. Prices are the exchange's last trades (1m bars), not the mark price.

Every user has at least one paper account ("Paper", 10,000 USDT, created on first use; the last one cannot be deleted);
how many more is a plan limit (`paper_accounts`). Paper-trading strategies (engine/paper.py) trade on an account too:
their entries and exits become market fills at the strategy's prices (`strategy_open` / `strategy_close`), with the
account's fees, margin and liquidation; their orders, fills and positions carry `source` 'paper:<id>'. Positions are
one-way per symbol, so a manual trade and a strategy on the same account and symbol share the position.
"""
import sys
import threading
import time
import traceback

from . import cloudrpc, market
from . import events
from .cloudrpc import RPCError, account_fn, passthrough, ready, user_fn

POLL_SECONDS = 3


@passthrough
class TradeError(ValueError):
    pass


def _now() -> float:
    return time.time()


# --------------------------------------------------------------------------- storage

@user_fn
def accounts(uid: str) -> list[dict]:
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


@user_fn
def ensure_accounts(uid: str) -> list[dict]:
    """The user's accounts; the first use creates the default one."""
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


# --------------------------------------------------------------------------- prices


# --------------------------------------------------------------------------- account API


# --------------------------------------------------------------------------- orders


# --------------------------------------------------------------------------- paper-trading strategies

def last_price(symbol: str) -> float:
    """The symbol's last price (its newest 1m close) for the user's manual orders."""
    if not market.known_symbol(symbol):
        raise TradeError("Unknown symbol")
    rows = market.recent_bars(symbol, "1m", 2)
    if not rows:
        raise TradeError("No price for this symbol")
    return float(rows[-1][4])


@user_fn
def place_order(uid: str, body: dict, last: float) -> dict:
    """A manual order at the last price (the cloud checks the account, the margin and the order)."""


@user_fn
def close_position(uid: str, aid: str, symbol: str, qty: float | None, last: float) -> None:
    """Close (part of) a position at the last price."""


@user_fn
def set_tpsl(uid: str, aid: str, symbol: str, tp, sl, last: float) -> None:
    """Set / remove a position's take profit and stop loss, checked against the last price."""


@user_fn
def strategy_open(uid: str, aid: str, symbol: str, side: int, usd: float, leverage: int, px: float, source: str) -> float:
    """A strategy's entry: a market fill of `usd` at `px` (plus slippage) on the account. Returns the quantity; raises
    TradeError when the account is missing or its available balance is short."""
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


@user_fn
def strategy_close(uid: str, aid: str, symbol: str, side: int, qty: float, px: float, source: str, kind: str = "close") -> bool:
    """A strategy's exit: a reduce-only market fill of up to `qty` at `px` (plus slippage). False when the account has no
    such position any more (closed by hand, by its TP / SL or liquidated)."""
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


# --------------------------------------------------------------------------- fills


# --------------------------------------------------------------------------- engine

_checked: dict = {}   # symbol -> time (s) checked up to


@account_fn
def open_work(uids: list[str] | None = None) -> dict:
    """{user id: [symbols]} of the users with open orders or positions (on a User Engine: the engine's users)."""
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


@user_fn
def check_user(uid: str, bars: dict, checked: dict) -> None:
    """Fill the user's orders, TP / SL and liquidations the recent 1m bars crossed. bars = {symbol: rows},
    checked = {symbol: time (s) checked up to}; the market data comes from the caller (the engine)."""
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


def run_once() -> None:
    if not ready():   # a User Engine without a key
        return
    work = open_work()
    if not work:
        return
    bars_cache: dict = {}
    failed: set = set()
    now = _now()
    for uid, symbols in work.items():
        for symbol in symbols:
            if symbol not in bars_cache:
                # every minute since the last check (after a restart or an outage too: up to a day), at least 5
                since = _checked.get(symbol, 0)
                # (the first pass after a start: a day; an order or position counts only bars after its own time)
                n = 1440 if not since else max(5, min(1440, int((now - since) // 60) + 2))
                bars_cache[symbol] = [list(r) for r in market.recent_bars(symbol, "1m", n)]
        try:
            check_user(uid, {s: bars_cache[s] for s in symbols}, {s: _checked.get(s, 0) for s in symbols})
        except RPCError as e:
            failed.update(symbols)
            if not cloudrpc.quiet_outage("Paper orders", e):
                events.log("trading.error", f"Paper orders of an account could not be checked: {e}", level="error")
        except Exception:
            failed.update(symbols)
            traceback.print_exc(file=sys.stderr)
    for s in bars_cache:
        if s not in failed:   # a failed check is done again from the same point
            _checked[s] = now


def start_engine() -> None:
    def loop():
        time.sleep(10)
        while True:
            try:
                run_once()
                cloudrpc.outage_over("Paper orders")
            except RPCError as e:
                if not cloudrpc.quiet_outage("Paper orders", e):
                    events.log("trading.error", f"The paper orders' check failed: {e}", level="error")
            except Exception as e:
                if getattr(e, "refusal", None) is not None or type(e).__name__ == "LicenceError":
                    events.log("trading.error", f"The paper orders' check failed: {e}", level="error")   # the cloud's refusal: one line, no traceback
                else:
                    traceback.print_exc(file=sys.stderr)
            time.sleep(POLL_SECONDS)
    threading.Thread(target=loop, name="paper-orders", daemon=True).start()
