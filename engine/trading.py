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

from . import market
from .cloudrpc import RPCError, account_fn, passthrough, ready, user_fn

TAKER, MAKER, SLIP, MMR = 0.0005, 0.0002, 0.0002, 0.005
MAX_LEVERAGE, MAX_ACCOUNTS = 125, 100   # MAX_ACCOUNTS: the hard cap behind the plan limit
DEFAULT_NAME, DEFAULT_BALANCE = "Paper", 10000.0
POLL_SECONDS = 3
_lock = threading.RLock()   # every change of accounts / orders / positions (API and engine)

_A = "id, name, balance, toUnixTimestamp64Milli(created_at) AS created_ms"
_O = ("id, account_id, symbol, side, type, qty, price, stop, leverage, reduce_only, purpose, status, filled_price, "
      "filled_at, source, toUnixTimestamp64Milli(created_at) AS created_ms")
_P = "account_id, symbol, side, qty, entry, leverage, margin, opened_at, source"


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
    now = _now()
    for uid, symbols in work.items():
        for symbol in symbols:
            if symbol not in bars_cache:
                bars_cache[symbol] = [list(r) for r in market.recent_bars(symbol, "1m", 5)]
        try:
            check_user(uid, {s: bars_cache[s] for s in symbols}, {s: _checked.get(s, 0) for s in symbols})
        except RPCError as e:
            print(f"paper orders {uid}: {e}", file=sys.stderr)
        except Exception:
            traceback.print_exc(file=sys.stderr)
    for s in bars_cache:
        _checked[s] = now


def start_engine() -> None:
    def loop():
        time.sleep(10)
        while True:
            try:
                run_once()
            except RPCError as e:
                print(f"paper orders: {e}", file=sys.stderr)
            except Exception:
                traceback.print_exc(file=sys.stderr)
            time.sleep(POLL_SECONDS)
    threading.Thread(target=loop, name="paper-orders", daemon=True).start()
