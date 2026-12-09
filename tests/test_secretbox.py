"""Stored secrets (engine/secretbox.py): Fernet with SECRET_KEY outside the data volume; an older engine's values and
key in the volume are migrated. Run: python3 -m unittest tests/test_secretbox.py (needs `cryptography`)."""
import base64
import hashlib
import hmac
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "unit-test-secret")

from engine import config, localstore, secretbox  # noqa: E402


def old_encrypt(plain: str, material: str) -> str:
    """How engines before Fernet stored a value (the old datasources.encrypt)."""
    key, nonce = hashlib.sha256(material.encode()).digest(), os.urandom(16)
    data = plain.encode()
    stream, ctr = b"", 0
    while len(stream) < len(data):
        stream += hashlib.sha256(key + nonce + ctr.to_bytes(8, "big")).digest()
        ctr += 1
    ct = bytes(a ^ b for a, b in zip(data, stream))
    return base64.b64encode(nonce + hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16] + ct).decode()


class SecretBox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (config.ENGINE_DATA_DIR, os.environ.get("SECRET_KEY"), os.environ.get("SECRET_KEY_FILE"))
        config.ENGINE_DATA_DIR = Path(self.tmp.name)
        os.environ["SECRET_KEY"] = "k" * 64
        os.environ.pop("SECRET_KEY_FILE", None)

    def tearDown(self):
        config.ENGINE_DATA_DIR = self.old[0]
        for k, v in (("SECRET_KEY", self.old[1]), ("SECRET_KEY_FILE", self.old[2])):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_fernet_round_trip(self):
        t = secretbox.encrypt("pass word")
        self.assertTrue(t.startswith("f1:"))
        self.assertNotEqual(t, secretbox.encrypt("pass word"))          # a random IV per value
        self.assertEqual(secretbox.decrypt(t), "pass word")
        self.assertEqual(secretbox.encrypt(""), "")
        os.environ["SECRET_KEY"] = "another"
        with self.assertRaises(secretbox.SecretError):                  # another key cannot read it
            secretbox.decrypt(t)
        t2 = t[:-4] + ("AAAA" if not t.endswith("AAAA") else "BBBB")
        os.environ["SECRET_KEY"] = "k" * 64
        with self.assertRaises(secretbox.SecretError):                  # tampered: refused
            secretbox.decrypt(t2)

    def test_key_file(self):
        os.environ.pop("SECRET_KEY")
        f = Path(self.tmp.name) / "docker-secret"
        f.write_text("from-a-file\n")
        os.environ["SECRET_KEY_FILE"] = str(f)
        self.assertEqual(secretbox.status()["key"], "file")
        self.assertEqual(secretbox.decrypt(secretbox.encrypt("x")), "x")

    def test_no_key(self):
        os.environ.pop("SECRET_KEY")
        self.assertEqual(secretbox.status()["key"], "missing")
        with self.assertRaises(secretbox.SecretError):
            secretbox.encrypt("x")

    def test_older_engine_is_migrated(self):
        """Values in the old format with the volume's key: re-encrypted with Fernet and SECRET_KEY, the volume's key
        deleted; the values read the same."""
        vol = Path(self.tmp.name) / "secret.key"
        vol.write_text("old-volume-key\n")
        localstore.upsert("datasources", [{"id": "d1", "password_enc": old_encrypt("ch-pass", "old-volume-key")}])
        localstore.upsert("access", [{"id": "settings", "ts_authkey": old_encrypt("tskey-1", "old-volume-key"), "cf_token": ""}])
        localstore.upsert("collector", [{"id": "settings", "plugins": {"polygon": {"key": old_encrypt("pk", "old-volume-key"), "enabled": True}}}])
        self.assertEqual(secretbox.decrypt(localstore.rows("datasources")[0]["password_enc"]), "ch-pass")   # read before
        r = secretbox.migrate()
        self.assertEqual(r, {"migrated": 3, "failed": 0})
        self.assertFalse(vol.exists())
        ds = localstore.rows("datasources")[0]["password_enc"]
        acc = next(x for x in localstore.rows("access") if x["id"] == "settings")
        col = next(x for x in localstore.rows("collector") if x["id"] == "settings")
        for v, want in ((ds, "ch-pass"), (acc["ts_authkey"], "tskey-1"), (col["plugins"]["polygon"]["key"], "pk")):
            self.assertTrue(v.startswith("f1:"))
            self.assertEqual(secretbox.decrypt(v), want)
        self.assertTrue(col["plugins"]["polygon"]["enabled"])
        self.assertEqual(secretbox.migrate(), {"migrated": 0, "failed": 0})   # again: nothing to do

    def test_without_secret_key_the_volume_key_is_kept(self):
        """An older installation updated without the installer: it goes on with the volume's key (and says so)."""
        os.environ.pop("SECRET_KEY")
        vol = Path(self.tmp.name) / "secret.key"
        vol.write_text("old-volume-key")
        localstore.upsert("datasources", [{"id": "d1", "password_enc": old_encrypt("p", "old-volume-key")}])
        secretbox.migrate()
        self.assertTrue(vol.exists())
        self.assertEqual(secretbox.status()["key"], "volume")
        v = localstore.rows("datasources")[0]["password_enc"]
        self.assertTrue(v.startswith("f1:"))
        self.assertEqual(secretbox.decrypt(v), "p")

    def test_unreadable_value_keeps_the_volume_key(self):
        """A value no known key reads is left as it is, and the volume's key is not deleted."""
        vol = Path(self.tmp.name) / "secret.key"
        vol.write_text("old-volume-key")
        localstore.upsert("datasources", [{"id": "d1", "password_enc": old_encrypt("p", "a-lost-key")}])
        r = secretbox.migrate()
        self.assertEqual(r["failed"], 1)
        self.assertTrue(vol.exists())


if __name__ == "__main__":
    unittest.main()
