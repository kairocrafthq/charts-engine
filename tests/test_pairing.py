"""Who a User Engine belongs to (engine/cloudrpc.py) and its setup token (engine/config.py): only the cloud's signed
refusal leaves an engine without owners; an outage keeps them (also across a restart); pairing a paired engine during
an outage fails closed; the setup token is made once and kept. Run from charts-engine/:
python3 -m unittest tests/test_pairing.py"""
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "unit-test-secret")

from engine import cloudrpc, config, licence, localstore  # noqa: E402


def _err(refused: bool):
    e = cloudrpc.RPCError("cloud cloudrpc.whoami: 503 down" if not refused else "cloud cloudrpc.whoami: 403 revoked")
    e.refused = refused
    return e


class Owners(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.saved = (config.ENGINE_DATA_DIR, config.ENGINE_KEY, config.SETUP_TOKEN, cloudrpc._call_cloud, licence.renew_now)
        config.ENGINE_DATA_DIR = Path(self.dir.name)
        config.ENGINE_KEY = ""
        config.SETUP_TOKEN = ""
        licence.renew_now = lambda *a, **k: None
        cloudrpc._status.update(at=0.0, key="", value=None)
        self.answer = ["u1"]

        def call(name, args, kwargs, key):
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        cloudrpc._call_cloud = call
        cloudrpc._keep("k1", ["u1"])

    def tearDown(self):
        (config.ENGINE_DATA_DIR, config.ENGINE_KEY, config.SETUP_TOKEN, cloudrpc._call_cloud, licence.renew_now) = self.saved
        cloudrpc._status.update(at=0.0, key="", value=None)
        self.dir.cleanup()

    def test_outage_keeps_owners(self):
        self.assertEqual(cloudrpc.owners(), ["u1"])
        self.answer = _err(refused=False)
        self.assertEqual(cloudrpc.status(fresh=True)["users"], ["u1"])
        self.assertEqual(cloudrpc.owners(), ["u1"])

    def test_outage_after_restart_keeps_owners(self):
        cloudrpc._status.update(at=0.0, key="", value=None)   # a restart: nothing in memory
        self.answer = _err(refused=False)
        self.assertEqual(cloudrpc.owners(), ["u1"])           # from the data volume

    def test_unknown_owners_refuse_everyone(self):
        localstore.upsert("engine", [{"id": "owners", "key_hash": "other", "users": ["x"]}])
        cloudrpc._status.update(at=0.0, key="", value=None)
        self.answer = _err(refused=False)
        own = cloudrpc.owners()
        self.assertTrue(own)                                   # not None: not "unpaired"
        self.assertNotIn("u2", own)

    def test_refusal_frees_the_engine(self):
        self.answer = _err(refused=True)
        cloudrpc.status(fresh=True)   # the next check (cached for a minute)
        self.assertIsNone(cloudrpc.owners())

    def test_pair_during_outage_fails_closed(self):
        self.answer = _err(refused=False)
        with self.assertRaises(cloudrpc.RPCError):
            cloudrpc.pair("u2", "k2")
        self.assertEqual(cloudrpc.engine_key(), "k1")

    def test_pair_by_another_account_refused(self):
        with self.assertRaises(PermissionError):
            cloudrpc.pair("u2", "k2")

    def test_key_encrypted_on_disk(self):
        raw = (config.ENGINE_DATA_DIR / "engine.json").read_text()
        self.assertNotIn("k1", raw.replace('"k1"', ""))   # only as a value it could appear: it does not
        self.assertNotIn('"key": "k1"', raw)
        self.assertEqual(cloudrpc.engine_key(), "k1")
        # an older engine's plain key is sealed at the start
        localstore.upsert("engine", [{"id": "key", "key": "old", "updated_at": time.time()}])
        self.assertEqual(cloudrpc.engine_key(), "old")
        cloudrpc.seal_key()
        self.assertNotIn('"old"', (config.ENGINE_DATA_DIR / "engine.json").read_text())

    def test_setup_token_made_once(self):
        t = config.ensure_setup_token()
        self.assertGreaterEqual(len(t), 24)
        p = config.ENGINE_DATA_DIR / "setup-token"
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        config.SETUP_TOKEN = ""
        self.assertEqual(config.ensure_setup_token(), t)


if __name__ == "__main__":
    unittest.main()
