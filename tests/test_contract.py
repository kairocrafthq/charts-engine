"""The cloud functions the engine calls (rpc_contract.json): the engine's side. The cloud's tests check the other."""
import ast
import json
import pathlib
import unittest

import server  # imports every module that registers a cloud function
from engine import cloudrpc

assert server   # imported for its side effect

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONTRACT = json.loads((ROOT / "rpc_contract.json").read_text())


class Contract(unittest.TestCase):
    def test_registered_functions(self):
        self.assertEqual(dict(cloudrpc.REGISTRY), CONTRACT["functions"])

    def test_direct_calls(self):
        """Names passed to _call_cloud() directly (not through a decorator)."""
        names = set()
        for f in (ROOT / "engine").rglob("*.py"):
            for n in ast.walk(ast.parse(f.read_text())):
                if (isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "_call_cloud"
                        and n.args and isinstance(n.args[0], ast.Constant)):
                    names.add(n.args[0].value)
        self.assertEqual(names - set(CONTRACT["functions"]), set(CONTRACT["direct"]))

    def test_stubs_have_no_body(self):
        """A cloud function is only its signature here: the decorator calls the cloud."""
        for f in (ROOT / "engine").rglob("*.py"):
            for n in ast.walk(ast.parse(f.read_text())):
                if isinstance(n, ast.FunctionDef) and any(getattr(d, "id", "") in ("user_fn", "account_fn") for d in n.decorator_list):
                    body = [s for s in n.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
                    self.assertEqual(body, [], f"{f.name}:{n.name}")


if __name__ == "__main__":
    unittest.main()
