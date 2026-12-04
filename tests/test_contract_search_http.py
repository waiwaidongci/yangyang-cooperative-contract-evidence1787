"""HTTP contract for the keyword-search action family."""

import json
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.http_api import ApiServer


class ContractSearchHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.path = Path(cls.directory.name) / "http-contract.db"
        cls.app = Application(cls.path, configure, ACTIONS, REPLAY_ACTIONS)
        cls.api = ApiServer(("127.0.0.1", 0), cls.app)
        cls.addClassCleanup(cls.api.server_close)
        worker = Thread(target=cls.api.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 2)
        cls.addClassCleanup(cls.api.shutdown)

    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection(*self.api.server_address, timeout=5)
        self.addCleanup(conn.close)
        raw = json.dumps(body) if body is not None else None
        hdrs = {"Content-Type": "application/json"} if raw is not None else {}
        hdrs.update(headers or {})
        conn.request(method, path, raw, hdrs)
        response = conn.getresponse()
        payload = json.loads(response.read())
        return response.status, payload

    def post(self, action, data):
        return self.request("POST", f"/v1/actions/{action}", data)

    def test_action_catalog_exposes_search_family_and_aliases(self):
        status, body = self.request("GET", "/v1/actions")
        self.assertEqual(status, 200)
        for name in (
            "search-payment-terms", "keyword-search", "find-payment-terms",
            "register-contract-edition", "ingest-contract-chapters",
            "activate-contract-edition", "withdraw-contract-chapter",
            "restore-contract-chapter", "run-chapter-index", "resume-chapter-index",
            "chapter-index-status", "explain-payment-search",
        ):
            self.assertIn(name, body["actions"])

    def test_full_keyword_flow_over_http(self):
        status, body = self.post("grant-desk", {
            "desk": "http-buyer", "revision": 1, "allow": ["procurement"], "deny": [],
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["revision"], 1)

        status, body = self.post("register-contract-edition", {
            "contract": "http-c01", "edition": 1, "caption": "HTTP 合同",
            "chapters": ["pay-a", "pay-b"],
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["state"], "registering")

        status, body = self.post("ingest-contract-chapters", {
            "contract": "http-c01", "edition": 1,
            "chapters": [
                {"chapter": "pay-a", "title": "付款方式", "audience": "procurement",
                 "text": "付款方式为银行转账，凭发票付款。"},
                {"chapter": "pay-b", "title": "账期条款", "audience": "procurement",
                 "text": "付款账期30天，逾期支付违约金。"},
            ],
        })
        self.assertEqual(status, 200, body)
        self.assertTrue(body["result"]["complete"])

        status, body = self.post("run-chapter-index", {"limit": 1})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["processed"], 1)
        status, body = self.post("resume-chapter-index", {})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["remaining"], 0)

        status, body = self.post("switch-contract-edition",
                                 {"contract": "http-c01", "edition": 1})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["result"]["switched"])

        status, body = self.post("keyword-search", {
            "desk": "http-buyer", "at": 600000,
            "keywords": ["付款", "账期", "违约金"],
        })
        self.assertEqual(status, 200, body)
        result = body["result"]
        self.assertEqual([row["chapter"] for row in result["results"]], ["pay-b", "pay-a"])
        top = result["results"][0]
        self.assertEqual(top["match_count"], 3)
        self.assertEqual(top["version"], 1)
        self.assertEqual(top["source"]["contract"], "http-c01")
        self.assertEqual(top["source"]["chapter"], "pay-b")
        self.assertFalse(body["replayed"])

        # Withdrawal is immediate over HTTP as well.
        status, body = self.post("withdraw-chapter",
                                 {"contract": "http-c01", "chapter": "pay-b"})
        self.assertEqual(status, 200, body)
        status, body = self.post("search-payment-terms", {
            "desk": "http-buyer", "at": 600000, "keywords": ["付款", "账期"],
        })
        self.assertEqual(status, 200, body)
        self.assertEqual([row["chapter"] for row in body["result"]["results"]], ["pay-a"])

    def test_business_error_uses_standard_error_envelope(self):
        self.post("grant-desk", {"desk": "buyer", "revision": 1,
                                 "allow": ["procurement"], "deny": []})
        status, body = self.post("search-payment-terms",
                                 {"desk": "buyer", "at": 1, "keywords": []})
        self.assertEqual(status, 422)
        self.assertEqual(body["error"]["code"], "invalid_action_input")
        self.assertIn("message", body["error"])

        status, body = self.post("search-payment-terms",
                                 {"desk": "ghost", "at": 1, "keywords": ["付款"]})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "access_inactive")

    def test_unknown_action_is_404(self):
        status, body = self.post("not-a-real-action", {})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "unknown_action")
