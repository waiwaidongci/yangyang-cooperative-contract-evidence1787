"""CLI and packaged scenario coverage for the contract search feature."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]


class ContractSearchCli(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "cli-contract.db"
        self.env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}

    def run_cli(self, *args, input_text=None):
        return subprocess.run(
            [sys.executable, "-m", "service", "--db", str(self.db), *args],
            cwd=str(REPO_ROOT), env=self.env, input=input_text,
            capture_output=True, text=True, timeout=60,
        )

    def test_actions_listing_contains_search_family(self):
        completed = self.run_cli("actions")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        for name in ("search-payment-terms", "register-contract-edition",
                     "withdraw-contract-chapter", "restore-contract-chapter",
                     "run-chapter-index"):
            self.assertIn(name, payload["actions"])

    def test_cli_dispatches_lifecycle_and_search_as_json(self):
        grant = self.run_cli("grant-desk", "--json", json.dumps({
            "desk": "buyer", "revision": 1, "allow": ["procurement"], "deny": [],
        }))
        self.assertEqual(grant.returncode, 0, grant.stderr)
        self.assertEqual(json.loads(grant.stdout)["result"]["revision"], 1)

        register = self.run_cli("register-contract-edition", "--json", json.dumps({
            "contract": "cli-c01", "edition": 1, "caption": "CLI 合同",
            "chapters": ["pay-1"],
        }))
        self.assertEqual(register.returncode, 0, register.stderr)
        self.assertEqual(json.loads(register.stdout)["result"]["state"], "registering")

        ingest = self.run_cli("ingest-contract-chapters", "--input", "-",
                              input_text=json.dumps({
                                  "contract": "cli-c01", "edition": 1,
                                  "chapters": [{
                                      "chapter": "pay-1", "title": "付款条款",
                                      "audience": "procurement",
                                      "text": "付款账期30天，凭发票付款。",
                                  }],
                              }))
        self.assertEqual(ingest.returncode, 0, ingest.stderr)
        self.assertTrue(json.loads(ingest.stdout)["result"]["complete"])

        self.assertEqual(self.run_cli("run-chapter-index").returncode, 0)
        activate = self.run_cli("activate-contract-edition", "--json",
                               json.dumps({"contract": "cli-c01", "edition": 1}))
        self.assertEqual(activate.returncode, 0, activate.stderr)
        self.assertTrue(json.loads(activate.stdout)["result"]["switched"])

        search = self.run_cli("search-payment-terms", "--json", json.dumps({
            "desk": "buyer", "at": 600000, "keywords": ["付款", "账期"],
        }))
        self.assertEqual(search.returncode, 0, search.stderr)
        result = json.loads(search.stdout)["result"]
        self.assertEqual([r["chapter"] for r in result["results"]], ["pay-1"])
        hit = result["results"][0]
        self.assertEqual(hit["version"], 1)
        self.assertEqual(hit["source"]["contract"], "cli-c01")

    def test_demo_scenario_fixture_runs_through_cli(self):
        scenario = REPO_ROOT / "fixtures" / "contract-search-demo.json"
        steps = json.loads(scenario.read_text("utf-8"))
        completed = self.run_cli("demo", "--scenario", str(scenario))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["passed"], len(steps))
        self.assertEqual(len(payload["steps"]), len(steps))

    def test_cli_business_error_returns_json_error_envelope(self):
        completed = self.run_cli("search-payment-terms", "--json",
                                  json.dumps({"desk": "buyer", "at": 1, "keywords": []}))
        self.assertEqual(completed.returncode, 2)
        error = json.loads(completed.stderr)["error"]
        self.assertEqual(error["code"], "invalid_action_input")


if __name__ == "__main__":
    unittest.main()
