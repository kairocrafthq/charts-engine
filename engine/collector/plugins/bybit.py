"""Bybit USDT perpetuals (category linear): 1m klines (v5 REST, 1000 a page, as far back as the listing), funding
history, live closed bars from the public websocket. Public endpoints only (600 requests / 5 s per IP: we send 5 / s).
Its archive (public.bybit.com) holds trades only; trades are not collected here yet."""
import json
import time

from ..ws import WebSocket, WSClosed
from .base import Bar, Plugin, PluginError, closed, qs

REST = "https://api.bybit.com/v5/market"
WS = "wss://stream.bybit.com/v5/public/linear"


def parse_klines(res: dict) -> list[Bar]:
    """v5 kline list (newest first: [start ms, open, high, low, close, volume, turnover]) -> ascending Bars."""
    if res.get("retCode") not in (0, None):
        raise PluginError(f"Bybit: {res.get('retMsg')}")
    rows = (res.get("result") or {}).get("list") or []
    return sorted((Bar(int(r[0]) // 1000, r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows), key=lambda b: b[0])


def parse_ws(msg: dict) -> list[tuple]:
    """A kline.1.<SYMBOL> message -> [(symbol, Bar)] of its confirmed (closed) bars."""
    topic = msg.get("topic") or ""
    if not topic.startswith("kline.1."):
        return []
    sym = topic[8:]
    return [(sym, Bar(int(k["start"]) // 1000, k["open"], k["high"], k["low"], k["close"], k["volume"], k["turnover"]))
            for k in msg.get("data") or [] if k.get("confirm")]


class Bybit(Plugin):
    id, name, prefix, rate = "bybit", "Bybit", "BYBIT", 5.0

    def capabilities(self):
        return {"klines": True, "funding": True, "live": "ws", "history": "1m from the listing (REST)"}

    def symbols(self, cfg):
        res = self.get(f"{REST}/tickers?category=linear")
        rows = [r for r in (res.get("result") or {}).get("list") or [] if r["symbol"].endswith("USDT")]
        rows.sort(key=lambda r: -float(r.get("turnover24h") or 0))
        return [r["symbol"] for r in rows[:int(cfg.get("top_n") or 20)]]

    def klines(self, cfg, symbol, start, end):
        end = min(end, start + self.page_minutes * 60)
        return closed(parse_klines(self.get(f"{REST}/kline?" + qs(category="linear", symbol=symbol, interval=1,
                                                                    start=start * 1000, end=end * 1000 - 1, limit=1000))))

    def first(self, cfg, symbol):
        res = self.get(f"{REST}/instruments-info?" + qs(category="linear", symbol=symbol))
        rows = (res.get("result") or {}).get("list") or []
        return int(rows[0].get("launchTime") or 0) // 1000 if rows else 0

    def funding(self, cfg, symbol, start):
        """The settlements after `start`: windows of 200 hours (200 rows even for hourly funding), forward to the
        first window with any."""
        now = int(time.time())
        while start < now:
            end = min(now, start + 200 * 3600)
            res = self.get(f"{REST}/funding/history?" + qs(category="linear", symbol=symbol, startTime=(start + 1) * 1000,
                                                           endTime=end * 1000, limit=200))
            rows = (res.get("result") or {}).get("list") or []
            if rows:
                return sorted((int(r["fundingRateTimestamp"]) // 1000, float(r["fundingRate"])) for r in rows)
            start = end
        return []

    def live(self, cfg, symbols, on_bar, alive):
        ws = WebSocket(WS, timeout=30)
        try:
            for i in range(0, len(symbols), 10):
                ws.send_json({"op": "subscribe", "args": [f"kline.1.{s}" for s in symbols[i:i + 10]]})
            last_ping = time.time()
            while alive():
                if time.time() - last_ping > 20:
                    ws.send_json({"op": "ping"})
                    last_ping = time.time()
                try:
                    m = json.loads(ws.recv())
                except TimeoutError:
                    continue
                for sym, bar in parse_ws(m):
                    on_bar(sym, bar)
        except (WSClosed, OSError, ValueError) as e:
            raise PluginError(f"stream: {e}") from None
        finally:
            ws.close()
