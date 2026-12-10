"""Stocks, forex and crypto from data vendors, with the customer's own account (tier 3): the customer enters the key
and pays the vendor; the data licence stays with them. Kept current by polling every minute (within the plan's
request rate, a setting).

Alpaca: US stocks, 1m bars (feed iex: free with an account; sip: the paid consolidated feed), from 2016.
Polygon / Massive: stocks (AAPL), forex (C:EURUSD) and crypto (X:BTCUSD) 1m aggregates; the free plan allows
5 requests a minute and two years of history. Symbols are stored without the C: / X: (EURUSD, BTCUSD)."""
from datetime import datetime, timezone

from .base import Bar, Plugin, PluginError, Throttle, closed, qs


def _iso(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts(s: str) -> int:
    return int(datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp())


def parse_alpaca(res: dict, symbol: str) -> tuple[list[Bar], str | None]:
    rows = (res.get("bars") or {}).get(symbol) or []
    return [Bar(_ts(b["t"]), b["o"], b["h"], b["l"], b["c"], b["v"], (b.get("vw") or 0) * b["v"] or None, b.get("n")) for b in rows], res.get("next_page_token")


def parse_polygon(res: dict) -> list[Bar]:
    if res.get("status") == "ERROR" or res.get("error"):
        raise PluginError(f"Polygon: {res.get('error') or res.get('message')}")
    return [Bar(int(r["t"]) // 1000, r["o"], r["h"], r["l"], r["c"], r.get("v") or 0, (r.get("vw") or 0) * (r.get("v") or 0) or None, r.get("n"))
            for r in res.get("results") or []]


class Alpaca(Plugin):
    id, name, prefix, rate = "alpaca", "Alpaca", "ALPACA", 2.0
    repairable = False   # market sessions
    needs = ("key", "secret")
    page_minutes = 10000

    def capabilities(self):
        return {"klines": True, "funding": False, "live": "poll", "history": "1m from 2016 (IEX feed: its volume only)"}

    def category(self, symbol):
        return "stock"

    def klines(self, cfg, symbol, start, end):
        if not cfg.get("key") or not cfg.get("secret"):
            raise PluginError("Alpaca: enter the API key and secret")
        end = min(end, start + self.page_minutes * 60)
        res = self.get("https://data.alpaca.markets/v2/stocks/bars?" + qs(
            symbols=symbol, timeframe="1Min", start=_iso(start), end=_iso(end), limit=10000, feed=cfg.get("feed") or "iex", sort="asc"),
            headers={"APCA-API-KEY-ID": cfg["key"], "APCA-API-SECRET-KEY": cfg["secret"]})
        bars, _ = parse_alpaca(res, symbol)
        return closed([b for b in bars if start <= b[0] < end])


class Polygon(Plugin):
    id, name, prefix, rate = "polygon", "Polygon / Massive", "POLYGON", 5 / 60
    repairable = False   # stocks and forex have sessions (its crypto too would be asked minute by minute)
    needs = ("key",)
    page_minutes = 50000

    def __init__(self):
        super().__init__()
        self._rate, self._cats = None, {}

    def capabilities(self):
        return {"klines": True, "funding": False, "live": "poll", "history": "1m: two years on the free plan, more on paid ones"}

    def category(self, symbol):
        return self._cats.get(symbol, "stock")

    def ticker(self, cfg: dict, symbol: str) -> str:
        """The vendor's ticker of a stored symbol (EURUSD -> C:EURUSD), from the settings' list."""
        for u in cfg.get("symbols") or []:
            if stored(u) == symbol:
                return u
        return symbol

    def setup(self, cfg: dict) -> None:
        self._cats = {stored(u): ("forex" if u.startswith("C:") else "crypto" if u.startswith("X:") else "stock") for u in cfg.get("symbols") or []}
        rate = float(cfg.get("rate") or 5) / 60   # requests per minute (the plan's limit)
        if rate != self._rate:
            self._rate, self.throttle = rate, Throttle(rate)

    def klines(self, cfg, symbol, start, end):
        if not cfg.get("key"):
            raise PluginError("Polygon: enter the API key")
        self.setup(cfg)
        end = min(end, start + self.page_minutes * 60)
        res = self.get(f"https://api.polygon.io/v2/aggs/ticker/{self.ticker(cfg, symbol)}/range/1/minute/{start * 1000}/{end * 1000 - 1}?"
                       + qs(adjusted="true", sort="asc", limit=50000, apiKey=cfg["key"]))
        return closed([b for b in parse_polygon(res) if start <= b[0] < end])


def stored(ticker: str) -> str:
    """C:EURUSD -> EURUSD, X:BTCUSD -> BTCUSD, AAPL -> AAPL."""
    return ticker.split(":", 1)[1] if ":" in ticker else ticker
