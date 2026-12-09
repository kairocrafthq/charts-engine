"""A User Engine's own small state in a JSON file (the engine has no app database):
today its data sources. Rows are replaced by key like the app database's tables (newest `updated_at` wins)."""
import json
import os
import threading

from . import config

_lock = threading.Lock()


def _path(table: str):
    return config.ENGINE_DATA_DIR / f"{table}.json"


def rows(table: str) -> list[dict]:
    with _lock:
        try:
            return json.loads(_path(table).read_text())
        except (FileNotFoundError, ValueError):
            return []


def upsert(table: str, new: list[dict], key: str = "id") -> None:
    with _lock:
        try:
            cur = json.loads(_path(table).read_text())
        except (FileNotFoundError, ValueError):
            cur = []
        by = {r[key]: r for r in cur}
        for r in new:
            old = by.get(r[key])
            if old is None or float(r.get("updated_at") or 0) >= float(old.get("updated_at") or 0):
                by[r[key]] = r
        config.ENGINE_DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _path(table).with_suffix(".tmp")
        tmp.write_text(json.dumps(list(by.values()), indent=1))
        os.chmod(tmp, 0o600)   # holds encrypted passwords
        tmp.replace(_path(table))
