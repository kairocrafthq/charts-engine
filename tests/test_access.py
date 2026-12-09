"""Access from other devices (engine/access.py, roadmap 25.13): the settings' checks, the keys kept encrypted and
masked, the reported address per mode. Run from charts-engine/: python3 -m unittest tests/test_access.py"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "unit-test-secret")

from engine import access, config  # noqa: E402


class Access(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.old = config.ENGINE_DATA_DIR
        config.ENGINE_DATA_DIR = Path(self.dir.name)
        access.start = lambda: None          # no supervisor thread in unit tests

    def tearDown(self):
        config.ENGINE_DATA_DIR = self.old
        self.dir.cleanup()

    def test_modes_and_checks(self):
        self.assertEqual(access.settings()["mode"], "local")
        self.assertEqual(access.public_url(), "")
        with self.assertRaises(ValueError):
            access.save({"mode": "ftp"})
        with self.assertRaises(ValueError):
            access.save({"mode": "url", "url": ""})
        with self.assertRaises(ValueError):
            access.save({"mode": "url", "url": "https://user:pw@engine.example.com"})
        with self.assertRaises(ValueError):
            access.save({"mode": "cloudflare", "cf_token": "x"})          # the hostname too
        with self.assertRaises(ValueError):
            access.save({"mode": "tailscale"})                            # an auth key the first time
        access.save({"mode": "url", "url": "engine.example.com/"})
        self.assertEqual(access.public_url(), "https://engine.example.com")
        self.assertEqual(access.status()["state"], "on")

    def test_keys_encrypted_masked(self):
        s = access.save({"mode": "cloudflare", "cf_token": "secret-token", "cf_hostname": "https://engine.example.com/"})
        self.assertNotEqual(s["cf_token"], "secret-token")
        self.assertEqual(s["cf_hostname"], "engine.example.com")
        self.assertEqual(access.masked()["cf_token"], access.MASK)
        self.assertEqual(access._secret(access.settings(), "cf_token"), "secret-token")
        access.save({"cf_token": access.MASK})                            # the mask keeps the stored token
        self.assertEqual(access._secret(access.settings(), "cf_token"), "secret-token")
        self.assertEqual(access.public_url(), "")                         # not reported before the tunnel is up
        with access._lock:
            access._st.update(state="on")
        self.assertEqual(access.public_url(), "https://engine.example.com")


class SecretKey(unittest.TestCase):
    """The engine's own key (datasources._secret_key): made once in its data volume, kept across restarts."""

    def test_kept_in_the_data_volume(self):
        from engine import datasources
        with tempfile.TemporaryDirectory() as d:
            old_dir, old_env = config.ENGINE_DATA_DIR, os.environ.pop("SECRET_KEY", None)
            config.ENGINE_DATA_DIR = Path(d)
            try:
                k1 = datasources._secret_key()
                f = Path(d) / "secret.key"
                self.assertTrue(f.exists())
                self.assertEqual(f.stat().st_mode & 0o777, 0o600)
                os.environ.pop("SECRET_KEY")              # a new process: read back, not made again
                self.assertEqual(datasources._secret_key(), k1)
            finally:
                config.ENGINE_DATA_DIR = old_dir
                if old_env is not None:
                    os.environ["SECRET_KEY"] = old_env
