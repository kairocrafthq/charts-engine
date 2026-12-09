"""User Engine licences.

The cloud signs a licence JWT (EdDSA, LICENCE_HOURS valid) for a paired engine whose account's plan includes User
Engines (`user_engines`: Premium 1, Unlimited any); the engine renews it every LICENCE_RENEW_MIN through its engine
key (cloudrpc) and serves nothing without a valid one (no grace): neither its API (bar the version, pairing and
licence status) nor its alert / paper / order loops.

Claims: iss, aud, sub (the engine id), kh (a hash prefix of the engine key: a token works only on its engine),
product, account_id, plan, limits, engines_allowed, st (the account's licence state), iat, exp. Every answer of the
cloud to an engine call carries the account's current state; when it differs from the token's `st` (a plan change,
a refund, more or fewer engines allowed) the engine renews at once, and a revoked key fails its next call and
drops the licence. Clones: an engine id renewing from a second fingerprint within CLONE_WINDOW_MIN is refused and
the owner mailed; after a longer silence the new fingerprint is taken (a move or reinstall).
"""
import hashlib
import secrets
import sys
import threading
import time
import urllib.request
import json

from . import cloudrpc, config, jwt

PRODUCT = "charts"


@cloudrpc.passthrough
class LicenceError(Exception):
    pass


# ================================================================ the cloud: keys, issuing, state, events


_state_cache: dict[str, tuple[float, str, dict]] = {}
_state_lock = threading.Lock()


# ================================================================ the engine: the token, its checks, the renewal loop
_tok: dict = {"token": "", "claims": None, "error": "not renewed yet", "at": 0.0, "want": False}
_keys: dict = {"keys": {}, "at": 0.0}
_tlock = threading.Lock()


def _cloud_keys(refresh: bool = False) -> dict:
    if _keys["keys"] and not refresh and time.time() - _keys["at"] < 3600:
        return _keys["keys"]
    try:
        with urllib.request.urlopen(config.CLOUD_URL + "/api/licence/jwks", timeout=15) as r:
            _keys.update(keys=jwt.keys_from_jwks(json.loads(r.read())), at=time.time())
    except Exception as e:   # noqa: BLE001
        if not _keys["keys"]:
            raise LicenceError(f"The cloud's licence keys are not reachable: {e}") from None
    return _keys["keys"]


def fingerprint() -> str:
    """This machine and install: /etc/machine-id (the host's when mounted) and an install id kept with the engine."""
    from . import localstore
    row = next((r for r in localstore.rows("engine") if r.get("id") == "install"), None)
    if not row:
        row = {"id": "install", "install": secrets.token_hex(12), "updated_at": time.time()}
        localstore.upsert("engine", [row])
    mid = ""
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            mid = open(p).read().strip()
            break
        except OSError:
            pass
    return hashlib.sha256(f"{mid}|{row['install']}".encode()).hexdigest()[:32]


def check_token(token: str, keys: dict, key: str, now: float | None = None) -> dict:
    """The claims of a valid licence for the engine with `key`; LicenceError says why not."""
    if not token:
        raise LicenceError("no licence yet")
    try:
        claims = jwt.decode(token, keys, audience=config.LICENCE_AUDIENCE, issuer=config.JWT_ISSUER, now=now)
    except jwt.JWTError as e:
        raise LicenceError(f"the licence is not valid ({e})") from None
    if claims.get("kh") != cloudrpc.hash_key(key)[:16]:
        raise LicenceError("the licence belongs to another engine")
    if claims.get("product") != PRODUCT:
        raise LicenceError("the licence is for another product")
    return claims


def renew_now(reason: str = "") -> bool:
    """ask the cloud for a new licence; keeps the error when refused (no grace: a refusal ends it)."""
    key = cloudrpc.engine_key()
    if not key:
        with _tlock:
            _tok.update(token="", claims=None, error="not paired", at=time.time(), want=False)
        return False
    try:
        build = json.loads((config.ROOT / "package.json").read_text()).get("version", "")
    except (OSError, ValueError):
        build = ""
    try:
        out = cloudrpc._call_cloud("licence.renew", [], {"fingerprint": fingerprint(), "version": build}, key)
        claims = check_token(out["token"], _cloud_keys(), key)
    except LicenceError as e:
        _drop(str(e))
        return False
    except cloudrpc.RPCError as e:
        with _tlock:   # the cloud is not reachable: the current token holds until it expires (then: no licence)
            _tok.update(error=f"renewal failed: {e}", want=False)
            if "403" in str(e):
                _tok.update(token="", claims=None, error="the engine key was refused (revoked)")
        return False
    with _tlock:
        _tok.update(token=out["token"], claims=claims, error="", at=time.time(), want=False)
    from . import localstore
    localstore.upsert("engine", [{"id": "licence", "token": out["token"], "updated_at": time.time()}])
    if reason:
        print(f"User Engine: licence renewed ({reason}): {claims['plan']}, until "
              f"{time.strftime('%Y-%m-%d %H:%M', time.gmtime(claims['exp']))} UTC", file=sys.stderr)
    return True


def _drop(why: str) -> None:
    with _tlock:
        if _tok["claims"] or _tok["error"] != why:
            print(f"User Engine: no valid licence: {why}", file=sys.stderr)
        _tok.update(token="", claims=None, error=why, at=time.time(), want=False)
    from . import localstore
    localstore.upsert("engine", [{"id": "licence", "token": "", "updated_at": time.time()}])


def note_state(st: str) -> None:
    """Every cloud answer carries the account's licence state: a different one renews now (in the background)."""
    c = _tok.get("claims")
    if c and c.get("st") != st and not _tok["want"]:
        _tok["want"] = True
        threading.Thread(target=renew_now, args=("the plan changed",), daemon=True).start()


def note_refused(msg: str) -> None:
    """The cloud refused this engine's key: the licence ends at once."""
    if _tok.get("claims"):
        _drop(f"the engine key was refused ({msg})")


def status() -> dict:
    """whether this engine may serve, and why not."""
    key = cloudrpc.engine_key()
    if not key:
        return {"ok": False, "error": "This User Engine is not paired: pair it with your account (user menu → User Engine…)"}
    c = _tok.get("claims")   # verified when it arrived: here its expiry and its engine
    if c and c["exp"] < time.time():
        _drop("the licence expired (the cloud was not reachable to renew it)")
        c = None
    elif c and c.get("kh") != cloudrpc.hash_key(key)[:16]:
        _drop("the engine was paired with another key")
        c = None
    if not c:
        return {"ok": False, "error": f"This User Engine has no valid licence: {_tok['error']}"}
    return {"ok": True, "engine_id": c["sub"], "plan": c["plan"], "exp": c["exp"], "renewed_at": int(_tok["at"]),
            "engines_allowed": c.get("engines_allowed")}


def ok() -> bool:
    return status()["ok"]


def start_loop() -> None:
    """the licence from the last run (while it is valid), then a renewal every LICENCE_RENEW_MIN."""
    from . import localstore
    row = next((r for r in localstore.rows("engine") if r.get("id") == "licence"), None)
    key = cloudrpc.engine_key()
    if row and row.get("token") and key:
        try:
            claims = check_token(row["token"], _cloud_keys(), key)
            _tok.update(token=row["token"], claims=claims, error="", at=time.time())
        except LicenceError:
            pass

    def loop():
        last_key = None
        while True:
            key = cloudrpc.engine_key()
            due = time.time() - _tok["at"] > config.LICENCE_RENEW_MIN * 60 or not _tok["claims"] or key != last_key
            if key and due:
                renew_now("start" if last_key is None else "")
            elif key and _tok["claims"]:
                # a call a minute: its answer carries the account's state (a plan change renews at once) and a
                # revoked key is refused (the licence ends)
                cloudrpc.status(fresh=True)
            elif not key:
                _drop("not paired")
            last_key = key
            time.sleep(20 if not _tok["claims"] else 60)
    threading.Thread(target=loop, daemon=True, name="licence").start()
