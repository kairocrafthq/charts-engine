"""JWTs signed with EdDSA (Ed25519), stdlib only.

The cloud signs short-lived access tokens for the User Engine (and later the licence tokens); a User Engine verifies
them with the cloud's public keys (`GET /api/auth/jwks`) and never holds a private key. Ed25519 per RFC 8032
(the reference arithmetic, fast enough for a few verifications a minute: verified tokens are cached by the caller).
When Zitadel arrives (25.3) the users' tokens come from its JWKS instead; the verification stays.
"""
import base64
import hashlib
import hmac
import json
import os
import time

# ---------------------------------------------------------------- Ed25519 (RFC 8032, section 5.1)
_p = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_d = -121665 * pow(121666, _p - 2, _p) % _p
_I = pow(2, (_p - 1) // 4, _p)


def _inv(x):
    return pow(x, _p - 2, _p)


def _add(P, Q):
    x1, y1, z1, t1 = P
    x2, y2, z2, t2 = Q
    a = (y1 - x1) * (y2 - x2) % _p
    b = (y1 + x1) * (y2 + x2) % _p
    c = t1 * 2 * _d * t2 % _p
    dd = z1 * 2 * z2 % _p
    e, f, g, h = b - a, dd - c, dd + c, b + a
    return (e * f % _p, g * h % _p, f * g % _p, e * h % _p)


def _mul(s, P):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _add(Q, P)
        P = _add(P, P)
        s >>= 1
    return Q


def _eq(P, Q):
    x1, y1, z1, _ = P
    x2, y2, z2, _ = Q
    return (x1 * z2 - x2 * z1) % _p == 0 and (y1 * z2 - y2 * z1) % _p == 0


def _recover_x(y, sign):
    if y >= _p:
        return None
    x2 = (y * y - 1) * _inv(_d * y * y + 1)
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_p + 3) // 8, _p)
    if (x * x - x2) % _p != 0:
        x = x * _I % _p
    if (x * x - x2) % _p != 0:
        return None
    if (x & 1) != sign:
        x = _p - x
    return x


_gy = 4 * _inv(5) % _p
_gx = _recover_x(_gy, 0)
_G = (_gx, _gy, 1, _gx * _gy % _p)


def _compress(P):
    x, y, z, _ = P
    zi = _inv(z)
    x, y = x * zi % _p, y * zi % _p
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decompress(s: bytes):
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _p)


def _sha512_int(b: bytes) -> int:
    return int.from_bytes(hashlib.sha512(b).digest(), "little")


def _expand(secret: bytes):
    h = hashlib.sha512(secret).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(secret: bytes) -> bytes:
    a, _ = _expand(secret)
    return _compress(_mul(a, _G))


def sign(secret: bytes, msg: bytes) -> bytes:
    a, prefix = _expand(secret)
    A = _compress(_mul(a, _G))
    r = _sha512_int(prefix + msg) % _L
    R = _compress(_mul(r, _G))
    h = _sha512_int(R + A + msg) % _L
    s = (r + h * a) % _L
    return R + int.to_bytes(s, 32, "little")


try:   # the engine's image has cryptography: its Ed25519 is ~1000x faster (a flood of forged tokens costs no CPU)
    from cryptography.exceptions import InvalidSignature as _InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey as _Ed25519PublicKey
except ImportError:   # pragma: no cover
    _Ed25519PublicKey = None


def verify(public: bytes, msg: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    if _Ed25519PublicKey is not None:
        try:
            _Ed25519PublicKey.from_public_bytes(public).verify(signature, msg)
            return True
        except (_InvalidSignature, ValueError):
            return False
    return _verify_py(public, msg, signature)


def _verify_py(public: bytes, msg: bytes, signature: bytes) -> bool:
    A = _decompress(public)
    R = _decompress(signature[:32])
    if not A or not R:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    h = _sha512_int(signature[:32] + public + msg) % _L
    return _eq(_mul(s, _G), _add(R, _mul(h, A)))


# ---------------------------------------------------------------- RS256 (RSASSA-PKCS1-v1_5 with SHA-256, RFC 8017)
# Zitadel signs its access tokens with RSA; verifying needs only modular exponentiation.
_SHA256_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def verify_rs256(n: int, e: int, msg: bytes, signature: bytes) -> bool:
    k = (n.bit_length() + 7) // 8
    if len(signature) != k or k < 256:   # at least 2048-bit keys
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = _SHA256_INFO + hashlib.sha256(msg).digest()
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


# ---------------------------------------------------------------- JWT (EdDSA, RS256)
class JWTError(Exception):
    pass


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def kid_of(public: bytes) -> str:
    return hashlib.sha256(public).hexdigest()[:16]


def encode(claims: dict, secret: bytes) -> str:
    pub = public_key(secret)
    head = b64u(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": kid_of(pub)}, separators=(",", ":")).encode())
    body = b64u(json.dumps(claims, separators=(",", ":")).encode())
    sig = sign(secret, f"{head}.{body}".encode())
    return f"{head}.{body}.{b64u(sig)}"


def decode(token: str, keys: dict[str, bytes], audience: str | None = None, issuer: str | None = None,
           leeway: int = 30, now: float | None = None) -> dict:
    """Verify and return the claims. keys: kid → a 32-byte Ed25519 public key, or (n, e) of an RSA key (RS256)."""
    try:
        head_b, body_b, sig_b = token.split(".")
        head = json.loads(unb64u(head_b))
        claims = json.loads(unb64u(body_b))
        sig = unb64u(sig_b)
    except (ValueError, json.JSONDecodeError):
        raise JWTError("Malformed token") from None
    alg = head.get("alg")
    if alg not in ("EdDSA", "RS256"):
        raise JWTError("Unsupported algorithm")
    key = keys.get(head.get("kid"))
    if key is None:
        raise JWTError("Unknown key")
    signed = f"{head_b}.{body_b}".encode()
    # the key's type decides the algorithm (a token cannot pick another one for a key)
    if isinstance(key, bytes):
        ok = alg == "EdDSA" and verify(key, signed, sig)
    else:
        ok = alg == "RS256" and verify_rs256(key[0], key[1], signed, sig)
    if not ok:
        raise JWTError("Bad signature")
    now = time.time() if now is None else now
    if not isinstance(claims, dict) or not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < now - leeway:
        raise JWTError("Token expired")
    if claims.get("nbf") and claims["nbf"] > now + leeway:
        raise JWTError("Token not valid yet")
    if audience is not None:
        aud = claims.get("aud")
        if audience != aud and not (isinstance(aud, list) and audience in aud):
            raise JWTError("Wrong audience")
    if issuer is not None and claims.get("iss") != issuer:
        raise JWTError("Wrong issuer")
    return claims


def jwk(public: bytes) -> dict:
    return {"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "use": "sig", "kid": kid_of(public), "x": b64u(public)}


def keys_from_jwks(doc: dict) -> dict:
    out = {}
    for k in (doc or {}).get("keys") or []:
        if k.get("use") not in (None, "sig"):
            continue
        if k.get("kty") == "OKP" and k.get("crv") == "Ed25519" and k.get("x"):
            pub = unb64u(k["x"])
            out[k.get("kid") or kid_of(pub)] = pub
        elif k.get("kty") == "RSA" and k.get("n") and k.get("e") and k.get("kid") and k.get("alg") in (None, "RS256"):
            out[k["kid"]] = (int.from_bytes(unb64u(k["n"]), "big"), int.from_bytes(unb64u(k["e"]), "big"))
    return out


def derive_secret(master: str, purpose: str) -> bytes:
    """A 32-byte signing seed derived from SECRET_KEY (no second secret to keep)."""
    return hmac.new(master.encode(), f"charting/{purpose}".encode(), hashlib.sha256).digest()


def random_secret() -> bytes:
    return os.urandom(32)
