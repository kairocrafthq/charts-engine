"""Binance Vision (data.binance.vision): the bucket listing, downloads checked against their .CHECKSUM, and the CSV
parsers per dataset (files with and without a header row; millisecond or microsecond times). A CDN, not the exchange
API: no request weight."""
import csv
import hashlib
import io
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone

from ..live import ascii_url

LIST_URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
FILE_URL = "https://data.binance.vision/"
NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
UA = {"User-Agent": "kairocraft-collector"}

# dataset -> (path in the bucket, with {market} (MARKETS), {period} monthly / daily and {symbol}; the file name's middle part)
PATHS = {
    "klines": ("data/{market}/{period}/klines/{symbol}/1m/", "1m"),
    "funding": ("data/{market}/{period}/fundingRate/{symbol}/", "fundingRate"),
    "metrics": ("data/{market}/{period}/metrics/{symbol}/", "metrics"),
    "trades": ("data/{market}/{period}/aggTrades/{symbol}/", "aggTrades"),
    "book": ("data/{market}/{period}/bookDepth/{symbol}/", "bookDepth"),
    # options: the BVOL volatility index (BTCBVOLUSDT, ETHBVOLUSDT), a value per second (EOHSummary ended 2023-10)
    "bvol": ("data/{market}/{period}/BVOLIndex/{symbol}/", "BVOLIndex"),
}
# aggTrades: daily files only (a month of a large symbol is gigabytes unzipped)
PERIODS = {"klines": ("monthly", "daily"), "funding": ("monthly",), "metrics": ("daily",), "trades": ("daily",), "book": ("daily",),
           "bvol": ("daily",)}
# collector market -> its folder in the bucket
MARKETS = {"um": "futures/um", "cm": "futures/cm", "options": "option"}


class VisionError(Exception):
    pass


# Vision publishes no request limit. When it pushes back (429 / 503 / S3's SlowDown) a request waits and is asked
# again (its Retry-After, else 1, 2, 4 … s), and the collector runs fewer requests at a time for a while (allowed()).
RETRIES = 4
BACKOFF_CODES = (429, 500, 502, 503, 504)
COOL = 300   # seconds without a push-back before one more step of parallelism comes back
_slow = {"level": 0, "at": 0.0}
_slow_lock = threading.Lock()


def _pushed_back() -> None:
    with _slow_lock:
        _slow["level"] = min(3, _slow["level"] + 1)
        _slow["at"] = time.time()


def allowed(n: int) -> int:
    """Of n requests at a time, how many may run now: halved for each recent push-back (8 → 4 → 2 → 1), a step back
    every COOL seconds without one."""
    with _slow_lock:
        while _slow["level"] and time.time() - _slow["at"] > COOL:
            _slow["level"] -= 1
            _slow["at"] += COOL
        return max(1, n >> _slow["level"])


def _get(url: str, timeout: float = 60) -> bytes:
    for i in range(RETRIES + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(ascii_url(url), headers=UA), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in BACKOFF_CODES or i == RETRIES:
                raise VisionError(f"{url.rsplit('/', 1)[-1] or url}: {e}") from None
            _pushed_back()
            wait = e.headers.get("Retry-After") if e.headers else None
            time.sleep(min(60.0, float(wait)) if wait and wait.isdigit() else 2.0 ** i)
        except Exception as e:   # noqa: BLE001 (a dropped connection, a timeout: asked again a little later)
            if i == RETRIES:
                raise VisionError(f"{url.rsplit('/', 1)[-1] or url}: {e}") from None
            time.sleep(2.0 ** i)
    raise VisionError(url)


def listing(prefix: str) -> list[dict]:
    """[{key, size, etag}] under a prefix (every page)."""
    out, marker = [], ""
    while True:
        url = f"{LIST_URL}?{urllib.parse.urlencode({'prefix': prefix, 'marker': marker})}"
        root = ET.fromstring(_get(url, 30))
        for c in root.findall(f"{NS}Contents"):
            key = c.findtext(f"{NS}Key")
            out.append({"key": key, "size": int(c.findtext(f"{NS}Size") or 0), "etag": (c.findtext(f"{NS}ETag") or "").strip('"')})
        if root.findtext(f"{NS}IsTruncated") != "true" or not out:
            return out
        marker = root.findtext(f"{NS}NextMarker") or out[-1]["key"]


def _months(start: str, end: str) -> list[str]:
    y, m = int(start[:4]), int(start[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= end[:7]:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def files(dataset: str, symbol: str, start: str, today: str, market: str = "um") -> list[dict]:
    """The dataset's zip files of a symbol from `start` (YYYY-MM-DD) to before `today`: monthly files where a month
    is published, daily files for the other days. [{key, size, etag, period, start}] (start: the first day)."""
    base, mid = PATHS[dataset]
    base = base.replace("{market}", MARKETS[market])
    name = re.compile(rf"{re.escape(symbol)}-{re.escape(mid)}-(\d{{4}}-\d{{2}}(?:-\d{{2}})?)\.zip$")

    def found(period: str, prefix: str) -> list[dict]:
        out = []
        for f in listing(base.format(period=period, symbol=symbol) + prefix):
            m = name.search(f["key"])
            if m:
                d = m.group(1)
                out.append({**f, "period": period, "start": d if len(d) == 10 else d + "-01"})
        return out

    months = _months(start, today)
    monthly = [f for f in found("monthly", "") if f["start"][:7] in months] if "monthly" in PERIODS[dataset] else []
    covered = {f["start"][:7] for f in monthly}
    left = [m for m in months if m not in covered]
    daily = []
    if "daily" in PERIODS[dataset] and left:
        if len(left) <= 3:   # by file-name prefix: one short page per month
            for m in left:
                daily += found("daily", f"{symbol}-{mid}-{m}")
        else:
            daily = [f for f in found("daily", "") if f["start"][:7] in left]
    return [f for f in monthly + daily if f["start"] >= start[:7] and f["start"] < today
            and (f["period"] == "monthly" or f["start"] >= start)]


def download(key: str) -> bytes:
    """The file's bytes, checked against its .CHECKSUM (SHA-256)."""
    data = _get(FILE_URL + key, 300)
    want = _get(FILE_URL + key + ".CHECKSUM", 30).decode().split()[0].lower()
    if hashlib.sha256(data).hexdigest() != want:
        raise VisionError(f"{key.rsplit('/', 1)[-1]}: checksum mismatch")
    return data


def csv_chunks(data: bytes, size: int = 1 << 20):
    """The zip's CSV text in chunks without its header row (newer files have one): streamed into ClickHouse."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            with z.open(name) as fh:
                first = True
                while True:
                    chunk = fh.read(size)
                    if not chunk:
                        break
                    if first:
                        first = False
                        if chunk[:1].isalpha():
                            chunk = chunk[chunk.find(b"\n") + 1:]
                    yield chunk


def _rows(data: bytes):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            with z.open(name) as fh:
                for row in csv.reader(io.TextIOWrapper(fh, "utf-8")):
                    if row and row[0][:1].isdigit():   # header rows (newer files) start with a letter
                        yield row


def _ts(v: str) -> str:
    """A Vision time (ms; µs in newer spot files; or 'YYYY-MM-DD HH:MM:SS') as ClickHouse DateTime text (UTC)."""
    if "-" in v:
        return v[:19]
    n = int(float(v))
    if n > 10 ** 14:      # microseconds
        n //= 1000
    return datetime.fromtimestamp(n // 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse(dataset: str, symbol: str, data: bytes, contract: float = 0.0) -> dict:
    """table -> rows of one file. contract: a COIN-M contract's size in USD (their open interest is in contracts and
    its value in coins: the USD value is contracts × size)."""
    if dataset == "klines":
        k, f = [], []
        for r in _rows(data):
            t = _ts(r[0])
            k.append({"symbol": symbol, "timestamp": t, "open": float(r[1]), "high": float(r[2]), "low": float(r[3]),
                      "close": float(r[4]), "volume": float(r[5])})
            f.append({"symbol": symbol, "timestamp": t, "quote_volume": float(r[7]), "trades": int(float(r[8])),
                      "taker_buy_volume": float(r[9]), "taker_buy_quote_volume": float(r[10])})
        return {"backtest_1m_klines": k, "klines_1m_flow": f}
    if dataset == "funding":   # calc_time, funding_interval_hours, last_funding_rate (no mark price: filled from klines)
        out = []
        for r in _rows(data):
            t = _ts(r[0])
            out.append({"symbol": symbol, "funding_time": t[:17] + "00", "funding_rate": float(r[2]), "mark_price": 0.0})
        return {"funding_rates": out}
    if dataset == "metrics":
        out = []
        for r in _rows(data):
            g = lambda i: float(r[i]) if i < len(r) and r[i] not in ("", None) else 0.0   # noqa: E731
            out.append({"symbol": symbol, "timestamp": _ts(r[0]), "oi": g(2), "oi_usd": g(2) * contract if contract else g(3), "top_account_lsr": g(4),
                        "top_position_lsr": g(5), "global_lsr": g(6), "taker_buy_sell_ratio": g(7)})
        return {"futures_metrics_5m": out}
    if dataset == "book":   # timestamp (text), percentage, depth, notional
        return {"book_depth": [{"symbol": symbol, "timestamp": _ts(r[0]), "percentage": float(r[1]), "depth": float(r[2]),
                                "notional": float(r[3])} for r in _rows(data)]}
    raise ValueError(dataset)
