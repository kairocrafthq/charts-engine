"""Bearer tokens (engine/tokens.py, server.py): the cloud's keys fetched once while requests wait for them, a key
outage told apart from a refused token, refused tokens per address limited. Run from charts-engine/:
python3 -m unittest tests/test_tokens.py"""
import io
import json
import threading
import time
import unittest
from unittest import mock

import server
from engine import config, jwt, tokens


class Keys(unittest.TestCase):
    def setUp(self):
        tokens._jwks.update(keys={}, at=0.0, tried=0.0)
        tokens._verified.clear()
        self.sk = jwt.random_secret()
        self.doc = json.dumps({"keys": [jwt.jwk(jwt.public_key(self.sk))]}).encode()

    def test_one_fetch_while_others_wait(self):
        calls = []

        def slow(url, timeout):
            calls.append(url)
            time.sleep(0.3)
            return io.BytesIO(self.doc)

        got = []
        with mock.patch.object(config, "CLOUD_URL", "http://cloud"), mock.patch("urllib.request.urlopen", slow):
            ts = [threading.Thread(target=lambda: got.append(tokens._keys())) for _ in range(4)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(got), 4)
        self.assertTrue(all(g for g in got))

    def test_outage_is_not_a_refused_token(self):
        def down(url, timeout):
            raise OSError("down")
        tok = jwt.encode({"sub": "u", "exp": 4_000_000_000}, self.sk)
        with mock.patch.object(config, "CLOUD_URL", "http://cloud"), mock.patch("urllib.request.urlopen", down):
            with self.assertRaises(tokens.KeysUnavailable):
                tokens.user_from_bearer({"Authorization": "Bearer " + tok})


class BadTokens(unittest.TestCase):
    def test_limit_per_address(self):
        server._BAD_TOKENS.clear()
        for _ in range(server.BAD_TOKEN_LIMIT):
            server._bad_token("1.2.3.4", True)
        with self.assertRaises(server.HttpError) as e:
            server._bad_token("1.2.3.4", False)
        self.assertEqual(e.exception.status, 429)
        server._bad_token("5.6.7.8", False)   # another address is not affected
        server._BAD_TOKENS.clear()


if __name__ == "__main__":
    unittest.main()


class Refusal(unittest.TestCase):
    """Why a token was refused (the 401's message) and whether it counts towards the lock-out: an expired sign-in (an
    engine page left open) never does, a forged or malformed token does."""

    def setUp(self):
        tokens._verified.clear()
        self.sk = jwt.random_secret()
        tokens._jwks.update(keys={jwt.kid_of(jwt.public_key(self.sk)): jwt.public_key(self.sk)}, at=time.time(), tried=time.time())

    def tearDown(self):
        tokens._jwks.update(keys={}, at=0.0, tried=0.0)

    def claims(self, **kw):
        return {"iss": config.JWT_ISSUER, "aud": config.ENGINE_AUDIENCE, "sub": "u", "exp": int(time.time()) + 600, **kw}

    def check(self, token):
        self.assertIsNone(tokens.user_from_bearer({"Authorization": "Bearer " + token}))
        return tokens.refusal()

    def test_expired_is_not_a_guess(self):
        self.assertEqual(self.check(jwt.encode(self.claims(exp=int(time.time()) - 120), self.sk)), ("Token expired", False))

    def test_forged_and_malformed_are(self):
        self.assertEqual(self.check(jwt.encode(self.claims(), jwt.random_secret())), ("Unknown key", True))
        self.assertEqual(self.check("null"), ("Malformed token", True))

    def test_valid_clears_it(self):
        self.check("null")
        self.assertIsNotNone(tokens.user_from_bearer({"Authorization": "Bearer " + jwt.encode(self.claims(), self.sk)}))
