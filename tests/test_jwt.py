"""Ed25519 signatures (engine/jwt.py): the fast verifier (cryptography) and the pure-Python one agree on good, tampered
and malformed signatures. Run from charts-engine/: python3 -m unittest tests/test_jwt.py"""
import unittest

from engine import jwt


class Ed25519(unittest.TestCase):
    def test_verifiers_agree(self):
        sk = bytes(range(32))
        pk = jwt.public_key(sk)
        msg = b"header.payload"
        sig = jwt.sign(sk, msg)
        bad = bytes([sig[0] ^ 1]) + sig[1:]
        for public, m, s, want in ((pk, msg, sig, True), (pk, msg + b"x", sig, False), (pk, msg, bad, False),
                                   (pk, msg, sig[:63], False), (b"\x00" * 32, msg, sig, False)):
            self.assertEqual(jwt.verify(public, m, s), want)
            if len(public) == 32 and len(s) == 64:
                self.assertEqual(jwt._verify_py(public, m, s), want)

    def test_token_round_trip(self):
        sk = jwt.random_secret()
        tok = jwt.encode({"sub": "u", "exp": 4_000_000_000}, sk)
        self.assertEqual(jwt.decode(tok, {jwt.kid_of(jwt.public_key(sk)): jwt.public_key(sk)})["sub"], "u")


if __name__ == "__main__":
    unittest.main()
