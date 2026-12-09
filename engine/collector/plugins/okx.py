"""OKX USDT perpetual swaps (BTC-USDT-SWAP): 1m candles from history-candles (100 a page; 20 requests / 2 s: we send
5 / s), funding history (its last 3 months), live closed candles from the business websocket. Volume is stored in the
coin (volCcy), like Binance's; the quote volume in USDT."""
import json
import time

from ..ws import WebSocket, WSClosed
from .base import Bar, Plugin, PluginError, closed, qs

REST = "https://www.okx.com/api/v5"
WS = "wss://ws.okx.com:8443/ws/v5/business"


def _bar(r: list) -> Bar:
    # [ts ms, o, h, l, c, vol (contracts), volCcy (coin), volCcyQuote, confirm]
    return Bar(int(r[0]) // 1000, r[1], r[2], r[3], r[4], r[6], r[7] if len(r) > 7 else None)


def parse_candles(res: dict) -> list[Bar]:
    if str(res.get("code", "0")) != "0":
        raise PluginError(f"OKX: {res.get('msg')}")
    return sorted((_bar(r) for r in res.get("data") or [] if len(r) < 9 or r[8] == "1"), key=lambda b: b[0])


def parse_ws(msg: dict) -> list[tuple]:
    arg = msg.get("arg") or {}
    if arg.get("channel") != "candle1m":
        return []
    return [(arg["instId"], _bar(r)) for r in msg.get("data") or [] if len(r) > 8 and r[8] == "1"]


class Okx(Plugin):
    id, name, prefix, rate = "okx", "OKX", "OKX", 5.0
    page_minutes = 100

    def capabilities(self):
        return {"klines": True, "funding": True, "live": "ws", "history": "1m from the listing (REST); funding: 3 months"}

    def symbols(self, cfg):
        res = self.get(f"{REST}/market/tickers?instType=SWAP")
        rows = [r for r in res.get("data") or [] if r["instId"].endswith("-USDT-SWAP")]
        rows.sort(key=lambda r: -float(r.get("volCcy24h") or 0) * float(r.get("last") or 0))
        return [r["instId"] for r in rows[:int(cfg.get("top_n") or 20)]]

    def klines(self, cfg, symbol, start, end):
        end = min(end, start + self.page_minutes * 60)
        # after: older than (exclusive), before: newer than (exclusive)
        return closed([b for b in parse_candles(self.get(f"{REST}/market/history-candles?" + qs(
            instId=symbol, bar="1m", after=end * 1000, before=start * 1000 - 1, limit=100))) if start <= b[0] < end])

    def first(self, cfg, symbol):
        res = self.get(f"{REST}/public/instruments?" + qs(instType="SWAP", instId=symbol))
        rows = res.get("data") or []
        return int(rows[0].get("listTime") or 0) // 1000 if rows else 0

    def funding(self, cfg, symbol, start):
        """Every settlement after `start` (OKX keeps 3 months): pages from the newest back."""
        out, after = [], None
        for _ in range(10):
            rows = self.get(f"{REST}/public/funding-rate-history?" + qs(instId=symbol, after=after, limit=100)).get("data") or []
            got = [(int(r["fundingTime"]) // 1000, float(r.get("realizedRate") or r["fundingRate"])) for r in rows]
            out += [g for g in got if g[0] > start]
            if len(rows) < 100 or min(g[0] for g in got) <= start:
                break
            after = min(g[0] for g in got) * 1000
        return sorted(set(out))

    def live(self, cfg, symbols, on_bar, alive):
        ws = WebSocket(WS, timeout=20)
        try:
            ws.send_json({"op": "subscribe", "args": [{"channel": "candle1m", "instId": s} for s in symbols]})
            last_ping = time.time()
            while alive():
                if time.time() - last_ping > 20:
                    ws._send(0x1, b"ping")   # OKX's keep-alive: the text "ping", answered "pong"
                    last_ping = time.time()
                try:
                    text = ws.recv()
                except TimeoutError:
                    continue
                if text == "pong":
                    continue
                for sym, bar in parse_ws(json.loads(text)):
                    on_bar(sym, bar)
        except (WSClosed, OSError, ValueError) as e:
            raise PluginError(f"stream: {e}") from None
        finally:
            ws.close()
