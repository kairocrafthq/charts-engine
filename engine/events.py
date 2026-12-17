"""The engine's events: one JSON line per event on stderr (as the cloud's logs, backend/log.py: ts, level, svc, event,
msg and fields), and the same events kept for the engine's page (Activity) and its diagnostics download.

    events.log("licence.renewed", "Licence renewed: Premium, valid until 14:05", plan="premium")
    events.log("collector.ws", "Binance websocket dropped; reconnecting", level="warn")

msg is a sentence for a person (the page shows it as is); fields are for searching the logs. Secrets never get in:
fields named like one are "[redacted]", and bearer tokens, JWTs, passwords in URLs and e-mail addresses are masked in
every string (the page and the diagnostics are seen by people, possibly sent to support).

Retention: the kept events live in ENGINE_DATA_DIR/activity.jsonl, pruned to LOG_RETENTION_DAYS (default 14) and at
most MAX_BYTES; Docker's own log files are rotated by the compose file (json-file, max-size / max-file).
"""
import collections
import datetime
import json
import os
import re
import sys
import threading
import time

from . import config

LEVELS = {"debug": 10, "info": 20, "warn": 30, "error": 40}
MIN = LEVELS.get((os.environ.get("LOG_LEVEL") or "info").lower(), 20)
RETENTION_DAYS = max(1, min(365, int(os.environ.get("LOG_RETENTION_DAYS") or 14)))
MAX_BYTES = 5 * 1024 * 1024   # the kept events' file: pruned to half when over
KEEP = 2000                   # events in memory (the page reads these)

_SECRET_KEY = re.compile(r"pass|token|secret|key|authori[sz]ation|cookie|otp|signature", re.I)
_MASKS = [
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [redacted]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"), "[jwt]"),
    (re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|key)=([^&\s\"']+)"), r"\1=[redacted]"),
    (re.compile(r"(?i)(\w+://)([^:/@\s]+):([^@/\s]+)@"), r"\1\2:[redacted]@"),   # user:password@ in a URL
    (re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"), r"\1…@\2"),
]
_lock = threading.Lock()
_mem: collections.deque = collections.deque(maxlen=KEEP)
_loaded = False


def redact(s: str) -> str:
    for rx, rep in _MASKS:
        s = rx.sub(rep, s)
    return s


def _clean(v, depth=0):
    if isinstance(v, dict):
        return {k: ("[redacted]" if _SECRET_KEY.search(str(k)) else _clean(x, depth + 1)) for k, x in list(v.items())[:30]} if depth < 3 else "…"
    if isinstance(v, (list, tuple)):
        return [_clean(x, depth + 1) for x in list(v)[:20]] if depth < 3 else "…"
    if isinstance(v, str):
        return redact(v[:1000])
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    return redact(str(v)[:300])


def scrub(v):
    """_clean without its size cuts (the diagnostics file): every field named like a secret out, every string masked."""
    if isinstance(v, dict):
        return {k: ("[redacted]" if _SECRET_KEY.search(str(k)) and not isinstance(x, bool) else scrub(x)) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [scrub(x) for x in v]
    if isinstance(v, str):
        return redact(v[:4000])
    return v


def _path():
    d = config.ENGINE_DATA_DIR
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return d / "activity.jsonl"


def _load() -> None:
    """The kept events of earlier runs, within the retention (once, at the first use)."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    p = _path()
    if not p or not p.exists():
        return
    cut = time.time() - RETENTION_DAYS * 86400
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines()[-KEEP:]:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("t", 0) >= cut:
                _mem.append(e)
    except OSError:
        pass


def prune() -> int:
    """Drops the kept events older than the retention (and halves the file when it is over MAX_BYTES); returns how
    many were dropped. Called at start and once an hour."""
    p = _path()
    if not p or not p.exists():
        return 0
    cut = time.time() - RETENTION_DAYS * 86400
    with _lock:
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return 0
        keep = []
        for line in lines:
            try:
                if json.loads(line).get("t", 0) >= cut:
                    keep.append(line)
            except ValueError:
                continue
        while keep and sum(len(x) + 1 for x in keep) > MAX_BYTES:
            keep = keep[len(keep) // 2:]
        if len(keep) != len(lines):
            tmp = p.with_suffix(".tmp")
            tmp.write_text("".join(x + "\n" for x in keep), encoding="utf-8")
            os.replace(tmp, p)
        while _mem and _mem[0].get("t", 0) < cut:
            _mem.popleft()
    return len(lines) - len(keep)


def log(event: str, msg: str = "", level: str = "info", keep: bool = True, **fields) -> None:
    """One event: a JSON line on stderr; kept for the page (keep=False: the log line only, for chatty ones)."""
    if LEVELS.get(level, 20) < MIN:
        return
    now = time.time()
    msg = redact(str(msg))[:500]
    f = _clean(fields)
    line = {"ts": datetime.datetime.fromtimestamp(now, datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": level, "svc": "engine", "event": event, "msg": msg, **f}
    try:
        sys.stderr.write(json.dumps(line, default=str, separators=(",", ":"), ensure_ascii=False) + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass
    if not keep:
        return
    e = {"t": round(now, 3), "level": level, "event": event, "msg": msg, **({"f": f} if f else {})}
    with _lock:
        _load()
        _mem.append(e)
        p = _path()
        if p:
            try:
                with open(p, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(e, default=str, separators=(",", ":"), ensure_ascii=False) + "\n")
            except OSError:
                pass


def recent(limit: int = 300, level: str = "", before: float = 0) -> list[dict]:
    """The newest kept events first (the page's Activity): at least `level`, older than `before` (paging)."""
    lv = LEVELS.get(level, 0)
    with _lock:
        _load()
        items = list(_mem)
    out = [e for e in reversed(items) if LEVELS.get(e.get("level"), 20) >= lv and (not before or e["t"] < before)]
    return out[:max(1, min(limit, KEEP))]


def counts(hours: int = 24) -> dict:
    cut = time.time() - hours * 3600
    with _lock:
        _load()
        c = collections.Counter(e.get("level") for e in _mem if e.get("t", 0) >= cut)
    return {"warn": c.get("warn", 0), "error": c.get("error", 0)}


def start_pruner() -> None:
    def loop():
        while True:
            try:
                prune()
            except Exception:   # noqa: BLE001
                pass
            time.sleep(3600)
    threading.Thread(target=loop, name="events-prune", daemon=True).start()
