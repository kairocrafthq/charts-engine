"""Machine learning on the engine (roadmap 43): requests whose strategy / screen names a trained model go to the ML
service with the signed-in user; the plan gates training. Run: python3 -m unittest tests/test_ml_routing.py"""
import io
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from engine import ml, plans, screener


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _capture():
    seen = []

    def urlopen(req, timeout=None):
        seen.append((req.full_url, json.loads(req.data) if req.data else None))
        return _Resp(b'{"ok": true, "models": [], "symbols": []}')
    return seen, urlopen


STRAT = {"tf": "1h", "long": {"entry": [{"a": {"model": "m1"}, "op": ">", "b": {"const": 0.6}}], "stop": {"k": "pct", "v": 0.02}}}


class TestRouting(unittest.TestCase):
    def test_uses_model(self):
        self.assertTrue(screener.uses_model({"strategy": STRAT}))
        self.assertTrue(screener.uses_model({"conds": [{"group": [{"a": {"ind": "rsi"}, "b": {"model": "x", "sh": 1}}]}]}))
        self.assertFalse(screener.uses_model({"strategy": {"tf": "1h", "long": {"entry": [{"a": {"ind": "rsi", "p": [14]}}]}}}))
        self.assertFalse(screener.uses_model({"model": {"type": "gbm"}}))   # a definition's "model" is not an operand

    def test_model_requests_go_to_the_ml_service_with_the_user(self):
        seen, urlopen = _capture()
        with mock.patch("urllib.request.urlopen", urlopen):
            screener.bt("/backtest", {"strategy": STRAT}, uid="u7")
            screener.bt("/backtest", {"strategy": {"tf": "1h"}}, uid="u7")
            screener.bt("/validate", {"conds": STRAT["long"]["entry"]})     # validation needs no model
        self.assertEqual(seen[0][0], screener.ML_URL + "/backtest")
        self.assertEqual(seen[0][1]["uid"], "u7")
        self.assertEqual(seen[1][0], screener.BT_URL + "/backtest")
        self.assertNotIn("uid", seen[1][1])
        self.assertEqual(seen[2][0], screener.BT_URL + "/validate")
        with self.assertRaises(screener.BTError):
            screener.bt("/paper", {"strategy": STRAT})                       # no user: refused

    def test_ml_service_down_says_so(self):
        def down(req, timeout=None):
            raise OSError("refused")
        with mock.patch("urllib.request.urlopen", down), self.assertRaises(screener.BTError) as e:
            screener.bt("/backtest", {"strategy": STRAT}, uid="u7")
        self.assertIn("ML service", str(e.exception))


class TestPlan(unittest.TestCase):
    def user(self, lim):
        return SimpleNamespace(id="u1", limits={"ml_models": lim}, plan="p", plan_name="P")

    def test_gate(self):
        seen, urlopen = _capture()
        with mock.patch("urllib.request.urlopen", urlopen):
            with self.assertRaises(plans.PlanLimit):
                ml._allowed(self.user(0), "m1")
            ml._allowed(self.user(None), "m1")
            ml._allowed(self.user(2), "m1")
        with mock.patch.object(ml, "models", lambda u: {"models": [{"id": "a"}, {"id": "b"}]}):
            with self.assertRaises(plans.PlanLimit):
                ml._allowed(self.user(2), "m1")
            ml._allowed(self.user(2), "a")                                  # retraining one it has


if __name__ == "__main__":
    unittest.main()
