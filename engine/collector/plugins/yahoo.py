"""Yahoo Finance through the yfinance library (tier 3): stocks (AAPL), ETFs, indexes (^GSPC), forex (EURUSD=X),
futures (GC=F) and crypto (BTC-USD), no account. UNOFFICIAL: yfinance reads Yahoo's website API; Yahoo's terms allow
personal use only, it changes without notice and Yahoo rate-limits it (we send a request every 2 s). What Yahoo keeps:
1m bars for the last 30 days (7 days a request), 1h bars for 2 years (4h aggregated from them), daily bars for the
whole history (older 1h bars of stocks, which start at :30, are put on the UTC hour grid of the engine's
1h bars). Kept current by polling every minute. Symbols are stored without ^ and =X, other signs as _
(^GSPC -> GSPC, EURUSD=X -> EURUSD, GC=F -> GC_F, BTC-USD -> BTC_USD)."""
import re
import time
from datetime import datetime, timezone

from .base import Bar, Plugin, PluginError, closed

DAY = 86400


def stored(ticker: str) -> str:
    t = ticker.strip().upper()
    t = t[1:] if t.startswith("^") else t
    t = t[:-2] if t.endswith("=X") else t
    return re.sub(r"[^A-Z0-9]", "_", t)


def category_of(ticker: str, kind: str = "") -> str:
    kind = (kind or "").upper()
    t = ticker.upper()
    if kind == "CURRENCY" or t.endswith("=X"):
        return "forex"
    if kind == "FUTURE" or t.endswith("=F"):
        return "commodity"
    if kind == "CRYPTOCURRENCY":
        return "crypto"
    return "stock"


def frame_bars(df, daily: bool = False) -> list[Bar]:
    """A yfinance history DataFrame -> Bars (daily bars at 00:00 UTC of their trading date)."""
    out = []
    if df is None or len(df) == 0:
        return out
    for ts, r in df.iterrows():
        if any(r[c] != r[c] for c in ("Open", "High", "Low", "Close")):   # NaN rows (no trade)
            continue
        t = int(datetime(ts.year, ts.month, ts.day, tzinfo=timezone.utc).timestamp()) if daily else int(ts.timestamp())
        out.append(Bar(t, r["Open"], r["High"], r["Low"], r["Close"], r.get("Volume") or 0))
    return out


def to_4h(bars: list[Bar]) -> list[Bar]:
    """1h bars summed into 4h bars on the UTC 4-hour grid (as the engine aggregates 1m bars)."""
    out: dict = {}
    for b in bars:
        k = b[0] // 14400 * 14400
        o = out.get(k)
        out[k] = Bar(k, b[1], b[2], b[3], b[4], b[5]) if o is None else Bar(k, o[1], max(o[2], b[2]), min(o[3], b[3]), b[4], o[5] + b[5])
    return [out[k] for k in sorted(out)]


class Yahoo(Plugin):
    id, name, prefix, rate = "yahoo", "Yahoo Finance (yfinance)", "YAHOO", 0.5
    repairable = False   # market sessions
    page_minutes = 7 * 1440
    recent_1m = 29 * DAY

    def __init__(self):
        super().__init__()
        self._cats: dict = {}

    def capabilities(self):
        return {"klines": True, "funding": False, "live": "poll", "unofficial": True,
                "history": "1m: the last 30 days; 1h: 2 years; 1D: the whole history. Unofficial, personal use only"}

    def category(self, symbol):
        return self._cats.get(symbol, "stock")

    def setup(self, cfg: dict) -> None:
        for u in cfg.get("symbols") or []:
            self._cats.setdefault(stored(u), category_of(u))

    def ticker(self, cfg: dict, symbol: str) -> str:
        for u in cfg.get("symbols") or []:
            if stored(u) == symbol:
                return u
        return symbol

    def _history(self, cfg, symbol, interval, start, end):
        try:
            import yfinance as yf
        except ImportError:
            raise PluginError("yfinance is not installed in this engine image") from None
        self.throttle.wait()
        tk = yf.Ticker(self.ticker(cfg, symbol))
        try:
            df = tk.history(interval=interval, start=datetime.fromtimestamp(start, timezone.utc),
                            end=datetime.fromtimestamp(end, timezone.utc), prepost=False, auto_adjust=False,
                            actions=False, raise_errors=True)
        except Exception as e:   # noqa: BLE001 (yfinance's own errors: rate limit, unknown symbol, range)
            if "no price data found" not in str(e):
                raise PluginError(f"Yahoo: {str(e)[:200]}") from None
            # a range without trading (a night, a weekend, a holiday): no bars; a symbol Yahoo does not know: an error
            meta = {}
            try:
                meta = tk.history_metadata or {}
            except Exception:   # noqa: BLE001
                pass
            if not meta.get("regularMarketPrice") and not meta.get("firstTradeDate"):
                raise PluginError(f"Yahoo: no symbol {self.ticker(cfg, symbol)!r}") from None
            return None
        try:
            kind = (tk.history_metadata or {}).get("instrumentType", "")
            if kind:
                self._cats[symbol] = category_of(self.ticker(cfg, symbol), kind)
        except Exception:   # noqa: BLE001
            pass
        return df

    def klines(self, cfg, symbol, start, end):
        now = int(time.time())
        start = max(start, now // 60 * 60 - self.recent_1m)
        end = min(end, start + self.page_minutes * 60)
        if end <= start:
            return []
        bars = frame_bars(self._history(cfg, symbol, "1m", start, end))
        return closed([b for b in bars if start <= b[0] < end])

    def deep(self, cfg, symbol, tf, start, end):
        if tf == "1D":
            bars = frame_bars(self._history(cfg, symbol, "1d", start, end), daily=True)
        else:   # 1h (and 4h from it): Yahoo keeps 730 days
            start = max(start, int(time.time()) // 3600 * 3600 - 729 * DAY)
            if end <= start:
                return []
            bars = frame_bars(self._history(cfg, symbol, "1h", start, end))
            # stocks' hours start at :30 (09:30 New York): onto the UTC hour grid of the engine's own 1h bars
            bars = to_4h(bars) if tf == "4h" else [Bar(b[0] // 3600 * 3600, *b[1:6]) for b in bars]
        return [b for b in bars if start <= b[0] < end]
