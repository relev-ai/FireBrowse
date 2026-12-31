"""Contract checks against the schemas served by FastAPI."""
import sys
import unittest
from pathlib import Path

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import api
import models


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)
        self.addCleanup(self.client.close)
        self.full = self.client.get("/openapi.json").json()
        self.browser = self.client.get("/openapi-agent.json").json()

    def test_schema_matches_live_routes(self):
        routes = {(r.path, method.lower()) for r in api.app.routes
                  if isinstance(r, APIRoute) and r.include_in_schema for method in r.methods}
        actual = {(path, method) for path, ops in self.full["paths"].items() for method in ops}
        self.assertEqual(routes, actual)
        self.assertEqual(self.full, self.client.get("/openapi.json").json())
        self.assertIn("/openapi.json", self.client.get("/docs").text)

    def test_browser_view(self):
        self.assertIn("/v1/admin/users", self.full["paths"])
        self.assertEqual(self.browser["paths"], {
            p: ops for p, ops in self.full["paths"].items() if p.startswith("/v1/browser")
        })
        self.assertFalse({"NewUser", "UserConfig", "UserCreated", "UserUpdate", "Settings"}
                         & set(self.browser["components"]["schemas"]))
        self.assertFalse({"Admin", "Service"} & {t["name"] for t in self.browser["tags"]})
        self.assertEqual(self.browser["servers"][0]["url"], "/")

    def test_operations_describe_results_and_auth(self):
        ids = set()
        for path, ops in self.full["paths"].items():
            for method, op in ops.items():
                with self.subTest(path=path, method=method):
                    self.assertTrue(op.get("description"))
                    if path != "/health":
                        self.assertIn({"HTTPBearer": []}, op["security"])
                        self.assertIn("401", op["responses"])
                    self.assertNotIn(op["operationId"], ids)
                    ids.add(op["operationId"])
                    success = [v for k, v in op["responses"].items() if k.startswith("2")]
                    self.assertTrue(success)
                    for result in success:
                        for item in result["content"].values():
                            self.assertTrue(item.get("schema"))

    def test_examples_are_valid_requests(self):
        for path, ops in self.full["paths"].items():
            for method, op in ops.items():
                if "requestBody" not in op:
                    continue
                if "application/json" not in op["requestBody"]["content"]:
                    continue
                with self.subTest(path=path, method=method):
                    body = op["requestBody"]["content"]["application/json"]
                    model = getattr(models, body["schema"]["$ref"].split("/")[-1])
                    self.assertTrue(body["examples"])
                    for example in body["examples"].values():
                        model.model_validate(example["value"])
        patch = self.full["paths"]["/v1/admin/users/{user_id}"]["patch"]
        self.assertIn('{"config": null}', patch["description"])

    def test_all_refs_resolve_without_external_files(self):
        def visit(node, spec):
            if isinstance(node, dict):
                if "$ref" in node:
                    self.assertTrue(node["$ref"].startswith("#/"))
                    target = spec
                    for part in node["$ref"].split("/")[1:]:
                        target = target[part]
                for child in node.values():
                    visit(child, spec)
            elif isinstance(node, list):
                for child in node:
                    visit(child, spec)
        for spec in (self.full, self.browser):
            visit(spec, spec)
