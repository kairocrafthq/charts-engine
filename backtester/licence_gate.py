"""The backtester answers only a licensed User Engine (LICENSE: the licence key functionality).

Every POST needs the engine's current licence JWT in `X-Licence` (engine/screener.py bt() sends it). The JWT must
carry the cloud's EdDSA signature (public keys from `{CLOUD_URL}/api/licence/jwks`, cached for an hour, read again for
an unknown key id), must not be expired (licences live about an hour), and must be for this product.
"""
import json
import os
import threading
import time
import urllib.request

AUDIENCE = 'kairocraft-licence'
PRODUCT = 'charts'


_keys = {'keys': {}, 'at': 0.0}
_lock = threading.Lock()
_ok = {}   # token -> exp of tokens verified already (the reference Ed25519 is slow)


def _jwks(refresh=False):
    import licjwt
    with _lock:
        if _keys['keys'] and not refresh and time.time() - _keys['at'] < 3600:
            return _keys['keys']
        if refresh and time.time() - _keys['at'] < 60:
            return _keys['keys']   # an unknown key id: at most one refresh a minute
        url = os.environ.get('CLOUD_URL', '').rstrip('/') + '/api/licence/jwks'
        with urllib.request.urlopen(url, timeout=15) as r:
            _keys.update(keys=licjwt.keys_from_jwks(json.loads(r.read())), at=time.time())
        return _keys['keys']


def check(token: str) -> str | None:
    """None when the call may run, else why not."""
    if not token:
        return 'This backtester runs only for a licensed User Engine (no licence sent).'
    now = time.time()
    if _ok.get(token, 0) > now:
        return None
    import licjwt
    try:
        try:
            claims = licjwt.decode(token, _jwks(), audience=AUDIENCE, now=now)
        except licjwt.JWTError as e:
            if str(e) != 'Unknown key':
                raise
            claims = licjwt.decode(token, _jwks(refresh=True), audience=AUDIENCE, now=now)
    except licjwt.JWTError as e:
        return f'The User Engine licence is not valid ({e}).'
    except OSError as e:
        return f'The licence could not be checked: the cloud is not reachable ({e}).'
    if claims.get('product') != PRODUCT:
        return 'The licence is for another product.'
    if len(_ok) > 100:
        _ok.clear()
    _ok[token] = claims['exp']
    return None
