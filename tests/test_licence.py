"""The engine's licence check (engine/licence.py) with tokens signed by a test key. python3 -m unittest discover tests"""
import tempfile
import time
import unittest
from pathlib import Path

from engine import cloudrpc, config, jwt, licence, localstore

KEY = "ue_unit_test_key"
SECRET = b"k" * 32
OTHER = b"o" * 32


def token(secret=SECRET, **over):
    now = int(time.time())
    claims = {"iss": config.JWT_ISSUER, "aud": config.LICENCE_AUDIENCE, "sub": "eng1", "kh": cloudrpc.hash_key(KEY)[:16],
              "product": "charts", "account_id": "u1", "plan": "premium", "st": "x", "iat": now, "exp": now + 3600, **over}
    return jwt.encode(claims, secret)


def keys(*secrets):
    return jwt.keys_from_jwks({"keys": [jwt.jwk(jwt.public_key(s)) for s in (secrets or (SECRET,))]})


class LicenceTokens(unittest.TestCase):
    def test_valid(self):
        c = licence.check_token(token(), keys(), KEY)
        self.assertEqual((c["sub"], c["plan"]), ("eng1", "premium"))

    def test_expired(self):
        t = token(exp=int(time.time()) + 600)
        licence.check_token(t, keys(), KEY)
        with self.assertRaisesRegex(licence.LicenceError, "expired"):
            licence.check_token(t, keys(), KEY, now=time.time() + 3600)

    def test_bound_to_the_engine_key(self):
        with self.assertRaisesRegex(licence.LicenceError, "another engine"):
            licence.check_token(token(), keys(), "ue_other_key")

    def test_wrong_audience_product_signer_and_tampering(self):
        with self.assertRaisesRegex(licence.LicenceError, "not valid"):
            licence.check_token(token(aud="charting-engine"), keys(), KEY)
        with self.assertRaisesRegex(licence.LicenceError, "another product"):
            licence.check_token(token(product="other"), keys(), KEY)
        with self.assertRaisesRegex(licence.LicenceError, "not valid"):
            licence.check_token(token(secret=OTHER), keys(), KEY)        # signed by a key the cloud does not publish
        h, b, s = token().split(".")
        forged = jwt.b64u(jwt.unb64u(b).replace(b'"premium"', b'"unlimit"'))
        with self.assertRaisesRegex(licence.LicenceError, "not valid"):
            licence.check_token(f"{h}.{forged}.{s}", keys(), KEY)

    def test_rotation(self):
        licence.check_token(token(secret=OTHER), keys(SECRET, OTHER), KEY)   # every published key verifies

    def test_state_change_renews(self):
        calls = []
        orig = licence.renew_now
        licence.renew_now = lambda reason="": calls.append(reason)
        try:
            licence._tok.update(claims={"st": "a"}, want=False)
            licence.note_state("a")
            time.sleep(0.05)
            self.assertEqual(calls, [])
            licence.note_state("b")
            time.sleep(0.05)
            self.assertEqual(calls, ["the plan changed"])
        finally:
            licence.renew_now = orig
            licence._tok.update(claims=None, want=False)

    def test_not_paired_serves_nothing(self):
        old = (config.ENGINE_DATA_DIR, config.ENGINE_KEY)
        with tempfile.TemporaryDirectory() as d:
            config.ENGINE_DATA_DIR, config.ENGINE_KEY = Path(d), ""
            try:
                self.assertFalse(licence.ok())
                self.assertFalse(cloudrpc.ready())
            finally:
                config.ENGINE_DATA_DIR, config.ENGINE_KEY = old


class EngineKeyStore(unittest.TestCase):
    """The engine's store holds the licence token next to the key: the key is read by its row id."""

    def test_key_after_licence_row(self):
        old = (config.ENGINE_DATA_DIR, config.ENGINE_KEY)
        with tempfile.TemporaryDirectory() as d:
            config.ENGINE_DATA_DIR, config.ENGINE_KEY = Path(d), ""
            try:
                localstore.upsert("engine", [{"id": "licence", "token": ""}])
                self.assertEqual(cloudrpc.engine_key(), "")
                localstore.upsert("engine", [{"id": "key", "key": KEY}])
                self.assertEqual(cloudrpc.engine_key(), KEY)
            finally:
                config.ENGINE_DATA_DIR, config.ENGINE_KEY = old


if __name__ == "__main__":
    unittest.main()
