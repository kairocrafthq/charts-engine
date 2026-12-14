"""The users' access tokens: the cloud signs a short-lived EdDSA JWT for the signed-in user with the user's id, name,
admin flag, plan and limits and publishes its public keys at `{CLOUD_URL}/api/auth/jwks`. The engine accepts
`Authorization: Bearer <token>`, verified with those keys (cached), and builds the user from the claims: it has no
users table."""
import json
import threading
import time
import urllib.request

from . import config, jwt
from .user import User

_lock = threading.Lock()
_jwks = {"keys": {}, "at": 0.0, "tried": 0.0}
_fetched = threading.Event()   # set after each fetch: requests without keys wait for the one fetching them
_verified: dict[str, tuple[float, User]] = {}
# why the last token of this thread was refused (the 401's message) and whether it counts towards the lock-out
_why = threading.local()
# a real token, only too old or too new (the sign-in lasted its time, a clock off): no one guessing tokens makes one
HONEST = ("Token expired", "Token not valid yet")


def refusal() -> tuple[str, bool]:
    """Why this thread's last token was refused, and whether it counts as a guess (a forged or malformed token)."""
    why = getattr(_why, "v", "") or "Login required"
    return why, why not in HONEST


class KeysUnavailable(Exception):
    """The cloud's public keys could not be fetched: no token can be checked (not the token's fault)."""


def _keys(refresh: bool = False) -> dict:
    """The cloud's public keys (cached 10 minutes). One request fetches them at a time, outside the lock: a slow cloud
    holds up only the requests that have no keys yet, not every signed-in request."""
    with _lock:
        stale = time.time() - _jwks["at"] > 600
        fetch = (refresh or stale) and time.time() - _jwks["tried"] > 30
        if fetch:
            _jwks["tried"] = time.time()
            _fetched.clear()
        keys = _jwks["keys"]
    if not fetch:
        if not keys:
            _fetched.wait(12)
            keys = _jwks["keys"]
        if not keys:
            raise KeysUnavailable("The cloud's keys are not reachable")
        return keys
    try:
        if not config.CLOUD_URL:
            raise KeysUnavailable("CLOUD_URL is not set")
        with urllib.request.urlopen(config.CLOUD_URL + "/api/auth/jwks", timeout=10) as r:
            got = jwt.keys_from_jwks(json.loads(r.read()))
        with _lock:
            _jwks["keys"], _jwks["at"] = got, time.time()
        return got
    except Exception as e:   # noqa: BLE001
        if not keys:
            raise KeysUnavailable(f"The cloud's keys are not reachable: {e}") from None
        return keys
    finally:
        _fetched.set()


def user_from_bearer(headers) -> User | None:
    """The user of a valid bearer token; None without one or for a refused token. KeysUnavailable when the cloud's
    keys cannot be fetched."""
    h = headers.get("Authorization") or ""
    if not h.lower().startswith("bearer "):
        return None
    token = h[7:].strip()
    _why.v = ""
    hit = _verified.get(token)
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        claims = jwt.decode(token, _keys(), audience=config.ENGINE_AUDIENCE, issuer=config.JWT_ISSUER)
    except jwt.JWTError as e:
        _why.v = str(e)
        if str(e) != "Unknown key":
            return None
        try:
            claims = jwt.decode(token, _keys(refresh=True), audience=config.ENGINE_AUDIENCE, issuer=config.JWT_ISSUER)
        except jwt.JWTError as e2:
            _why.v = str(e2)
            return None
    _why.v = ""
    u = User(id=str(claims["sub"]), username=str(claims.get("name") or ""), display_name=str(claims.get("dn") or ""),
                  email="", is_admin=bool(claims.get("adm")), auth_provider="cloud", plan=str(claims.get("plan") or ""),
                  plan_name=str(claims.get("plan_name") or ""),
                  limits=claims.get("limits") if isinstance(claims.get("limits"), dict) else {},
                  engine=str(claims.get("eng") or ""))
    if len(_verified) > 5000:
        _verified.clear()
    _verified[token] = (float(claims["exp"]), u)
    return u
