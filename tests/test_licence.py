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



def refusal(secret=SECRET, key=KEY, age=0, **over):
    now = int(time.time()) - age
    return jwt.encode({"iss": config.JWT_ISSUER, "aud": config.REFUSAL_AUDIENCE, "kh": cloudrpc.hash_key(key)[:16],
                       "product": "charts", "reason": "revoked", "iat": now, "exp": now + 900, **over}, secret)


class Offline(unittest.TestCase):
    """Collecting while the cloud is unreachable (decided 2026-12-09): only after a valid licence, at most
    COLLECT_OFFLINE_DAYS after it expired, never after the cloud's signed refusal; unsigned errors are outages."""

    def setUp(self):
        self.old = (config.ENGINE_DATA_DIR, config.ENGINE_KEY, licence._cloud_keys)
        self.dir = tempfile.TemporaryDirectory()
        config.ENGINE_DATA_DIR, config.ENGINE_KEY = Path(self.dir.name), KEY
        licence._cloud_keys = lambda refresh=False: keys()
        licence._tok.update(token="", claims=None, error="", at=0.0, want=False)

    def tearDown(self):
        config.ENGINE_DATA_DIR, config.ENGINE_KEY, licence._cloud_keys = self.old
        licence._tok.update(token="", claims=None, error="", at=0.0, want=False)
        self.dir.cleanup()

    def licensed(self, exp):
        c = licence.check_token(token(exp=exp), keys(), KEY, now=exp - 60)
        licence._tok.update(token="t", claims=c, error="")
        licence._note_collect(c)

    def test_signed_refusal_only(self):
        self.assertEqual(licence.verify_refusal(refusal(), KEY), "revoked")
        self.assertIsNone(licence.verify_refusal(refusal(secret=OTHER), KEY))            # not the cloud's key
        self.assertIsNone(licence.verify_refusal(refusal(key="ue_other"), KEY))          # another engine's
        self.assertIsNone(licence.verify_refusal(refusal(age=3600), KEY))                # old: replayed
        # the engine checks the age itself (iat), not only the exp the token carries
        old = int(time.time()) - 1800
        self.assertIsNone(licence.verify_refusal(refusal(iat=old, exp=old + 86400), KEY))
        self.assertIsNone(licence.verify_refusal(refusal(iat=int(time.time()) + 3600), KEY))   # from the future
        self.assertIsNone(licence.verify_refusal(refusal(iat=None), KEY))
        self.assertIsNone(licence.verify_refusal(token(), KEY))                          # a licence is not a refusal
        self.assertIsNone(licence.verify_refusal("", KEY))
        self.assertIsNone(licence.verify_refusal("not.a.jwt", KEY))
        # and a refusal is never a licence
        with self.assertRaises(licence.LicenceError):
            licence.check_token(refusal(), keys(), KEY)

    def test_never_licensed_does_not_collect(self):
        st = licence.collect_status()
        self.assertFalse(st["ok"])
        self.assertIn("no valid licence", st["error"])

    def test_expired_licence_collects_for_seven_days(self):
        exp = int(time.time()) - 3600     # expired an hour ago: the cloud could not be reached
        self.licensed(exp)
        self.assertFalse(licence.ok())   # the API serves nothing
        st = licence.collect_status()
        self.assertTrue(st["ok"])
        self.assertEqual(st["offline_until"], int(exp + config.COLLECT_OFFLINE_DAYS * 86400))
        # a restart while offline: the store keeps it
        licence._tok.update(token="", claims=None)
        self.assertTrue(licence.collect_ok())
        # past the days: stops
        self.licensed(int(time.time() - config.COLLECT_OFFLINE_DAYS * 86400 - 60))
        licence._tok.update(token="", claims=None)
        st = licence.collect_status()
        self.assertFalse(st["ok"])
        self.assertIn("not been reachable", st["error"])

    def test_signed_refusal_stops_it(self):
        self.licensed(int(time.time()) - 3600)
        licence._tok.update(token="", claims=None)
        licence.note_refused("revoked")
        st = licence.collect_status()
        self.assertFalse(st["ok"])
        self.assertIn("refused", st["error"])
        # a valid licence again (re-licensed): collecting is allowed again
        self.licensed(int(time.time()) - 60)
        self.assertTrue(licence.collect_ok())

    def test_another_key_does_not_inherit_it(self):
        self.licensed(int(time.time()) - 3600)
        licence._tok.update(token="", claims=None)
        config.ENGINE_KEY = "ue_new_pairing"
        self.assertFalse(licence.collect_ok())

    def test_renewal_outage_and_refusal(self):
        exp = int(time.time()) + 3600
        self.licensed(exp)
        orig = cloudrpc._call_cloud
        try:
            # an outage (a proxy's 403 without the cloud's signature, a 5xx): the licence holds
            def outage(*a, **k):
                raise cloudrpc.RPCError("cloud licence.renew: 403 Forbidden")
            cloudrpc._call_cloud = outage
            self.assertFalse(licence.renew_now())
            self.assertTrue(licence.ok())
            # an unsigned LicenceError: an outage too
            def unsigned(*a, **k):
                raise licence.LicenceError("This engine's key was revoked")
            cloudrpc._call_cloud = unsigned
            self.assertFalse(licence.renew_now())
            self.assertTrue(licence.ok())
            # the cloud's signed refusal: ends the licence and the collector
            def signed(*a, **k):
                e = licence.LicenceError("The Pro plan includes no User Engine")
                e.refusal = refusal()
                raise e
            cloudrpc._call_cloud = signed
            self.assertFalse(licence.renew_now())
            self.assertFalse(licence.ok())
            self.assertFalse(licence.collect_ok())
        finally:
            cloudrpc._call_cloud = orig

    def test_renewal_names_a_newer_release(self):
        """The cloud's renewal answer names a newer release (the setup page's update notice); up to date: none."""
        orig = cloudrpc._call_cloud
        rel = {"latest": "9.9.9", "current": "0.9.0", "note": "n", "notes_url": "u", "installer": "i",
               "steps": [{"text": "t", "cmd": "c"}], "warning": "w", "available": True, "extra": "dropped"}
        try:
            cloudrpc._call_cloud = lambda *a, **k: {"token": token(), "exp": 0, "update": rel}
            self.assertTrue(licence.renew_now())
            u = licence.update()
            self.assertEqual((u["latest"], u["steps"][0]["cmd"]), ("9.9.9", "c"))
            self.assertNotIn("extra", u)
            cloudrpc._call_cloud = lambda *a, **k: {"token": token(), "exp": 0, "update": None}
            self.assertTrue(licence.renew_now())
            self.assertIsNone(licence.update())
            cloudrpc._call_cloud = lambda *a, **k: {"token": token(), "exp": 0}   # an older cloud: no field
            self.assertTrue(licence.renew_now())
            self.assertIsNone(licence.update())
        finally:
            cloudrpc._call_cloud = orig


if __name__ == "__main__":
    unittest.main()
