"""The User Engine's calls into the cloud.

The alert, paper and trading loops run where the market data is: on the User Engine. They read the users'
definitions (alerts, drawings, scripts, screens, strategies, papers, trading accounts) from the cloud and write their
results (alert events and log, paper trades, fills, positions) back. Instead of SQL, the engine calls a fixed set of
data functions by name (`POST {CLOUD_URL}/api/engine/rpc` with the engine key; arguments and results are JSON):

- `@user_fn`: the function's first argument is a user id; the cloud runs it only for a user of the engine.
- `@account_fn`: the cloud passes the engine's users itself (e.g. "the active alerts").

Here the decorated functions have no body: the decorator calls the cloud's function of the same module and name.
`tests/test_contract.py` lists the names, the cloud's tests check it serves each of them.
"""
import functools
import hashlib
import http.client
import json
import sys
import time
import urllib.error
import urllib.request

from . import config
from . import events

REGISTRY: dict[str, str] = {}       # "module.name" -> "user" | "account": the cloud functions this engine calls
ERRORS: dict[str, type] = {}        # application errors passed from the cloud to the engine (e.g. TradeError)


class RPCError(Exception):
    """A failed cloud call. `refused`: the cloud's signed refusal of this engine (engine/licence.py verify_refusal);
    anything else (no connection, DNS, a 5xx, a proxy's or CDN's 403) is an outage. `transient`: no connection, a 5xx
    or a broken answer (e.g. the cloud restarting for an update: a few seconds of 502)."""
    refused = False
    transient = False


_outage: dict = {}   # what (e.g. "Paper strategies") -> {"since", "told"}: the cloud not answering it
OUTAGE_GRACE = 180   # s: a short outage (an update of the cloud restarts it) is not reported; the loops try again


def quiet_outage(what: str, e: Exception) -> bool:
    """A transient cloud error in a loop that tries again by itself: True (handled) and quiet for OUTAGE_GRACE, then
    one warning; False for any other error (the caller reports it)."""
    if not getattr(e, "transient", False):
        return False
    o = _outage.setdefault(what, {"since": time.time(), "told": False})
    if not o["told"] and time.time() - o["since"] > OUTAGE_GRACE:
        o["told"] = True
        events.log("cloud.unreachable", f"{what}: the cloud has not answered for {int(time.time() - o['since'])} s ({e}); "
                   "tried again every few seconds", level="warn")
    return True


def outage_over(what: str) -> None:
    o = _outage.pop(what, None)
    if o and o["told"]:
        events.log("cloud.back", f"{what}: the cloud answers again (after {int(time.time() - o['since'])} s)")


def passthrough(cls: type) -> type:
    """Class decorator: an exception the engine re-raises when the cloud's function raised it."""
    ERRORS[cls.__name__] = cls
    return cls


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def engine_key() -> str:
    """This engine's key: ENGINE_KEY, else the one paired from the setup page (ENGINE_DATA_DIR/engine.json)."""
    if config.ENGINE_KEY:
        return config.ENGINE_KEY
    from . import localstore
    # the table also holds the licence token (id "licence"): the key's row by its id. The key is kept encrypted with
    # SECRET_KEY (engine/secretbox.py, like the other secrets): a copy of the data volume alone does not reveal it
    row = next((r for r in localstore.rows("engine") if r.get("id") == "key"), None) or {}
    if row.get("key_enc"):
        from . import secretbox
        try:
            return secretbox.decrypt(row["key_enc"])
        except secretbox.SecretError:
            return ""   # SECRET_KEY changed: pair it again
    return row.get("key") or ""   # an engine from before (seal_key() encrypts it at the start)


def _key_row(key: str) -> dict:
    from . import secretbox
    try:
        return {"id": "key", "key_enc": secretbox.encrypt(key), "updated_at": time.time()}
    except secretbox.SecretError:   # no SECRET_KEY (its page warns): as before, in the volume
        return {"id": "key", "key": key, "updated_at": time.time()}


def seal_key() -> None:
    """At the start: a key kept in plain text (an older engine) is encrypted with SECRET_KEY."""
    from . import localstore
    row = next((r for r in localstore.rows("engine") if r.get("id") == "key"), None) or {}
    if row.get("key") and not row.get("key_enc"):
        new = _key_row(row["key"])
        if "key_enc" in new:
            localstore.upsert("engine", [new])


_refused: dict[str, float] = {}   # key -> until when the loops pause (the cloud refused it: revoked)
REFUSED_PAUSE = 300


def ready() -> bool:
    """The loops have someone to work for: a key the cloud took (a refused key is tried again every few minutes) and
    a valid licence (no grace)."""
    key = engine_key()
    if not (config.CLOUD_URL and key) or _refused.get(key, 0) >= time.time():
        return False
    from . import licence
    return licence.ok()


def _address() -> str:
    """The engine's address for the account's other devices (access.py), sent with every call."""
    try:
        from . import access
        return access.public_url()
    except Exception:   # noqa: BLE001
        return ""


def _call_cloud(name: str, args: list, kwargs: dict, key: str | None = None):
    key = key or engine_key()
    if not config.CLOUD_URL or not key:
        raise RPCError("CLOUD_URL and an engine key must be set on a User Engine")
    body = json.dumps({"fn": name, "args": args, "kwargs": kwargs}, separators=(",", ":"), default=str).encode()
    req = urllib.request.Request(config.CLOUD_URL + "/api/engine/rpc", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-Engine-Key": key,
                                          "X-Engine-Url": _address()})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            out = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read())
            msg, refusal = err.get("error"), err.get("refusal")
        except Exception:
            msg, refusal = e.reason, None
        from . import licence
        refused = bool(e.code == 403 and refusal and licence.verify_refusal(refusal, key))
        if refused and key == engine_key():   # this engine's own key (not a call made with another one)
            licence.note_refused(str(msg))
        if not refused:   # an outage (a 5xx, a proxy's 403 …): try again in a while
            _refused[key] = max(_refused.get(key, 0), time.time() + 30)
        elif _refused.get(key, 0) < time.time():
            _refused[key] = time.time() + REFUSED_PAUSE
            events.log("cloud.refused", f"The cloud refused this engine's key ({msg}): pair it again (in the app: user menu → "
                       "User Engine…). Alerts and paper trading pause.", level="error")
        err = RPCError(f"cloud {name}: {e.code} {msg}")
        err.refused = refused
        err.transient = e.code >= 500
        raise err from None
    except (urllib.error.URLError, OSError) as e:
        _refused[key] = max(_refused.get(key, 0), time.time() + 30)   # the cloud is down: try again in a while
        err = RPCError(f"cloud not reachable ({name}): {getattr(e, 'reason', e)}")
        err.transient = True
        raise err from None
    except (ValueError, http.client.HTTPException) as e:   # not JSON (a proxy's page), a cut-off answer: an outage
        _refused[key] = max(_refused.get(key, 0), time.time() + 30)
        err = RPCError(f"cloud {name}: a broken answer ({type(e).__name__})")
        err.transient = True
        raise err from None
    if not isinstance(out, dict):
        raise RPCError(f"cloud {name}: a broken answer")
    if out.get("lic") and name != "licence.renew":
        from . import licence
        licence.note_state(out["lic"])
    if out.get("raise") in ERRORS:
        exc = ERRORS[out["raise"]](out.get("error") or "")
        exc.refusal = out.get("refusal")   # the cloud's signed refusal with a LicenceError
        raise exc
    return out.get("result")


def _wrap(kind: str):
    def deco(fn):
        name = f"{fn.__module__.rsplit('.', 1)[-1]}.{fn.__name__}"
        REGISTRY[name] = kind

        @functools.wraps(fn)
        def call(*args, **kwargs):
            if kind == "account":
                kwargs.pop("uids", None)   # the cloud decides whose data the engine gets
            return _call_cloud(name, list(args), kwargs)
        return call
    return deco


user_fn = _wrap("user")
account_fn = _wrap("account")


@account_fn
def whoami(uids: list[str] | None = None) -> list[str]:
    """The users the engine's key serves."""


def pair(user_id: str, key: str) -> list[str]:
    """Keep `key` (made on the cloud by `user_id`) as this engine's key. A key already set (by the env or an earlier
    pairing) is replaced only by one of its own users."""
    if config.ENGINE_KEY:
        raise ValueError("This engine's key is set by ENGINE_KEY in its environment")
    cur = engine_key()
    if cur:
        try:
            owners = _call_cloud("cloudrpc.whoami", [], {}, cur)
        except RPCError as e:
            if not e.refused:   # an outage: the engine keeps its owners (never "unpaired" because of an error)
                raise
            owners = []   # revoked (the cloud's signed refusal): its account may pair it again
        if owners and user_id not in owners:
            raise PermissionError("This engine is paired with another account")
    users = _call_cloud("cloudrpc.whoami", [], {}, key)
    if user_id not in users:
        raise PermissionError("The key belongs to another account")
    return _keep(key, users)


def pair_code(code: str, name: str = "") -> list[str]:
    """The setup page: redeem a one-time pairing code made in the app; the cloud answers with a new engine key for
    the code's account. Only an unpaired engine (or one whose key the cloud no longer knows) takes a code:
    re-pairing a working engine needs its key revoked in the app first."""
    if config.ENGINE_KEY:
        raise ValueError("This engine's key is set by ENGINE_KEY in its environment")
    if not config.CLOUD_URL:
        raise ValueError("CLOUD_URL is not set on this engine")
    cur = engine_key()
    if cur:
        try:
            owners = _call_cloud("cloudrpc.whoami", [], {}, cur)
        except RPCError as e:
            if not e.refused:   # an outage (no connection, a 5xx, a proxy's 403): not a revoked key
                raise
            owners = []   # revoked (the cloud's signed refusal)
        if owners:
            raise PermissionError("This engine is already paired; revoke its key in the app to pair it again")
    body = json.dumps({"code": code, "name": name}).encode()
    req = urllib.request.Request(config.CLOUD_URL + "/api/engine/redeem", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            key = json.loads(r.read())["key"]
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or str(e)
        except Exception:   # noqa: BLE001
            msg = str(e)
        raise ValueError(msg) from None
    except (urllib.error.URLError, OSError) as e:
        raise RPCError(f"The cloud is not reachable: {e}") from None
    return _keep(key, _call_cloud("cloudrpc.whoami", [], {}, key))


def _keep(key: str, users: list[str]) -> list[str]:
    from . import localstore
    localstore.upsert("engine", [_key_row(key)])
    _remember(key, users)
    _refused.pop(key, None)
    _status.update(at=time.time(), key=key, value={"paired": True, "users": users, "env": False})
    events.log("engine.paired", "Paired with your account: the licence comes next")
    from . import licence
    licence.renew_now("paired")
    return users


_status: dict = {"at": 0.0, "key": "", "value": None}
STATUS_TTL = 60


def status(fresh: bool = False) -> dict:
    """Whether the loops run and for whom (the cloud says; cached for a minute)."""
    key = engine_key()
    if not key:
        return {"paired": False, "users": [], "env": False}
    if not fresh and _status["key"] == key and _status["value"] and time.time() - _status["at"] < STATUS_TTL:
        return _status["value"]
    try:
        v = {"paired": True, "users": _call_cloud("cloudrpc.whoami", [], {}, key), "env": bool(config.ENGINE_KEY)}
        _remember(key, v["users"])
    except RPCError as e:
        # Only the cloud's signed refusal (a revoked key) leaves the engine without owners. Any other error (no
        # connection, a 5xx, a proxy's or CDN's 403) keeps who it belongs to: the last answer, kept on disk
        # across restarts; never "unpaired" (which would let any signed-in user use and re-pair it).
        known = _status["value"]["users"] if _status["key"] == key and _status["value"] else _remembered(key)
        v = {"paired": True, "users": [] if e.refused else list(known or []), "env": bool(config.ENGINE_KEY),
             "error": str(e)}
        if not e.refused and not known:
            v["unknown"] = True   # paired, its owners not known yet: owners() refuses everyone meanwhile
    _status.update(at=time.time(), key=key, value=v)
    return v


def _remembered(key: str) -> list[str]:
    from . import localstore
    row = next((r for r in localstore.rows("engine") if r.get("id") == "owners"), None) or {}
    return list(row.get("users") or []) if row.get("key_hash") == hash_key(key) else []


def _remember(key: str, users: list[str]) -> None:
    if users and users != _remembered(key):
        from . import localstore
        localstore.upsert("engine", [{"id": "owners", "key_hash": hash_key(key), "users": users, "updated_at": time.time()}])


def owners() -> list[str] | None:
    """The users this engine serves (its account), None while it is not paired (any signed-in user of the cloud may
    use it then, to pair it)."""
    st = status()
    if st.get("unknown"):
        return [""]   # paired, the cloud not reachable and its owners never seen: nobody (not "anyone")
    return st["users"] or None
