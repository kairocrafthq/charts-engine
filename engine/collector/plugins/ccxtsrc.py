"""Any exchange of the CCXT library (tier 2): 1m OHLCV as far back as the exchange serves it, kept current by polling
every minute (CCXT's own rate limit per exchange). The symbols are CCXT's unified ones (BTC/USDT, ETH/USD:USD …),
stored without "/" and ":" (BTCUSDT); the data source's prefix is the exchange id in capitals (KRAKEN:BTCUSD). Fields
CCXT does not unify (taker volume, liquidations) are not collected."""
import re

from .base import Bar, Plugin, PluginError, closed


def stored(unified: str) -> str:
    """BTC/USDT -> BTCUSDT, ETH/USD:USD -> ETHUSD (the settlement currency of a contract dropped)."""
    return re.sub(r"[^A-Z0-9]", "", unified.split(":")[0].upper())


class Ccxt(Plugin):
    id, name, prefix, rate = "ccxt", "CCXT", "", 1.0
    needs = ("exchange",)

    def __init__(self):
        super().__init__()
        self._ex = {}

    def exchange(self, cfg: dict):
        eid = str(cfg.get("exchange") or "").strip().lower()
        if not eid:
            raise PluginError("CCXT: choose an exchange (its CCXT id, e.g. kraken)")
        if eid not in self._ex:
            try:
                import ccxt
            except ImportError:
                raise PluginError("CCXT is not installed in this engine image") from None
            if eid not in ccxt.exchanges:
                raise PluginError(f"CCXT has no exchange {eid!r}")
            ex = getattr(ccxt, eid)({"enableRateLimit": True, "timeout": 30000})
            if not ex.has.get("fetchOHLCV"):
                raise PluginError(f"{eid}: no OHLCV in CCXT")
            self._ex[eid] = ex
        return self._ex[eid]

    def prefix_of(self, cfg: dict) -> str:
        return re.sub(r"[^A-Z0-9_]", "", str(cfg.get("exchange") or "").upper())[:20]

    def capabilities(self):
        return {"klines": True, "funding": False, "live": "poll", "history": "1m as far back as the exchange serves it"}

    def unified(self, cfg: dict, symbol: str) -> str:
        """The configured unified symbol whose stored name is `symbol`."""
        for u in cfg.get("symbols") or []:
            if stored(u) == symbol:
                return u
        return symbol

    def klines(self, cfg, symbol, start, end):
        ex = self.exchange(cfg)
        try:
            rows = ex.fetch_ohlcv(self.unified(cfg, symbol), "1m", since=start * 1000, limit=1000)
        except Exception as e:   # noqa: BLE001 (CCXT's own error classes)
            raise PluginError(f"{ex.id}: {e}") from None
        return closed([Bar(r[0] // 1000, r[1], r[2], r[3], r[4], r[5]) for r in rows or [] if start <= r[0] // 1000 < end])
