"""The collector's line on the engine's health page (engine/health.py data()): the licence's offline grace and the
exchange's back-off each say what they are. python3 -m unittest discover tests"""
import time
import unittest
from unittest import mock

from engine import health, licence, live
from engine.collector import core
from engine.collector.plugins import runner


class CollectorHealthLabels(unittest.TestCase):
    def line(self, offline_until=0, backoff=0):
        st = {**core._st, "state": "running", "offline_until": offline_until, "error": "",
              "live": {"connections": 1, "last_message": time.time(), "reconnects": 0, "streams": 900}}
        with mock.patch.dict(core._st, st, clear=True), \
             mock.patch.object(core, "settings", return_value={"enabled": True, "live": True}), \
             mock.patch.object(runner, "status", return_value={}), \
             mock.patch.object(live, "usage", return_value={core.PROVIDER: {"until": backoff}}), \
             mock.patch.object(licence, "ok", return_value=not offline_until):
            return next(x for x in health.data() if x["id"] == "binance")

    def test_running(self):
        it = self.line()
        self.assertEqual(it["state"], "ok")
        self.assertNotIn("rate limit", it["text"])

    def test_offline_grace_is_not_called_a_rate_limit(self):
        until = time.time() + 6 * 86400
        it = self.line(offline_until=until)
        self.assertEqual(it["state"], "warn")
        self.assertNotIn("rate limit", it["text"])
        self.assertIn("the cloud is not reachable", it["text"])
        self.assertIn(time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(until)), it["text"])   # with its date and zone
        self.assertIn("Websocket open", it["text"])   # the live collecting still shown

    def test_exchange_backoff(self):
        until = time.time() + 300
        it = self.line(backoff=until)
        self.assertEqual(it["state"], "warn")
        self.assertIn(f"rate limit until {time.strftime('%H:%M UTC', time.gmtime(until))}", it["text"])

    def test_offline_note_ends_with_the_licence(self):
        # the collector's state still carries the grace (its loop looks every few minutes), the licence is back
        st = {**core._st, "state": "running", "offline_until": time.time() + 86400, "error": "",
              "live": {"connections": 1, "last_message": time.time(), "reconnects": 0, "streams": 9}}
        with mock.patch.dict(core._st, st, clear=True), \
             mock.patch.object(core, "settings", return_value={"enabled": True, "live": True}), \
             mock.patch.object(runner, "status", return_value={}), \
             mock.patch.object(live, "usage", return_value={}), \
             mock.patch.object(licence, "ok", return_value=True):
            it = next(x for x in health.data() if x["id"] == "binance")
        self.assertEqual(it["state"], "ok")
        self.assertNotIn("not reachable", it["text"])


class RenewWhenTheAppSignsIn(unittest.TestCase):
    """Signing in on the engine's page (the cloud's sign-in, then back with a token): an expired licence renews then."""
    def setUp(self):
        licence._app_try.update(at=0.0, busy=False)
        self.saved = dict(licence._tok)

    def tearDown(self):
        licence._tok.clear(); licence._tok.update(self.saved)

    def run_hook(self):
        calls = []
        def fake(reason=""):
            calls.append(reason)
            return True
        with mock.patch.object(licence, "renew_now", side_effect=fake):
            licence.on_app_request()
            for t in list(__import__("threading").enumerate()):
                if t.name == "licence-app":
                    t.join(2)
        return calls

    def test_expired_licence_renews_at_once(self):
        licence._tok.update(claims={"exp": time.time() - 60}, error="renewal failed: no connection")
        self.assertEqual(self.run_hook(), ["the app was opened"])
        self.assertEqual(self.run_hook(), [])   # not again within APP_RETRY_SEC

    def test_valid_licence_is_left_alone(self):
        licence._tok.update(claims={"exp": time.time() + 3600}, error="")
        self.assertEqual(self.run_hook(), [])

    def test_revoked_engine_not_asked(self):
        licence._tok.update(claims=None, error="the engine key was refused (revoked)")
        self.assertEqual(self.run_hook(), [])


if __name__ == "__main__":
    unittest.main()
