"""Behavior contracts for keyword payment-term search and edition lifecycle.

These tests exercise the same dispatch surface as the CLI and HTTP entry points
and narrate the full business sequence from the task: ranked keyword matching,
batched edition ingestion with atomic cutover, cross-edition chapter withdrawal,
edition-scoped explicit restore, resumable indexing and late records.
"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from service.application import Application
from service.domain import contract_editions, keyword_search
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError

REPO_ROOT = Path(__file__).resolve().parents[1]
DESK = "buyer"
AT = 600000
CONTRACT = "orchard-c01"
KEYWORDS = ["付款", "账期", "发票", "违约金", "保证金"]

V1_CHAPTERS = [
    {
        "chapter": "pay-a",
        "title": "付款方式",
        "audience": "procurement",
        "text": "付款方式为银行转账，采购方凭供应方开具的发票支付货款。",
    },
    {
        "chapter": "pay-b",
        "title": "账期与违约金",
        "audience": "procurement",
        "text": "付款账期为验收合格后30天；逾期付款按日万分之五支付违约金。",
    },
    {
        "chapter": "pay-c",
        "title": "发票与保证金",
        "audience": "procurement",
        "text": "供应方开具增值税发票，并缴纳履约保证金。",
    },
    {
        "chapter": "pay-d",
        "title": "财务对账",
        "audience": "finance",
        "text": "财务部门按月对账，发票与付款凭证归档。",
    },
]
V1_MANIFEST = [item["chapter"] for item in V1_CHAPTERS]
V2_EXTRA = {
    "chapter": "pay-e",
    "title": "质量保证金",
    "audience": "procurement",
    "text": "质量保证金为合同金额的5%，质保期满后30天内无息退还。",
}
V2_MANIFEST = V1_MANIFEST + ["pay-e"]


class ContractSearchCase(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "contract-search.db"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        self.call("grant-desk", {
            "desk": DESK, "revision": 1, "allow": ["procurement"], "deny": [], "active_at": 0,
        })

    def call(self, action, data):
        return self.app.dispatch(action, data)[0]

    def expect_error(self, status, action, data):
        with self.assertRaises(ServiceError) as caught:
            self.call(action, data)
        self.assertEqual(caught.exception.status, status,
                         f"{action} raised {caught.exception.status} instead of {status}: "
                         f"{caught.exception.code}")
        return caught.exception

    def grant(self, revision, allow, deny=None, active_at=0):
        return self.call("grant-desk", {
            "desk": DESK, "revision": revision, "allow": allow,
            "deny": deny or [], "active_at": active_at,
        })

    def register(self, edition=1, chapters=None, contract=CONTRACT, caption="Orchard 供应合同"):
        return self.call("register-contract-edition", {
            "contract": contract, "edition": edition, "caption": caption,
            "chapters": V1_MANIFEST if chapters is None else chapters, "at": 0,
        })

    def ingest(self, edition, chapters, contract=CONTRACT, batch_id=None):
        data = {"contract": contract, "edition": edition, "chapters": chapters, "at": AT}
        if batch_id:
            data["batch_id"] = batch_id
        return self.call("ingest-contract-chapters", data)

    def index(self, limit=None, **extra):
        data = {"at": AT}
        if limit is not None:
            data["limit"] = limit
        data.update(extra)
        return self.call("run-chapter-index", data)

    def activate(self, edition=1, contract=CONTRACT):
        return self.call("activate-contract-edition",
                          {"contract": contract, "edition": edition, "at": AT})

    def search(self, keywords=KEYWORDS, **patch):
        data = {"desk": DESK, "at": AT}
        if keywords is not None:
            data["keywords"] = keywords
        data.update(patch)
        return self.call("search-payment-terms", data)

    def seed_active_v1(self):
        self.register(1, V1_MANIFEST)
        self.ingest(1, V1_CHAPTERS[:2], batch_id="batch-v1-1")
        self.ingest(1, V1_CHAPTERS[2:], batch_id="batch-v1-2")
        self.index()
        self.activate(1)


class KeywordRankingAndProvenance(ContractSearchCase):
    def test_more_matched_keywords_rank_higher_with_version_and_source(self):
        self.seed_active_v1()
        result = self.search()
        # pay-b matches 3 keywords, pay-a and pay-c each match 2 (tie broken by
        # occurrence density then stable chapter id); finance-only pay-d is
        # invisible to the procurement desk.
        self.assertEqual([row["chapter"] for row in result["results"]],
                         ["pay-b", "pay-a", "pay-c"])
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["policy_revision"], 1)
        top = result["results"][0]
        self.assertEqual(top["chapter"], "pay-b")
        self.assertEqual(top["rank"], 1)
        self.assertEqual(top["match_count"], 3)
        self.assertEqual(top["matched_keywords"], ["付款", "账期", "违约金"])
        self.assertGreaterEqual(top["match_total"], 4)
        self.assertIn("违约金", top["snippet"])
        self.assertIn("付款账期", top["text"])
        for rank, row in enumerate(result["results"], 1):
            self.assertEqual(row["rank"], rank)
            self.assertEqual(row["version"], 1)
            self.assertEqual(row["edition"], 1)
            self.assertEqual(row["contract"], CONTRACT)
            self.assertEqual(row["source"]["contract"], CONTRACT)
            self.assertEqual(row["source"]["edition"], 1)
            self.assertEqual(row["source"]["chapter"], row["chapter"])
            self.assertEqual(row["provenance"]["batch_id"],
                             "batch-v1-1" if row["chapter"] in {"pay-a", "pay-b"} else "batch-v1-2")

    def test_query_string_is_split_into_keywords(self):
        self.seed_active_v1()
        result = self.search(None, query="付款 发票")
        self.assertEqual(result["keywords"], ["付款", "发票"])
        self.assertEqual([row["chapter"] for row in result["results"]],
                         ["pay-a", "pay-b", "pay-c"])
        self.assertEqual(result["results"][0]["matched_keywords"], ["付款", "发票"])

    def test_keyword_input_shapes_are_accepted(self):
        self.seed_active_v1()
        nested = self.call("search-payment-terms",
                           {"desk": DESK, "at": AT, "query": {"keywords": ["违约金"]}})
        self.assertEqual([r["chapter"] for r in nested["results"]], ["pay-b"])
        string_keywords = self.call("search-payment-terms",
                                    {"desk": DESK, "at": AT, "keywords": "付款 发票"})
        self.assertEqual([r["chapter"] for r in string_keywords["results"]],
                         ["pay-a", "pay-b", "pay-c"])
        short_field = self.call("search-payment-terms",
                                {"desk": DESK, "at": AT, "q": "违约金"})
        self.assertEqual([r["chapter"] for r in short_field["results"]], ["pay-b"])

    def test_pagination_keeps_global_ranks(self):
        self.seed_active_v1()
        first = self.search(limit=1)
        self.assertEqual((first["returned"], first["total"]), (1, 3))
        self.assertEqual(first["results"][0]["chapter"], "pay-b")
        second = self.search(limit=1, offset=1)
        self.assertEqual(second["results"][0]["rank"], 2)
        self.assertEqual(second["results"][0]["chapter"], "pay-a")

    def test_contract_filter_and_no_match(self):
        self.seed_active_v1()
        self.assertEqual(self.search(contracts=["other-contract"])["total"], 0)
        only = self.search(contracts=[CONTRACT], keywords=["违约金"])
        self.assertEqual([row["chapter"] for row in only["results"]], ["pay-b"])

    def test_invalid_keyword_requests_are_rejected(self):
        self.seed_active_v1()
        base = {"desk": DESK, "at": AT}
        self.expect_error(422, "search-payment-terms", {**base})
        self.expect_error(422, "search-payment-terms", {**base, "keywords": []})
        self.expect_error(422, "search-payment-terms", {**base, "keywords": ["  "]})
        self.expect_error(422, "search-payment-terms", {**base, "keywords": ["ok", 3]})
        self.expect_error(422, "search-payment-terms", {**base, "keywords": ["k"] * 17})
        self.expect_error(422, "search-payment-terms", {**base, "query": "   "})
        self.expect_error(422, "search-payment-terms", {"desk": "Bad Desk", "at": AT, "keywords": ["付款"]})
        self.expect_error(422, "search-payment-terms", {"desk": DESK, "at": "now", "keywords": ["付款"]})

    def test_normalizer_and_counter_unit(self):
        self.assertEqual(keyword_search.normalize_text("  Payment　TERMS "), "payment terms")
        matched, count, total = keyword_search.match_keywords("付款付款 账期", ["付款", "账期", "发票"])
        self.assertEqual((matched, count, total), (["付款", "账期"], 2, 3))

    def test_bare_and_business_aliases_dispatch(self):
        self.seed_active_v1()
        for action in ("search", "payment-search", "search-keywords"):
            result = self.call(action, {"desk": DESK, "at": AT, "keywords": ["违约金"]})
            self.assertEqual([row["chapter"] for row in result["results"]], ["pay-b"], action)


class BatchEditionSwitch(ContractSearchCase):
    def test_old_edition_remains_searchable_until_all_registered_chapters_arrive(self):
        self.seed_active_v1()
        # New edition registered with five chapters; only two batches land.
        self.register(2, V2_MANIFEST, caption="Orchard 2026 修订二版")
        self.ingest(2, V1_CHAPTERS[:2], batch_id="v2-batch-1")
        self.index(limit=1)  # partial index run, then the worker stops
        before = self.search(KEYWORDS + ["质保期满"])
        self.assertEqual([row["version"] for row in before["results"]], [1] * before["total"])
        self.assertNotIn("pay-e", [row["chapter"] for row in before["results"]])
        status = self.call("contract-edition-status", {"contract": CONTRACT})
        v2 = next(e for e in status["contracts"][0]["editions"] if e["edition"] == 2)
        self.assertEqual(v2["state"], "registering")
        self.assertEqual(set(v2["missing"]), {"pay-c", "pay-d", "pay-e"})
        # Cutover is refused while the manifest is incomplete and the old head stays.
        conflict = self.expect_error(409, "activate-contract-edition", {"contract": CONTRACT, "edition": 2})
        self.assertEqual(conflict.code, "chapters_incomplete")
        self.assertEqual(self.call("contract-edition-status", {"contract": CONTRACT})
                         ["contracts"][0]["active_edition"], 1)

    def test_complete_manifest_switches_whole_contract_atomically(self):
        self.seed_active_v1()
        self.register(2, V2_MANIFEST)
        self.ingest(2, V1_CHAPTERS + [V2_EXTRA], batch_id="v2-full")
        progress = self.index()
        self.assertEqual(progress["remaining"], 0)
        switched = self.activate(2)
        self.assertTrue(switched["switched"])
        self.assertEqual(switched["generation"], 2)
        self.assertEqual(switched["previous_edition"], 1)
        status = self.call("contract-edition-status", {"contract": CONTRACT})
        head = status["contracts"][0]
        self.assertEqual(head["active_edition"], 2)
        states = {e["edition"]: e["state"] for e in head["editions"]}
        self.assertEqual(states, {1: "superseded", 2: "active"})
        result = self.search(KEYWORDS + ["质保期满"])
        self.assertTrue(result["results"])
        self.assertTrue(all(row["version"] == 2 for row in result["results"]))
        self.assertIn("pay-e", [row["chapter"] for row in result["results"]])
        new_chapter = next(row for row in result["results"] if row["chapter"] == "pay-e")
        self.assertEqual(new_chapter["matched_keywords"], ["保证金", "质保期满"])
        # Activating the active edition again is a stable no-op switch.
        again = self.activate(2)
        self.assertFalse(again["switched"])
        self.assertEqual(again["generation"], 2)

    def test_manifest_and_batch_validation(self):
        self.seed_active_v1()
        self.expect_error(422, "register-contract-edition",
                  {"contract": CONTRACT, "edition": 1, "caption": "x", "chapters": ["a", "a"]})
        self.expect_error(409, "register-contract-edition",
                  {"contract": CONTRACT, "edition": 3, "caption": "x", "chapters": ["a"]})
        self.expect_error(422, "register-contract-edition",
                  {"contract": CONTRACT, "edition": 2, "caption": "x", "chapters": []})
        self.register(2, ["only-a"])
        bad = self.expect_error(422, "ingest-contract-chapters", {
            "contract": CONTRACT, "edition": 2,
            "chapters": [{"chapter": "ghost", "title": "幽灵", "audience": "procurement", "text": "x"}]})
        self.assertEqual(bad.code, "chapter_not_registered")
        # The rejected batch rolled back: nothing stored for edition 2.
        status = self.call("chapter-index-status", {"contract": CONTRACT})
        self.assertEqual([e for e in status["editions"] if e["edition"] == 2], [])
        self.ingest(2, [{"chapter": "only-a", "title": "A", "audience": "procurement", "text": "付款条款"}])
        self.index()
        self.activate(2)
        self.expect_error(409, "ingest-contract-chapters", {
            "contract": CONTRACT, "edition": 2,
            "chapters": [{"chapter": "only-a", "title": "A", "audience": "procurement", "text": "again"}]})

    def test_unknown_edition_actions_are_404(self):
        self.expect_error(404, "activate-contract-edition", {"contract": "nope", "edition": 1})
        self.expect_error(404, "ingest-contract-chapters", {
            "contract": "nope", "edition": 1,
            "chapters": [{"chapter": "a", "title": "A", "audience": "procurement", "text": "x"}]})


class WithdrawalAndRestore(ContractSearchCase):
    def test_withdraw_hides_chapter_immediately_in_active_edition(self):
        self.seed_active_v1()
        self.assertIn("pay-b", [r["chapter"] for r in self.search()["results"]])
        event = self.call("withdraw-chapter",
                          {"contract": CONTRACT, "chapter": "pay-b", "at": AT + 1, "reason": "发布方撤回"})
        self.assertTrue(event["withdrawn"])
        self.assertEqual(event["event_seq"], 1)
        result = self.search()
        self.assertEqual([r["chapter"] for r in result["results"]], ["pay-a", "pay-c"])
        report = self.call("explain-payment-search", {"desk": DESK, "at": AT, "keywords": KEYWORDS})
        contract_report = report["contracts"][0]
        self.assertEqual(contract_report["withdrawn_hidden"], 1)
        self.assertEqual(contract_report["audience_hidden"], 1)
        self.assertEqual(contract_report["ledger_visible"], 2)
        self.expect_error(404, "withdraw-contract-chapter",
                  {"contract": CONTRACT, "chapter": "missing"})

    def test_withdrawal_covers_new_edition_and_restore_is_edition_scoped(self):
        self.seed_active_v1()
        self.register(2, V2_MANIFEST)
        self.ingest(2, V1_CHAPTERS + [V2_EXTRA])
        self.index()
        # Withdraw while the old edition is still the active head.
        self.call("withdraw-contract-chapter",
                  {"contract": CONTRACT, "chapter": "pay-b", "at": AT + 1})
        self.assertEqual([r["chapter"] for r in self.search()["results"]], ["pay-a", "pay-c"])
        # Explicit restore of the NEW edition must not bring the OLD active
        # edition's occurrence back.
        self.call("restore-contract-chapter",
                  {"contract": CONTRACT, "chapter": "pay-b", "edition": 2, "at": AT + 2})
        self.assertNotIn("pay-b", [r["chapter"] for r in self.search()["results"]])
        # After the atomic switch the restored edition is the only served one.
        self.activate(2)
        result = self.search(KEYWORDS + ["质保期满"])
        self.assertEqual(result["results"][0]["chapter"], "pay-b")
        self.assertEqual(result["results"][0]["version"], 2)
        self.assertEqual(result["results"][0]["provenance"]["edition"], 2)
        self.assertTrue(all(row["version"] == 2 for row in result["results"]))
        # A newer withdrawal hides the restored occurrence again.
        self.call("withdraw-contract-chapter",
                  {"contract": CONTRACT, "chapter": "pay-b", "at": AT + 3})
        self.assertNotIn("pay-b", [r["chapter"] for r in self.search(KEYWORDS + ["质保期满"])["results"]])
        # Restore rules and lookup errors.
        self.expect_error(409, "restore-contract-chapter",
                  {"contract": CONTRACT, "chapter": "pay-a", "edition": 2})
        self.expect_error(404, "restore-contract-chapter",
                  {"contract": CONTRACT, "chapter": "pay-b", "edition": 9})
        self.expect_error(404, "restore-contract-chapter",
                  {"contract": CONTRACT, "chapter": "pay-e", "edition": 1})

    def test_index_resume_and_late_records_never_resurrect_withdrawn_chapter(self):
        late_contract = "late-c"
        old_chapter = {
            "chapter": "late-old", "title": "旧版付款账期", "audience": "procurement",
            "text": "旧合同付款账期为15天，按月转账。",
        }
        x_v1 = {
            "chapter": "late-x", "title": "章节X付款条款", "audience": "procurement",
            "text": "章节X：付款方式为转账，账期30天。",
        }
        new_chapter = {
            "chapter": "late-new", "title": "新增验收条款", "audience": "procurement",
            "text": "新增章节：验收后付款，发票随结算单。",
        }
        self.register(1, ["late-old", "late-x"], contract=late_contract, caption="晚到合同")
        self.ingest(1, [old_chapter, x_v1], contract=late_contract)
        self.index()
        self.activate(1, contract=late_contract)
        self.register(2, ["late-old", "late-x", "late-new"], contract=late_contract)
        self.ingest(2, [old_chapter, x_v1, new_chapter], contract=late_contract)
        # Index build is interrupted after one row.
        partial = self.index(limit=1)
        self.assertEqual((partial["processed"], partial["remaining"]), (1, 2))
        # The process restarts against the same durable database and resumes.
        restarted = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        resumed = restarted.dispatch("run-chapter-index", {"at": AT, "limit": 1})[0]
        self.assertEqual((resumed["processed"], resumed["remaining"]), (1, 1))
        # Publisher withdraws late-x: the active old edition loses it at once.
        restarted.dispatch("withdraw-contract-chapter",
                           {"contract": late_contract, "chapter": "late-x", "at": AT + 1})[0]
        old_view = self.search(["账期"], contracts=[late_contract])
        self.assertEqual([r["chapter"] for r in old_view["results"]], ["late-old"])
        # A late-arriving record for the withdrawn chapter lands and its index
        # projection is rebuilt by the resumed indexer.
        late_x_updated = {
            "chapter": "late-x", "title": "章节X晚到记录", "audience": "procurement",
            "text": "章节X晚到记录：付款账期调整，附带特殊词幽灵条款。",
        }
        restarted.dispatch("ingest-contract-chapters",
                           {"contract": late_contract, "edition": 2,
                            "chapters": [late_x_updated], "at": AT + 2})[0]
        finished = restarted.dispatch("run-chapter-index", {"at": AT})[0]
        self.assertEqual(finished["remaining"], 0)
        status = restarted.dispatch("chapter-index-status", {"contract": late_contract})[0]
        self.assertEqual(status["pending_total"], 0)
        with self.app.storage.connection() as db:
            indexed_text = db.execute(
                "SELECT haystack FROM chapter_index WHERE contract=? AND edition=2 AND chapter='late-x'",
                (late_contract,),
            ).fetchone()[0]
            self.assertIn("幽灵", indexed_text)  # the late record really was indexed...
        # ...but the read path still excludes the withdrawn chapter after cutover.
        restarted.dispatch("activate-contract-edition",
                           {"contract": late_contract, "edition": 2, "at": AT + 3})[0]
        hidden_view = self.search(["付款", "账期", "幽灵"], contracts=[late_contract])
        self.assertEqual([r["chapter"] for r in hidden_view["results"]],
                         ["late-old", "late-new"])
        self.assertFalse(any("幽灵" in json.dumps(r, ensure_ascii=False)
                             for r in hidden_view["results"]))
        report = self.call("explain-payment-search",
                           {"desk": DESK, "at": AT, "keywords": ["付款"], "contracts": [late_contract]})
        self.assertEqual(report["contracts"][0]["withdrawn_hidden"], 1)
        # Only an explicit restore of the post-withdrawal edition brings it back.
        restarted.dispatch("restore-contract-chapter",
                           {"contract": late_contract, "chapter": "late-x",
                            "edition": 2, "at": AT + 4})[0]
        restored_view = self.search(["付款", "账期", "幽灵"], contracts=[late_contract])
        # The restored chapter matches all three words and ranks first; the
        # other visible chapters still match the shared payment keywords.
        self.assertEqual([r["chapter"] for r in restored_view["results"]],
                         ["late-x", "late-old", "late-new"])
        restored = restored_view["results"][0]
        self.assertEqual(restored["chapter"], "late-x")
        self.assertEqual(restored["version"], 2)
        self.assertEqual(restored["matched_keywords"], ["付款", "账期", "幽灵"])


class DeskVisibility(ContractSearchCase):
    def test_each_read_uses_live_desk_audiences(self):
        self.seed_active_v1()
        self.assertEqual({r["chapter"] for r in self.search()["results"]},
                         {"pay-a", "pay-b", "pay-c"})
        self.grant(2, ["procurement", "finance"])
        result = self.search(["发票"])
        self.assertEqual(result["policy_revision"], 2)
        self.assertIn("pay-d", {r["chapter"] for r in result["results"]})
        # A narrower live grant removes procurement chapters on the next read.
        self.grant(3, ["finance"])
        result = self.search(KEYWORDS)
        self.assertEqual([r["chapter"] for r in result["results"]], ["pay-d"])
        self.assertEqual(result["audiences"], ["finance"])
        # Blocking the current grant fails every subsequent read.
        self.call("block-desk", {"desk": DESK, "revision": 3, "at": AT, "reason": "shift ended"})
        self.expect_error(403, "search-payment-terms", {"desk": DESK, "at": AT, "keywords": ["付款"]})

    def test_desk_without_effective_grant_is_forbidden(self):
        self.seed_active_v1()
        self.expect_error(403, "search-payment-terms",
                  {"desk": "stranger", "at": AT, "keywords": ["付款"]})

    def test_deny_list_precedes_allow_list(self):
        self.seed_active_v1()
        self.grant(2, ["procurement", "finance"], deny=["finance"])
        result = self.search(["发票"])
        self.assertNotIn("pay-d", [r["chapter"] for r in result["results"]])
        self.assertEqual(result["audiences"], ["procurement"])


class ScenarioFixturePlayback(unittest.TestCase):
    def test_contract_search_demo_scenario_passes(self):
        steps = json.loads((REPO_ROOT / "fixtures" / "contract-search-demo.json").read_text("utf-8"))
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "scenario.db", configure, ACTIONS, REPLAY_ACTIONS)
        from service.scenario import load_steps, play
        played = play(app, load_steps(REPO_ROOT / "fixtures" / "contract-search-demo.json"), None)
        self.assertEqual(played["passed"], len(steps))
        final = app.dispatch("search-payment-terms", {
            "desk": DESK, "at": AT,
            "keywords": ["付款", "账期", "发票", "违约金", "保证金"],
        })[0]
        self.assertEqual([r["chapter"] for r in final["results"]],
                         ["pay-b", "pay-a", "pay-c", "pay-e"])
        self.assertTrue(all(r["version"] == 2 for r in final["results"]))


if __name__ == "__main__":
    unittest.main()
