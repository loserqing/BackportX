"""Synthetic multi-file changes, with no project fixtures or external calls."""

import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from backportx import semantic_agent as sa
from backportx.contracts import classify
from backportx.model import Snapshot
from backportx.port import generate
from backportx.verify import save, sha


def pair(expr):
    return Snapshot(
        {
            f"{owner}.java": "class " + owner + " { int size(int n) {" + expr + "} }"
            for owner in ("First", "Second")
        }
    )


class Client:
    limit = 4
    calls = 0
    output_left = 1000
    receipts = []

    def __init__(self, actions):
        self.actions = iter(actions)
        self.states = []

    def request(self, system, data):
        self.states.append(json.dumps(data))
        self.calls += 1
        return next(self.actions)


class SemanticTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name) / "initial"
        (root / "acceptance").mkdir(parents=True)
        lock = root / "acceptance/frozen.json"
        save(lock, {})
        self.v = SimpleNamespace(
            root=root, condition_stamp="STAMP", bind=lambda *args: {}
        )
        self.stamp = sha(lock)
        self.pre = pair("return n;")
        self.post = pair("return n+1;")
        self.old = pair("if(n<0)return 0;return n;")
        self.first = pair("return n+1;")
        self.contract = classify(self.pre.sources, self.post.sources)
        self.check = dict(mode="NO_KNOWN_BLOCKER", blockers=[])
        self.trace = dict(attempts=1, selected="initial")
        self.initial = dict(
            status="FOCUS_FAILED",
            accepted=False,
            precision=dict(pending=["PRIVATE_TEST"]),
            focus=dict(counts={"FAIL": 1}, log="PRIVATE_LOG"),
        )
        self.body = "{if(n<0)return 0;return n+1;}"
        self.edit = dict(action="verify", bodies={"m0": self.body, "m1": self.body})
        self.verify_result = dict(
            status="FIX_EVIDENCE",
            accepted=True,
            compiled=True,
            historical_acceptance=dict(
                frozen_sha256=self.stamp, accepted=True, blockers=[]
            ),
            historical_audit=dict(blockers=[]),
            conditions=dict(frozen="STAMP"),
        )

    def run_search(self, answers, initial=True, evidence=None):
        self.client = Client(answers)

        def build(client):
            return generate(
                self.pre.sources, self.post.sources, self.old.sources, client
            )

        def verify(path, v, h, old, draft, info):
            self.draft = draft
            if hasattr(self, "results"):
                return next(self.results)
            return self.verify_result

        with patch(
            "backportx.rescope.checker", return_value=lambda *args: {"compiled": True}
        ):
            return sa.search(
                lambda: self.client,
                build,
                verify,
                self.v,
                None,
                (self.pre, self.post, self.old),
                self.contract,
                self.check,
                None,
                self.trace,
                self.initial if initial else None,
                self.first if initial else None,
                {},
                evidence=evidence,
            )

    def test_transmit_only_correlated_ids_and_counts(self):
        from backportx.repair_evidence import Evidence

        snapshots = (self.pre, self.post, self.old)
        key = sorted(self.contract["existing"])[0]
        data = dict(
            status="SAME_FAILURE_OBSERVED",
            next_step="REVIEW_BEHAVIOR_FOR_BACKPORT",
            source_ids=[s.id for s in snapshots],
            test_digest="PRIVATE_DIGEST",
            probe=dict(
                classes="PRIVATE_FOLDER",
                mode="ORIGINAL",
                removed=0,
                targets={"PRIVATE_TEST": "FAIL"},
            ),
            signals=[dict(test="PRIVATE_TEST", methods=[key, "PRIVATE_OTHER"])],
        )
        evidence = Evidence(self.v, data, snapshots, self.stamp)
        self.initial["semantic_replay"] = dict(
            status="TARGETS_PENDING", reproduced_pending=1
        )
        self.initial["precision"]["pending"] = []
        self.run_search([dict(action="stop")], evidence=evidence)
        request = json.loads(self.client.states[0])
        self.assertEqual(request["semantic_evidence"]["observed_methods"], ["m0"])
        self.assertEqual(request["initial"]["semantic_replay"]["reproduced_pending"], 1)
        self.assertNotIn("PRIVATE", str(self.client.states))
        self.check["blockers"] = ["focus_unavailable_or_unstable"]
        self.assertEqual(
            sa.route(self.check, self.contract, self.initial), "RESTORE_TESTS"
        )
        self.assertEqual(
            evidence.prompt(
                dict(
                    conflicts={
                        "m0": dict(
                            target_signature="int size(int n)",
                            target_body="{if(n<0)return 0;return n;}",
                        )
                    }
                )
            ).get("observed_methods"),
            None,
        )

    def test_read_then_joint_edit(self):
        result = self.run_search([dict(action="read", queries=["size"]), self.edit])
        self.assertTrue(sa.eligible(result))
        self.assertEqual(self.trace["selected"], "semantic-1")
        self.assertEqual(len(self.draft.sources), 2)
        for m in self.draft.members.values():
            self.assertEqual(m.body.text.decode(), self.body)
        self.assertNotIn("PRIVATE", str(self.client.states))

    def test_reject_escaped_scope_then_correct(self):
        result = self.run_search(
            [dict(action="verify", bodies={"other": self.body}), self.edit]
        )
        self.assertEqual(self.trace["selected"], "semantic-2")
        self.assertTrue(result["accepted"])
        self.assertIn("invalid_scope", self.client.states[-1])

    def test_conflicting_body_before_candidate(self):
        self.old = pair("return n*2;")
        result = self.run_search(
            [
                dict(
                    action="verify",
                    bodies=dict(m0="{return n*2+1;}", m1="{return n*2+1;}"),
                )
            ],
            False,
        )
        self.assertTrue(result and result["accepted"], self.trace)

    def test_reject_regression_and_changed_lock(self):
        for bad in ("audit", "stamp", "preflight"):
            self.setUp()
            if bad == "stamp":
                self.verify_result["conditions"]["frozen"] = "drift"
            if bad == "audit":
                self.verify_result["historical_audit"]["blockers"] = ["regression"]
            if bad == "preflight":
                self.check["mode"] = "DIAGNOSTIC_ONLY"
            self.assertIsNone(self.run_search([self.edit]))
            self.assertEqual(self.trace["selected"], "initial")

    def test_contract_conflict_never_opens_client(self):
        from backportx.contract_decision import decide

        self.initial["status"] = "LEGACY_CONFLICT"
        self.initial["semantic_replay"] = dict(status="TARGETS_PENDING")
        self.initial["contract_decision"] = decide(
            self.initial, {"k": dict(finding="EXPECTED_VALUE_CHANGED_IN_PATCH")}
        )
        self.assertIsNone(self.run_search([]))
        self.assertEqual(self.client.calls, 0)
        self.assertEqual(self.trace["semantic"]["stop"], "REVIEW_CONTRACT")

    def test_mixed_gap_model_receives_task_before_any_advice(self):
        from backportx.contract_decision import decide

        self.initial.update(
            semantic_replay=dict(status="TARGETS_PENDING"),
            historical_acceptance=dict(blockers=["full_rollback_unverified"]),
        )
        self.initial["contract_decision"] = decide(self.initial, {})
        self.verify_result["historical_audit"]["blockers"] = ["regression"]
        self.assertIsNone(self.run_search([self.edit]))
        self.assertEqual(self.client.calls, 1)
        first = json.loads(self.client.states[0])
        self.assertIn("m0", first["task"]["conflicts"])
        self.assertEqual(first["base_candidate"], self.first.id)
        self.assertNotIn("options", first)
        self.assertTrue(
            first["initial"]["contract_decision"]["facts"]["rollback_missing"]
        )
        self.assertEqual(self.trace["selected"], "initial")

    def test_model_revises_using_bound_feedback(self):
        partial = dict(
            self.verify_result,
            accepted=False,
            status="FOCUS_FAILED",
            precision=dict(pending=["PRIVATE"]),
            focus={"counts": {"FAIL": 1}},
        )
        self.results = iter([partial, self.verify_result])
        first = dict(action="verify", bodies={"m0": self.body})
        result = self.run_search(
            [first, dict(action="read", queries=["size"]), self.edit]
        )
        self.assertTrue(sa.eligible(result))
        last = json.loads(self.client.states[-1])
        self.assertEqual(last["previous_bodies"], first["bodies"])
        self.assertEqual(last["history"][0]["pending"], 1)
        self.assertNotIn("PRIVATE", str(self.client.states))
        self.assertEqual(self.trace["selected"], "semantic-2")
        self.assertEqual(self.trace["attempts"], 3)

    def test_dependency_inspection_never_opens_scope(self):
        post = pair("return size(n)+1;")
        rows = sa.dependencies(
            {"conflicts": {"m0": {"member": "First#size(int)"}}},
            (self.pre, post, self.old),
            None,
            "m0",
        )
        self.assertEqual(rows[0]["symbol"], "size")
        self.assertEqual(rows[0]["side"], "upstream")
        query = dict(action="dependency", id="m0")
        self.assertIsNone(
            self.run_search([dict(action="dependency", id="../PRIVATE"), query, query])
        )
        self.assertNotIn("PRIVATE", str(self.client.states))
        self.assertEqual(self.trace["semantic"]["stop"], "STALLED")
        self.assertEqual(self.trace["attempts"], 1)

    def test_script_cannot_approve_or_expand_budget(self):
        self.assertIsNone(
            self.run_search(
                [{"action": "verify", "bodies": self.edit["bodies"], "accepted": True}]
                * 4
            )
        )
        self.assertEqual(self.client.calls, 4)
        self.assertEqual(self.trace["attempts"], 1)
        self.assertEqual(self.trace["semantic"]["stop"], "BUDGET_EXHAUSTED")

    def test_stops_on_unsupported_or_missing_evidence(self):
        for reason in ("VERIFY_EVIDENCE", "RESTORE_TESTS", "REVIEW_CONTRACT"):
            self.initial["contract_decision"] = {"action": reason}
            self.assertIsNone(self.run_search([]))
            self.assertEqual(self.client.calls, 0)
        self.check["blockers"] = ["legacy_skipped"]
        self.assertIsNone(self.run_search([], initial=False))
        self.assertEqual(self.client.calls, 0)

    def test_duplicate_then_stop_leaves_initial_artifact(self):
        unchanged = {"action": "verify", "bodies": {"m0": "{return n+1;}"}}
        self.assertIsNone(self.run_search([unchanged, {"action": "stop"}]))
        self.assertEqual(self.trace["attempts"], 1)
        self.assertEqual(
            self.trace["semantic"]["events"][0]["reason"], "duplicate revision"
        )
        self.assertEqual(self.trace["selected"], "initial")
        self.assertIn("duplicate", self.client.states[-1])

    def test_missing_provider_suite_blocks_otherwise_accepted_candidate(self):
        self.initial["provider_tests"] = {"tests": ["PRIVATE_PROVIDER"]}
        self.assertIsNone(self.run_search([self.edit]))
        self.assertNotIn("PRIVATE", str(self.client.states))
        self.assertEqual(self.trace["semantic"]["reason"], "lost provider checks")
        self.assertEqual(self.trace["selected"], "initial")

    def test_no_call_without_useful_delta(self):
        self.initial["precision"] = {}
        self.assertIsNone(self.run_search([]))
        self.assertEqual(self.client.calls, 0)

    def test_no_skipping_affects_gate(self):
        f = dict(
            plan=dict(
                status="READY",
                targets={"C#run()": "modified"},
                methods={"C#run": ["C#run()"]},
            ),
            contract=self.contract,
            suites={
                k: dict(status="STABLE", rows={"C#run": ["id", "PASS", None]})
                for k in ("focus", "control", "legacy")
            },
        )
        self.assertFalse(sa.assess(f, dict(status="REBUILT"))["blockers"])
        f["suites"]["control"]["rows"]["C#run"][1] = "FAIL"
        f["suites"]["legacy"]["rows"]["C#run"][1] = "SKIP"
        gaps = sa.assess(f, {})["blockers"]
        self.assertIn("prior_target_not_green", gaps)
        self.assertIn("legacy_skipped", gaps)
        self.assertIn("environment_unavailable", gaps)

    def test_missing_target_detected_without_candidate(self):
        f = dict(
            plan=dict(
                status="READY",
                targets={"Item#newCase()": "added"},
                unchanged=["Item#base()"],
                methods={
                    "Item#base": ["Item#base()"],
                    "Item#newCase": ["Item#newCase()"],
                },
            ),
            contract=self.contract,
            suites={
                k: dict(status="STABLE", rows={"Item#base": ["id", "PASS", None]})
                for k in ("focus", "control", "legacy")
            },
        )
        self.assertIn(
            "missing_target", sa.assess(f, dict(status="REBUILT"))["blockers"]
        )
        f["suites"]["focus"]["rows"]["Item#newCase"] = ["new", "FAIL", None]
        self.assertEqual(
            sa.assess(f, dict(status="REBUILT"))["mode"], "NO_KNOWN_BLOCKER"
        )
