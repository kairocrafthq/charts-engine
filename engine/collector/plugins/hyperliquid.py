"""Hyperliquid perpetuals (BTC, ETH, …): the info API keeps only the newest 5,000 candles per interval, so 1m bars
cover the last ~3.5 days and older history comes from its 1h / 4h / 1D candles (5,000 each: 1D goes back to the
listing). Funding is hourly. Live: the websocket's candle updates (a bar is closed when the next one starts). Its S3
archive is requester-pays (an AWS account): not used. HIP-3 markets (stocks, indexes on other dexes) are not listed
yet."""
import json
import time

from ..ws import WebSocket, WSClosed
from .base import Bar, Plugin, PluginError, closed

INFO = "https://api.hyperliquid.xyz/info"
WS = "wss://api.hyperliquid.xyz/ws"
TFS = {"1h": "1h", "4h": "4h", "1D": "1d"}


def _bar(c: dict) -> Bar:
    return Bar(int(c["t"]) // 1000, c["o"], c["h"], c["l"], c["c"], c["v"], None, c.get("n"))


def parse_candles(rows) -> list[Bar]:
    if not isinstance(rows, list):
        raise PluginError(f"Hyperliquid: {str(rows)[:200]}")
    return sorted((_bar(c) for c in rows), key=lambda b: b[0])


class Hyperliquid(Plugin):
    id, name, prefix, rate = "hyperliquid", "Hyperliquid", "HYPERLIQUID", 1.0
    page_minutes = 5000
    recent_1m = 4990 * 60

    def capabilities(self):
        return {"klines": True, "funding": True, "live": "ws",
                "history": "1m for the last ~3.5 days; 1h / 4h / 1D candles further back"}

    def info(self, body: dict):
        return self.get(INFO, data=body)

    def symbols(self, cfg):
        meta, ctxs = self.info({"type": "metaAndAssetCtxs"})
        rows = [(u["name"], float(c.get("dayNtlVlm") or 0)) for u, c in zip(meta["universe"], ctxs) if not u.get("isDelisted")]
        rows.sort(key=lambda r: -r[1])
        return [n for n, _ in rows[:int(cfg.get("top_n") or 20)]]

    def candles(self, symbol: str, interval: str, start: int, end: int) -> list[Bar]:
        return parse_candles(self.info({"type": "candleSnapshot", "req": {"coin": symbol, "interval": interval,
                                                                         "startTime": start * 1000, "endTime": end * 1000 - 1}}))

    def klines(self, cfg, symbol, start, end):
        # only the newest 5,000 minutes exist: start inside them
        start = max(start, int(time.time()) // 60 * 60 - self.recent_1m)
        end = min(end, start + self.page_minutes * 60)
        return closed([b for b in self.candles(symbol, "1m", start, end) if start <= b[0] < end]) if end > start else []

    def deep(self, cfg, symbol, tf, start, end):
        return [b for b in self.candles(symbol, TFS[tf], start, end) if start <= b[0] < end]

    def funding(self, cfg, symbol, start):
        rows = self.info({"type": "fundingHistory", "coin": symbol, "startTime": (start + 1) * 1000})
        return sorted((int(r["time"]) // 1000, float(r["fundingRate"])) for r in rows or [])

    def live(self, cfg, symbols, on_bar, alive):
        ws = WebSocket(WS, timeout=20)
        cur: dict = {}   # coin -> the bar being formed (sent when the next one starts)
        try:
            for s in symbols:
                ws.send_json({"method": "subscribe", "subscription": {"type": "candle", "coin": s, "interval": "1m"}})
            last_ping = time.time()
            while alive():
                if time.time() - last_ping > 40:
                    ws.send_json({"method": "ping"})
                    last_ping = time.time()
                try:
                    m = json.loads(ws.recv())
                except TimeoutError:
                    continue
                if m.get("channel") != "candle":
                    continue
                c = m["data"]
                bar, prev = _bar(c), cur.get(c["s"])
                if prev and bar[0] > prev[0]:
                    on_bar(c["s"], prev)
                cur[c["s"]] = bar
        except (WSClosed, OSError, ValueError) as e:
            raise PluginError(f"stream: {e}") from None
        finally:
            ws.close()
