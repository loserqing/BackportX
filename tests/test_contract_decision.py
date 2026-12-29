"""Independent contract shifts, ambiguous histories, and untrusted model replies."""

import unittest
from unittest.mock import Mock, patch

from backportx import contract_decision as cd
from backportx.model import Snapshot
from backportx.semantic_agent import route


def member(body, method="caseA"):
    snap = Snapshot(
        {"Check.java": "class Check { void " + method + "() {\n" + body + "\n} }"}
    )
    return next(iter(snap.members.values()))


class Contracts(unittest.TestCase):
    def test_static_expectation_change(self):
        old = member("assertEquals(1, Mode.read(3));")
        current = member("assertEquals(2, Mode.read(3));")
        data = cd.compare(old, old, [current], 2, "AssertionError")
        self.assertEqual(data["finding"], "EXPECTED_VALUE_CHANGED_IN_PATCH")
        self.assertEqual(data["lines"], [2, 2, 2])

    def test_same_identity_does_not_prove_changed_contract(self):
        old = member("assertTrue(Mode.ready(1));")
        for code in [
            "assertTrue(Mode.ready(1));",
            "assertFalse(Mode.ready(2));",
            "assertFalse(Mode.ready(value));",
            "assertFalse(Mode.ready(1)); assertTrue(Mode.ready(1));",
        ]:
            with self.assertRaises(ValueError):
                cd.compare(old, old, [member(code)], 2, "AssertionError")
        with self.assertRaises(ValueError):
            cd.compare(
                old,
                old,
                [member("assertFalse(Mode.ready(1));")],
                2,
                "NullPointerException",
            )

    def test_prior_exception_expectation_moved(self):
        old = member("Queue q = new Queue();\nq.add(0);")
        code = "Queue q = new Queue();\nassertThrows(BadItem.class, () -> q.add(0));"
        before = member(code)
        target = member(code, "caseB")
        match = cd.compare(old, before, [target], 3, "BadItem")
        self.assertEqual(match["finding"], "EXCEPTION_EXPECTED_BEFORE_PATCH")
        for prev, targets in [
            (old, [target]),
            (before, []),
            (before, [target, target]),
            (before, [member(code.replace("assertThrows", "q.clear(); assertThrows"))]),
            (before, [member(code.replace("BadItem", "OtherError"))]),
        ]:
            with self.assertRaises(ValueError):
                cd.compare(old, prev, targets, 3, "BadItem")

    def test_ambiguous_overload_stops(self):
        output = "invokestatic #1 // Method a/C.lookup:(I)I\ninvokestatic #2 // Method a/C.lookup:(J)I"
        with patch.object(cd, "command", return_value=(0, output)):
            from pathlib import Path

            with self.assertRaises(ValueError):
                cd.static_ref(Mock(bin=Path(".")), None, "T", "lookup", None, "label")


class Decisions(unittest.TestCase):
    def setUp(self):
        self.report = dict(
            status="FOCUS_FAILED",
            accepted=False,
            semantic_replay=dict(status="TARGETS_PENDING", reproduced_pending=1),
            historical_acceptance=dict(blockers=[], unsupported={}),
            private="SECRET",
        )

    def test_eligible_retry_and_blocked_environment(self):
        initial = cd.decide(self.report, {})
        self.assertEqual(initial["action"], "RETRY_REPAIR")
        self.report["contract_decision"] = initial
        self.assertEqual(
            route({"blockers": []}, {"kind": "REPAIR"}, self.report), "TARGET_DELTA"
        )
        self.assertEqual(
            route(
                {"blockers": ["legacy_unavailable_or_unstable"]},
                {"kind": "REPAIR"},
                self.report,
            ),
            "RESTORE_TESTS",
        )
        self.report["historical_acceptance"]["blockers"].append("focus_unavailable")
        self.assertEqual(cd.decide(self.report, {})["action"], "RESTORE_TESTS")

    def test_green_coverage_gap_never_promotes(self):
        self.report["semantic_replay"] = dict(status="TARGETS_GREEN")
        self.report["historical_acceptance"]["unsupported"] = {
            "SECRET": "NOT_EXERCISED"
        }
        review = cd.decide(self.report, {})
        self.assertEqual(review["action"], "VERIFY_EVIDENCE")
        self.report["contract_decision"] = review
        self.assertEqual(
            route({"blockers": []}, {"kind": "REPAIR"}, self.report), "VERIFY_EVIDENCE"
        )
        self.assertNotIn("SECRET", str(review))
        self.assertFalse(self.report["accepted"])

    def test_rollback_gap_does_not_cancel_pending_repair(self):
        self.report["historical_acceptance"]["blockers"] = ["full_rollback_unverified"]
        self.report["contract_decision"] = cd.decide(self.report, {})
        self.assertTrue(self.report["contract_decision"]["facts"]["rollback_missing"])
        self.assertEqual(
            route({"blockers": []}, {"kind": "REPAIR"}, self.report), "TARGET_DELTA"
        )
        self.assertFalse(self.report["accepted"])

    def test_old_and_new_conflict_takes_precedence(self):
        self.report.update(status="LEGACY_CONFLICT")
        for finding in (
            "EXPECTED_VALUE_CHANGED_IN_PATCH",
            "EXCEPTION_EXPECTED_BEFORE_PATCH",
        ):
            decision = cd.decide(self.report, {"SECRET": {"finding": finding}})
            self.report["contract_decision"] = decision
            self.assertEqual(
                route({"blockers": []}, {"kind": "REPAIR"}, self.report),
                "REVIEW_CONTRACT",
            )
            self.assertNotIn("SECRET", str(decision))
        self.assertEqual(
            cd.decide(self.report, {"x": {"finding": "UNRESOLVED"}})["action"],
            "RETRY_REPAIR",
        )
