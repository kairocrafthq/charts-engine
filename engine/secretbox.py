"""The secrets the engine stores: the data sources' ClickHouse passwords, the collector sources' API keys, the
tunnel tokens. Encrypted with Fernet (the `cryptography` library: AES-128-CBC + HMAC-SHA256, a random IV per value).

The key is NOT in the data volume, so a copy of the volume alone does not reveal them:
- SECRET_KEY (environment; the installer writes a random one to the engine folder's .env), or
- SECRET_KEY_FILE, a file with it (a Docker secret: /run/secrets/…).

Older engines kept a key in the volume (/data/secret.key) and used their own stream cipher. migrate() (at start)
re-encrypts every stored secret with Fernet and the key above, then deletes /data/secret.key. Without SECRET_KEY an
older engine goes on with the volume's key and its page says so.

Values: "f1:" + a Fernet token. Without the prefix: the old format (base64 of nonce | tag | ciphertext).
"""
import base64
import hashlib
import hmac
import logging
import os

from cryptography.fernet import Fernet, InvalidToken

from . import config, localstore

log = logging.getLogger("engine.secretbox")
PREFIX = "f1:"


class SecretError(ValueError):
    pass


def _legacy_file():
    return config.ENGINE_DATA_DIR / "secret.key"


def _read(path) -> str:
    try:
        with open(path) as f:
            return f.read().strip()
    except (FileNotFoundError, IsADirectoryError, PermissionError):
        return ""


def _configured() -> str:
    """The key the engine is given: SECRET_KEY, or the file SECRET_KEY_FILE names."""
    k = os.environ.get("SECRET_KEY", "").strip()
    if k:
        return k
    f = os.environ.get("SECRET_KEY_FILE", "").strip()
    return _read(f) if f else ""


def _key() -> str:
    """The key new values are encrypted with: the configured one, else an older engine's key in the volume."""
    return _configured() or _read(_legacy_file())


def status() -> dict:
    """Where the key comes from, for the engine's page: env / file (good), volume (an older engine), missing."""
    if os.environ.get("SECRET_KEY", "").strip():
        return {"key": "env"}
    if os.environ.get("SECRET_KEY_FILE", "").strip() and _configured():
        return {"key": "file"}
    if _read(_legacy_file()):
        return {"key": "volume", "warning": "The key that encrypts your passwords and API keys is in the data "
                "volume (an older installation). Run the installer again, or set SECRET_KEY: see the README."}
    return {"key": "missing", "warning": "SECRET_KEY is not set: passwords and API keys cannot be saved. Run the "
            "installer again, or set SECRET_KEY: see the README."}


def _fernet(material: str) -> Fernet:
    # SECRET_KEY is any long random string (the installer: 64 random letters and digits); Fernet wants 32 bytes, base64
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(material.encode()).digest()))


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    k = _key()
    if not k:
        raise SecretError(status()["warning"])
    return PREFIX + _fernet(k).encrypt(plain.encode()).decode()


def _materials() -> list[str]:
    out = []
    for m in (_configured(), _read(_legacy_file())):
        if m and m not in out:
            out.append(m)
    return out


def _legacy_decrypt(token: str, material: str) -> str:
    """The format of engines before Fernet (SHA-256 keystream + HMAC tag): read only, to migrate."""
    key = hashlib.sha256(material.encode()).digest()
    raw = base64.b64decode(token)
    nonce, tag, ct = raw[:16], raw[16:32], raw[32:]
    if len(raw) < 32 or not hmac.compare_digest(tag, hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]):
        raise SecretError("wrong key")
    stream, ctr = b"", 0
    while len(stream) < len(ct):
        stream += hashlib.sha256(key + nonce + ctr.to_bytes(8, "big")).digest()
        ctr += 1
    return bytes(a ^ b for a, b in zip(ct, stream)).decode()


def decrypt(token: str) -> str:
    if not token:
        return ""
    for m in _materials():
        try:
            if token.startswith(PREFIX):
                return _fernet(m).decrypt(token[len(PREFIX):].encode()).decode()
            return _legacy_decrypt(token, m)
        except (InvalidToken, SecretError, ValueError):
            continue
    raise SecretError("Cannot decrypt a stored secret (SECRET_KEY changed?): enter it again")


# ------------------------------------------------------------------ migration
# (table, row id or None for every row, the fields; "plugins" = the collector sources' key / secret)
_STORED = (("datasources", None, ("password_enc",)), ("access", "settings", ("ts_authkey", "cf_token")),
           ("collector", "settings", ("plugins",)))


def _reseal(v: str) -> tuple[str, bool]:
    """(the value in the current format and key, changed?)"""
    if not v:
        return v, False
    plain = decrypt(v)
    k = _configured() or _read(_legacy_file())
    if v.startswith(PREFIX):
        try:
            _fernet(k).decrypt(v[len(PREFIX):].encode())
            return v, False                       # already Fernet with the current key
        except InvalidToken:
            pass
    return encrypt(plain), True


def migrate() -> dict:
    """Every stored secret in Fernet with the configured key; then /data/secret.key is deleted (when SECRET_KEY
    or SECRET_KEY_FILE is set). A value that cannot be read is left as it is (entered again on the page)."""
    if not _key():
        return {"migrated": 0}
    changed, failed = 0, 0
    for table, rid, fields in _STORED:
        out = []
        for r in localstore.rows(table):
            if rid is not None and r.get("id") != rid:
                continue
            r2, dirty = dict(r), False
            for f in fields:
                try:
                    if f == "plugins":
                        plugins = {}
                        for pid, c in (r.get("plugins") or {}).items():
                            c2 = dict(c)
                            for k in ("key", "secret"):
                                if c2.get(k):
                                    c2[k], d = _reseal(c2[k])
                                    dirty |= d
                            plugins[pid] = c2
                        r2["plugins"] = plugins
                    elif r.get(f):
                        r2[f], d = _reseal(r[f])
                        dirty |= d
                except SecretError:
                    failed += 1
            if dirty:
                out.append(r2)
                changed += 1
        if out:
            localstore.upsert(table, out)
    legacy = _legacy_file()
    if _configured() and legacy.exists() and not failed:
        legacy.unlink()
        log.info("secrets: the old key in the data volume was deleted")
    if changed:
        log.info("secrets: %d stored row(s) re-encrypted with Fernet", changed)
    return {"migrated": changed, "failed": failed}
