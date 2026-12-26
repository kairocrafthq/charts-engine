"""User Engine licences.

The cloud signs a licence JWT (EdDSA, LICENCE_HOURS valid) for a paired engine whose account's plan includes User
Engines (`user_engines`: Premium 1); the engine renews it every LICENCE_RENEW_MIN through its engine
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
import threading
import time
import urllib.request
import json

from . import cloudrpc, config, jwt
from . import events

PRODUCT = "charts"


@cloudrpc.passthrough
class LicenceError(Exception):
    pass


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
            raise CloudUnreachable(f"The cloud's licence keys are not reachable: {e}") from None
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


REFUSAL_MAX_AGE = 900   # a refusal counts for 15 minutes after the cloud issued it (iat)
REFUSAL_SKEW = 300      # a refusal issued "in the future" by up to this much (clocks differ)


class CloudUnreachable(LicenceError):
    """The cloud's licence keys could not be fetched: an outage, not a refusal."""


def verify_refusal(token: str, key: str, now: float | None = None) -> str | None:
    """The reason of the cloud's signed refusal of this engine (its key), None when it is not one: unsigned, signed
    by another key, for another engine, expired, or issued more than 15 minutes ago (checked here from its iat,
    whatever exp the token carries; 5 minutes of clock skew allowed). Only this stops the collector (no outage does)."""
    if not token or not key:
        return None
    try:
        c = jwt.decode(token, _cloud_keys(), audience=config.REFUSAL_AUDIENCE, issuer=config.JWT_ISSUER, now=now)
    except (jwt.JWTError, LicenceError):
        return None
    if c.get("kh") != cloudrpc.hash_key(key)[:16] or c.get("product") != PRODUCT:
        return None
    t = time.time() if now is None else now
    try:
        iat = float(c["iat"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (t - REFUSAL_MAX_AGE <= iat <= t + REFUSAL_SKEW):
        return None
    return str(c.get("reason") or "refused")


# ---- collecting while the cloud is unreachable (decided 2026-12-09): an engine that has held a valid licence may
# keep its collector running when the licence expires only because the cloud could not be reached, for at most
# COLLECT_OFFLINE_DAYS after it expired; a signed refusal (revoked, plan, copy) stops it at once. Kept in the
# engine's store ({kh, until, refused}) so a restart while offline changes nothing. The API never serves offline.
def _collect_row() -> dict:
    from . import localstore
    return next((r for r in localstore.rows("engine") if r.get("id") == "collect"), None) or {}


def _note_collect(claims: dict | None = None, refused: bool = False) -> None:
    from . import localstore
    key = cloudrpc.engine_key()
    if not key:
        return
    kh = cloudrpc.hash_key(key)[:16]
    row = _collect_row()
    if claims is not None:
        new = {"id": "collect", "kh": kh, "until": int(claims["exp"]), "refused": False}
    elif refused:
        new = {**row, "id": "collect", "kh": kh, "until": int(row.get("until") or 0), "refused": True}
    else:
        return
    if {k: row.get(k) for k in ("kh", "until", "refused")} != {k: new[k] for k in ("kh", "until", "refused")}:
        localstore.upsert("engine", [{**new, "updated_at": time.time()}])


def collect_status() -> dict:
    """Whether the collector may run: {"ok", "offline_until" (when collecting without a licence), "error"}."""
    if ok():
        return {"ok": True, "offline_until": 0, "error": ""}
    key = cloudrpc.engine_key()
    row = _collect_row()
    if not key or row.get("kh") != cloudrpc.hash_key(key)[:16] or not row.get("until"):
        return {"ok": False, "offline_until": 0, "error": "the engine has no valid licence"}
    if row.get("refused"):
        return {"ok": False, "offline_until": 0, "error": "the cloud refused this engine's licence"}
    until = int(row["until"] + config.COLLECT_OFFLINE_DAYS * 86400)
    if time.time() >= until:
        return {"ok": False, "offline_until": 0,
                "error": f"the cloud has not been reachable for {config.COLLECT_OFFLINE_DAYS:g} days since the licence expired"}
    return {"ok": True, "offline_until": until, "error": ""}


def collect_ok() -> bool:
    return collect_status()["ok"]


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
        if verify_refusal(getattr(e, "refusal", None) or "", key):   # the cloud's signed refusal: it ends now
            _drop(str(e), refused=True)
        else:   # unsigned, or the keys not reachable: like an outage, the current token holds until it expires
            with _tlock:
                _tok.update(error=f"renewal failed: {e}", want=False)
        return False
    except cloudrpc.RPCError as e:
        if e.refused:   # 403 with the cloud's signed refusal (a revoked key)
            _drop("the engine key was refused (revoked)", refused=True)
            return False
        with _tlock:   # an outage (no connection, DNS, a 5xx, a proxy's 403): the token holds until it expires
            _tok.update(error=f"renewal failed: {e}", want=False)
        return False
    with _tlock:
        _tok.update(token=out["token"], claims=claims, error="", at=time.time(), want=False)
        # a newer release, as the cloud tells it with each renewal (the setup page's notice; the engine itself never
        # asks GitHub): only the fields the page shows
        u = out.get("update") if isinstance(out.get("update"), dict) else None
        _tok["update"] = {k: u.get(k) for k in ("latest", "current", "note", "notes_url", "installer", "steps", "warning")} if u else None
    _note_collect(claims)
    try:   # the collector's offline grace ends now (its own loop looks at the licence only every few minutes)
        from .collector import core
        core._st["offline_until"] = 0
    except Exception:   # noqa: BLE001
        pass
    from . import localstore
    localstore.upsert("engine", [{"id": "licence", "token": out["token"], "updated_at": time.time()}])
    if reason:
        events.log("licence.renewed", f"Licence renewed ({reason}): {claims['plan'].capitalize()}, valid until "
                   f"{time.strftime('%Y-%m-%d %H:%M', time.gmtime(claims['exp']))} UTC", plan=claims["plan"], reason=reason)
    return True


_app_try = {"at": 0.0, "busy": False}
APP_RETRY_SEC = 15


def on_app_request() -> None:
    """A signed-in request from the app: the user has the app open, so the cloud is most likely reachable again (after
    a power cut or an outage). Without a valid licence (expired; the collector on its offline grace) it is renewed now
    in the background, not at the loop's next try; at most every APP_RETRY_SEC, one at a time. A refused engine
    (revoked) is not asked again here."""
    if _tok["claims"] and _tok["claims"]["exp"] > time.time() and not _tok["error"]:
        return
    if "refused" in (_tok["error"] or "") or "revoked" in (_tok["error"] or ""):
        return
    now = time.time()
    with _tlock:
        if _app_try["busy"] or now - _app_try["at"] < APP_RETRY_SEC:
            return
        _app_try.update(at=now, busy=True)

    def go():
        try:
            renew_now("the app was opened")
        finally:
            _app_try["busy"] = False
    threading.Thread(target=go, daemon=True, name="licence-app").start()


def _drop(why: str, refused: bool = False) -> None:
    with _tlock:
        if _tok["claims"] or _tok["error"] != why:
            events.log("licence.lost", f"No valid licence: {why}. The engine serves nothing until it renews.", level="error")
        _tok.update(token="", claims=None, error=why, at=time.time(), want=False)
    if refused:
        _note_collect(refused=True)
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
    if _tok.get("claims") or not _collect_row().get("refused"):
        _drop(f"the engine key was refused ({msg})", refused=True)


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


def update() -> dict | None:
    """The newer release the cloud named at the last renewal (None: up to date, or not told)."""
    return _tok.get("update")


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
            _note_collect(claims)
        except LicenceError:
            pass

    def loop():
        last_key = None
        while True:
            key = None
            try:   # this thread must never end: without it the licence is not renewed and the engine stops in a day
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
            except Exception as e:   # noqa: BLE001
                events.log("licence.error", f"The licence renewal failed (tried again in a minute): {type(e).__name__}: {e}", level="warn")
            last_key = key
            time.sleep(20 if not _tok["claims"] else 60)
    threading.Thread(target=loop, daemon=True, name="licence").start()
