"""The source plugin interface (docs/COLLECTOR_PLAN.md "Sources beyond Binance", phase 5).

A plugin turns one exchange's or data vendor's API into 1m bars (and funding where it has them) for the collector's
tables. The runner (runner.py) backfills, keeps them current, aggregates 1h / 4h / 1D and registers a data source;
each plugin writes into its own database (`<database>_<id>`) under its own prefix (BYBIT:, OKX:, …).

A plugin defines:
  id, name, prefix                  its key in the settings, its display name, the data source's prefix
  rate                              requests per second it may send (its API's public limit, with headroom)
  needs                             settings it needs: "key", "secret", "exchange" (CCXT), …
  capabilities()                    {"klines": True, "funding": bool, "live": "ws" | "poll", "history": text}
  symbols(cfg) -> [str]             the default symbols when the settings list none (top by volume), or []
  category(symbol) -> str           crypto / stock / forex / commodity (the app's symbol search tabs)
  first(cfg, symbol) -> int          its listing time (UTC s), 0 if unknown: the backfill starts there
  klines(cfg, symbol, start, end)   closed 1m bars in [start, end) (UTC s), ascending, at most one page: [Bar]
  funding(cfg, symbol, start)       funding settlements after `start`: [(t, rate)] (one page), if it has them
  deep(cfg, symbol, tf, start, end) older history on a higher timeframe (1h / 4h / 1D) where 1m does not go back
  live(cfg, symbols, on_bar, alive) a websocket loop calling on_bar(symbol, Bar) for each closed 1m bar ("ws")
  repairable                        the gap repair (../repair.py) may fill holes from klines(): False for markets with
                                    sessions (stocks), whose closed hours and minutes without trades look like holes
"""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ...live import ascii_url

UA = {"User-Agent": "kairocraft-collector"}


class PluginError(Exception):
    pass


class Bar(tuple):
    """(t, open, high, low, close, volume, quote_volume or None, trades or None)."""
    __slots__ = ()

    def __new__(cls, t, o, h, l, c, v, qv=None, n=None):   # noqa: E741
        return super().__new__(cls, (int(t), float(o), float(h), float(l), float(c), float(v or 0),
                                     None if qv is None else float(qv), None if n is None else int(n)))


class Throttle:
    """At most `rate` requests per second (spread evenly), shared by a plugin's threads."""

    def __init__(self, rate: float):
        self.gap, self.next, self.lock = 1.0 / max(rate, 0.01), 0.0, threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.time()
            at = max(now, self.next)
            self.next = at + self.gap
        if at > now:
            time.sleep(at - now)


def http_json(url: str, *, data=None, headers=None, timeout: float = 30, throttle: Throttle | None = None):
    """GET (or POST with a JSON body) -> parsed JSON; HTTP errors as PluginError with the server's text."""
    if throttle:
        throttle.wait()
    body = json.dumps(data).encode() if data is not None else None
    h = {**UA, **(headers or {})}
    if body is not None:
        h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(ascii_url(url), data=body, headers=h), timeout=timeout) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        text = e.read()[:300].decode(errors="replace")
        raise PluginError(f"HTTP {e.code}: {text}") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise PluginError(str(e)) from None


def qs(**kw) -> str:
    return urllib.parse.urlencode({k: v for k, v in kw.items() if v is not None})


class Plugin:
    id = ""
    name = ""
    prefix = ""
    rate = 2.0
    needs: tuple = ()
    page_minutes = 1000      # minutes per klines() request
    recent_1m = 0            # seconds of 1m history the source keeps (0: all); older history from deep()
    repairable = True        # continuous markets (crypto): holes in the 1m bars are missing data

    def __init__(self):
        self.throttle = Throttle(self.rate)

    def get(self, url: str, **kw):
        return http_json(url, throttle=self.throttle, **kw)

    def capabilities(self) -> dict:
        return {"klines": True, "funding": False, "live": "poll", "history": ""}

    def symbols(self, cfg: dict) -> list[str]:
        return []

    def category(self, symbol: str) -> str:
        return "crypto"

    def first(self, cfg: dict, symbol: str) -> int:
        return 0

    def klines(self, cfg: dict, symbol: str, start: int, end: int) -> list[Bar]:
        raise NotImplementedError

    def funding(self, cfg: dict, symbol: str, start: int) -> list[tuple]:
        return []

    def deep(self, cfg: dict, symbol: str, tf: str, start: int, end: int) -> list[Bar]:
        return []

    def live(self, cfg: dict, symbols: list[str], on_bar, alive) -> None:
        raise NotImplementedError


def closed(bars: list[Bar], now: float | None = None) -> list[Bar]:
    """Bars whose minute is over."""
    cut = (now or time.time()) - 60
    return [b for b in bars if b[0] <= cut]
