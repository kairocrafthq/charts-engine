"""Server-side access to the live exchange REST API (alerts engine, symbol list).

Rate limits are per IP and shared with every other client behind the same address, so this module:
  - tracks the exchange-reported used weight (X-MBX-USED-WEIGHT-1M) and refuses new requests above
    WEIGHT_BUDGET (a fraction of the exchange limit), leaving headroom for other machines;
  - honours 429/418 responses by backing off for Retry-After seconds;
  - keeps a per (symbol, timeframe) bar cache so repeated polls fetch only the last few bars.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import events

PROVIDERS = {
    "binance-futures": {"name": "Binance USDT-M Futures", "rest": "https://fapi.binance.com/fapi/v1",
                        "max_limit": 1500, "weight_limit": 2400},
    "binance-spot": {"name": "Binance Spot", "rest": "https://api.binance.com/api/v3", "max_limit": 1000,
                     "weight_limit": 6000},
    # COIN-M (inverse) futures: contracts of a fixed USD size, margined in the coin (BTCUSD_PERP, BTCUSD_251226)
    "binance-coinm": {"name": "Binance COIN-M Futures", "rest": "https://dapi.binance.com/dapi/v1", "max_limit": 1500,
                      "weight_limit": 2400},
}
INTERVAL = {"1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "2h": "2h", "4h": "4h",
            "12h": "12h", "1D": "1d", "1W": "1w", "1M": "1M"}
TF_SEC = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400,
          "12h": 43200, "1D": 86400, "1W": 604800, "1M": 2592000}

# Use at most this share of the per-IP weight limit (other machines share the IP).
WEIGHT_BUDGET = 0.4


class LiveError(Exception):
    pass


class RateLimited(LiveError):
    pass


_rl_lock = threading.Lock()
_rl = {}  # provider -> {"used": int, "at": float, "until": float}


def _guard(provider: str) -> None:
    with _rl_lock:
        st = _rl.get(provider)
        if not st:
            return
        now = time.time()
        if now < st.get("until", 0):
            raise RateLimited(f"{provider}: backing off for {int(st['until'] - now)}s")
        # weight counter resets every minute on the exchange side
        if now - st["at"] < 60 and st["used"] >= PROVIDERS[provider]["weight_limit"] * WEIGHT_BUDGET:
            raise RateLimited(f"{provider}: used weight {st['used']} over budget, waiting")


def _note(provider: str, headers, status: int | None = None) -> None:
    with _rl_lock:
        st = _rl.setdefault(provider, {"used": 0, "at": 0.0, "until": 0.0})
        used = headers.get("X-MBX-USED-WEIGHT-1M") if headers else None
        if used is not None:
            st["used"], st["at"] = int(used), time.time()
        if status in (418, 429):
            retry = int((headers or {}).get("Retry-After") or 60)
            st["until"] = time.time() + max(retry, 60)


def usage() -> dict:
    with _rl_lock:
        return {k: dict(v) for k, v in _rl.items()}


def ascii_url(url: str) -> str:
    """The URL with its non-ASCII characters percent-encoded (UTF-8), the rest kept as it is (escapes already in it,
    the query's separators). Symbols can be non-ASCII (Binance lists some with Chinese names, e.g. 我踏马来了USDT):
    urllib refuses such a URL outright (UnicodeEncodeError), which looked like a failed request on every retry."""
    return urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~")


def _get(provider: str, path: str, timeout: float = 15):
    """GET a path of the provider's REST API, or an absolute URL on the same exchange (same IP budget)."""
    _guard(provider)
    url = path if path.startswith("https://") else PROVIDERS[provider]["rest"] + path
    req = urllib.request.Request(ascii_url(url), headers={"User-Agent": "charting/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            _note(provider, r.headers)
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        _note(provider, e.headers, e.code)
        raise LiveError(f"{path.split('?')[0]}: HTTP {e.code}") from None
    except Exception as e:
        raise LiveError(f"{path.split('?')[0]}: {e}") from None


def _klines(provider: str, symbol: str, tf: str, limit: int) -> list[list]:
    p = PROVIDERS[provider]
    rows = _get(provider, f"/klines?symbol={symbol}&interval={INTERVAL[tf]}&limit={min(limit, p['max_limit'])}")
    # [t, o, h, l, c, v, taker buy volume]: the last one for volume delta / CVD
    return [[int(k[0]) // 1000, float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5]), float(k[9])] for k in rows]


_cache_lock = threading.Lock()
_cache: dict = {}  # (provider, symbol, tf) -> {"rows": [...], "at": float}
CACHE_MAX = 3000
CACHE_KEYS = 400   # series kept (a large watchlist alert): the least recently polled ones go


def _put(key, rows: list) -> None:
    with _cache_lock:
        _cache[key] = {"rows": rows, "at": time.time()}
        if len(_cache) > CACHE_KEYS:
            for k, _ in sorted(_cache.items(), key=lambda kv: kv[1]["at"])[:len(_cache) - CACHE_KEYS]:
                _cache.pop(k, None)


def klines(provider: str, symbol: str, tf: str, limit: int) -> list[list]:
    """Latest `limit` bars [t, o, h, l, c, v] ascending. After the first call only the newest bars are
    fetched (limit ≈ bars elapsed since the last poll, weight 1) and merged into the cache."""
    key = (provider, symbol, tf)
    with _cache_lock:
        c = _cache.get(key)
    if c and len(c["rows"]) >= min(limit, PROVIDERS[provider]["max_limit"]):
        elapsed = int((time.time() - c["at"]) / TF_SEC[tf]) + 2
        fresh = _klines(provider, symbol, tf, min(max(2, elapsed), 99))
        rows = c["rows"]
        if fresh and rows and fresh[0][0] > rows[-1][0]:
            rows = []  # gap larger than the incremental window: refetch below
        if rows:
            idx = {r[0]: i for i, r in enumerate(rows[-len(fresh) - 2:], start=max(0, len(rows) - len(fresh) - 2))}
            for f in fresh:
                if f[0] in idx:
                    rows[idx[f[0]]] = f
                elif f[0] > rows[-1][0]:
                    rows.append(f)
            rows = rows[-CACHE_MAX:]
            _put(key, rows)
            return rows[-limit:]
    rows = _klines(provider, symbol, tf, limit)
    _put(key, rows)
    return rows


# Older bars for the chart (scrolled back past the ClickHouse history): pages of 1000 bars ending before a time.
# Weight per page: futures 5 (limit 1000), spot 2. Closed bars never change: pages are cached.
HIST_PAGE = 1000
HIST_MAX_PAGES = 5            # per request: at most 5000 bars (25 weight on futures)
_hist_lock = threading.Lock()
_hist: dict = {}              # (provider, symbol, tf, end) -> (at, rows, full page)
HIST_CACHE = 300


def klines_before(provider: str, symbol: str, tf: str, end: int, n: int, after: int = 0) -> tuple[list[list], bool]:
    """Up to `n` closed bars [t, o, h, l, c, v, taker buy] with after <= t < end (unix s), ascending, from the
    exchange's REST API, newest first page by page. Returns (rows, more): more = there may be older bars than
    the oldest returned (stopped at the page cap), False when the exchange has no older ones (listing)."""
    out: list[list] = []
    cur = end
    for _ in range(HIST_MAX_PAGES):
        if len(out) >= n:
            break
        key = (provider, symbol, tf, cur)
        with _hist_lock:
            hit = _hist.get(key)
        if hit and time.time() - hit[0] < 3600:
            page, full = hit[1], hit[2]
        else:
            raw = _get(provider, f"/klines?symbol={symbol}&interval={INTERVAL[tf]}&endTime={cur * 1000 - 1}&limit={HIST_PAGE}")
            page = [[int(k[0]) // 1000, float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5]), float(k[9])] for k in raw]
            # closed bars only (the open one changes; it comes from the chart's live stream)
            now = time.time()
            page = [r for r in page if r[0] < cur and r[0] + TF_SEC[tf] <= now]
            full = len(raw) >= HIST_PAGE   # a short page: the exchange has no older bars
            with _hist_lock:
                if len(_hist) >= HIST_CACHE:
                    _hist.pop(next(iter(_hist)))
                _hist[key] = (time.time(), page, full)
        older = [r for r in page if r[0] >= after]
        out = older + out
        if not full or len(older) < len(page) or not page:
            return out[-n:], len(out) > n   # the exchange's first bar (or `after`) reached
        cur = page[0][0]
    return out[-n:], True   # n reached or the page cap: there may be more


_sym_lock = threading.Lock()
_sym_cache: dict = {}


def symbols(provider: str) -> list[str]:
    """Tradable symbols on the exchange (cached 1h)."""
    with _sym_lock:
        c = _sym_cache.get(provider)
        # a failed fetch with nothing to fall back on is retried after a minute (a DNS or network blip must not mark
        # every symbol "not live" for an hour: the charts then fell back to ClickHouse history)
        if c and time.time() - c[0] < (3600 if c[1] else 60):
            return c[1]
    try:
        # spot: only trading symbols and no permission sets (18 MB, ~100 s from some hosts, down to ~2.6 MB)
        q = "?showPermissionSets=false&symbolStatus=TRADING" if "/api/v3" in PROVIDERS[provider]["rest"] else ""
        info = _get(provider, "/exchangeInfo" + q, timeout=20)
        rows = [s for s in info.get("symbols", []) if (s.get("status") or s.get("contractStatus")) == "TRADING"]   # COIN-M: contractStatus
        syms = sorted(s["symbol"] for s in rows)
        # symbol -> (base asset, quote asset, contract type: '' on spot, PERPETUAL / CURRENT_QUARTER ... on futures)
        assets = {s["symbol"]: (s.get("baseAsset", ""), s.get("quoteAsset", ""), s.get("contractType", "")) for s in rows}
        cats = {s["symbol"]: category_of(s) for s in rows}
    except LiveError as e:
        events.log("exchange.error", f"{provider}: the symbol list could not be loaded: {e}", level="warn", provider=provider)
        syms, assets, cats = (c[1], c[2], c[3]) if c else ([], {}, {})
    with _sym_lock:
        _sym_cache[provider] = (time.time(), syms, assets, cats)
    return syms


# The market of a symbol from the exchange's underlyingType (futures; spot symbols are crypto): Binance lists stocks /
# ETFs (US, HK, KR, TW, CN), commodities, FX and pre-IPO companies as TradFi perpetuals next to the coins.
CATEGORIES = {"crypto": "Crypto", "stock": "Stocks & ETFs", "commodity": "Commodities", "forex": "Forex",
              "preipo": "Pre-IPO"}
_UNDERLYING = {"COMMODITY": "commodity", "FX": "forex"}


def category_of(s: dict) -> str:
    u = s.get("underlyingType") or ""
    if u.endswith("EQUITY"):
        return "stock"
    if u == "PREMARKET" and s.get("contractType") == "TRADIFI_PERPETUAL":
        return "preipo"
    return _UNDERLYING.get(u, "crypto")   # COIN, crypto INDEX (BTCDOM), crypto pre-market, spot


def categories(provider: str) -> dict:
    """{symbol: category} of the provider's tradable symbols (cached with symbols())."""
    symbols(provider)
    with _sym_lock:
        c = _sym_cache.get(provider)
        return c[3] if c else {}


def _assets(provider: str) -> dict:
    symbols(provider)
    with _sym_lock:
        return _sym_cache.get(provider, (0, [], {}))[2]


_MULT = re.compile(r"^(1000000|1000|1M)(?=[A-Z])")


def coin(base: str) -> str:
    """The coin behind a base asset: futures list small-priced coins per 1000 / 1,000,000 units (1000PEPE, 1MBABYDOGE)."""
    return _MULT.sub("", base or "")


def listing(symbol: str) -> dict:
    """Where the coin of `symbol` trades on Binance: its spot pairs and its perpetual futures (both from exchangeInfo,
    cached 1h). The funding rate cannot tell this: every perpetual has one, whether the coin has a spot market or not."""
    fut, spot = _assets("binance-futures"), _assets("binance-spot")
    a = fut.get(symbol) or spot.get(symbol)
    if a:
        base = coin(a[0])
    else:
        m = re.match(r"^(.+?)(USDT|USDC|FDUSD|BUSD|BTC|ETH|BNB|TRY|EUR)$", symbol)
        base = coin(m.group(1)) if m else coin(symbol)
    pairs = sorted(s for s, (b, _q, _t) in spot.items() if coin(b) == base)
    perps = sorted(s for s, (b, _q, t) in fut.items() if coin(b) == base and t == "PERPETUAL")
    return {"symbol": symbol, "coin": base, "spot": pairs, "perpetual": perps, "known": bool(fut or spot)}


_tick_lock = threading.Lock()
_tick_cache: dict = {}
TICKER_TTL = 60


def tickers(provider: str) -> dict:
    """24h statistics of every symbol in one request ({symbol: {last, chgp, qvol}}), cached TICKER_TTL seconds.
    Weight 40 (futures) / 80 (spot) per request, so at most one request per minute per provider."""
    with _tick_lock:
        c = _tick_cache.get(provider)
        if c and time.time() - c[0] < TICKER_TTL:
            return c[1]
    try:
        rows = _get(provider, "/ticker/24hr", timeout=20)
        out = {r["symbol"]: {"last": float(r["lastPrice"]), "chgp": float(r["priceChangePercent"]),
                             # COIN-M has no quote volume: its coin volume × the last price (USD)
                             "qvol": float(r["quoteVolume"]) if "quoteVolume" in r else float(r.get("baseVolume") or 0) * float(r["lastPrice"])} for r in rows}
    except LiveError as e:
        events.log("exchange.error", f"{provider}: the tickers could not be loaded: {e}", level="warn", keep=False, provider=provider)
        out = c[1] if c else {}
    with _tick_lock:
        _tick_cache[provider] = (time.time(), out)
    return out


FUTURES_DATA = "https://fapi.binance.com/futures/data/"


def futures_data(endpoint: str, symbol: str, start_ms: int, period: str = "5m", limit: int = 500) -> list[dict]:
    """Binance futures statistics (openInterestHist, topLongShortAccountRatio, ...): the last 30 days at most."""
    if not re.fullmatch(r"[A-Za-z]+", endpoint) or not re.fullmatch(r"[A-Z0-9_]{2,40}", symbol):
        raise LiveError("bad request")
    return _get("binance-futures", f"{FUTURES_DATA}{endpoint}?symbol={symbol}&period={period}&limit={limit}"
                                   f"&startTime={int(start_ms)}") or []


def funding_history(symbol: str, start_ms: int, limit: int = 100) -> list[dict]:
    """Settled funding rates since start_ms (/fapi/v1/fundingRate)."""
    if not re.fullmatch(r"[A-Z0-9_]{2,40}", symbol):
        raise LiveError("bad request")
    return _get("binance-futures", f"/fundingRate?symbol={symbol}&startTime={int(start_ms)}&limit={limit}") or []
