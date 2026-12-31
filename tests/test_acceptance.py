"""The historical profile may veto a result but must never promote one."""

import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backportx.acceptance import decide, evaluate, freeze, matrix, assertion_sites
from backportx.model import Snapshot
from backportx.verify import save


def result(case, status="PASS", fingerprint="a", kind="java.lang.AssertionError"):
    error = (
        dict(type=kind, full_message_sha256=fingerprint * 64)
        if status in ("FAIL", "ERROR")
        else None
    )
    return (case, status, error)


class HistoricalGate(unittest.TestCase):
    def setUp(self):
        self.test = "Check#delta()"
        self.method = "Lib#change(int)"
        self.plan = dict(
            status="READY",
            methods={"Check#delta": [self.test], "Check#old": ["Check#old()"]},
            targets={self.test: "added"},
            removed=[],
            unchanged=["Check#old()"],
        )
        self.old = dict(
            legacy={"A#old()": result("legacy")},
            control={"Check#old()": result("stable")},
            focus={"Check#old()": result("stable"), self.test: result("delta", "FAIL")},
        )
        self.new = copy.deepcopy(self.old)
        self.new["focus"][self.test] = result("delta")
        self.report = dict(
            status="FIX_EVIDENCE",
            accepted=True,
            compiled=True,
            api="OK",
            compatibility=dict(api="OK", bytecode="OK"),
            overloads=dict(status="STABLE", changes=[]),
            contract=dict(kind="REPAIR", existing=[self.method], expected={}),
            paired=dict(status="MATCH"),
            precision=dict(
                rollback=True, fixed=[self.test], status="TARGET_ASSERTIONS_FIXED"
            ),
            intent=dict(
                test_migration=dict(status="TARGETS_AND_LEGACY_PASS"),
                effectiveness=dict(
                    coverage="COMPLETE",
                    methods={
                        self.method: dict(
                            status="ASSERTION_SENSITIVE", execution="EXECUTED"
                        )
                    },
                ),
            ),
        )
        self.confirmed = {self.method: dict(status="CONFIRMED", matched=[self.test])}

    def gate(self, unstable=()):
        return decide(
            self.report, matrix(self.plan, self.old, self.new, unstable), self.confirmed
        )

    def test_qualified_dependencies_cannot_override_other_vetoes(self):
        self.report.update(
            history=dict(status="FILE_MINIMAL", providers=[dict(required=True)]),
            provider_tests=dict(
                status="MATCH",
                baseline=dict(counts={"PASS": 2}),
                candidate=dict(counts={"PASS": 2}),
            ),
        )

        def qualified():
            return decide(
                self.report,
                matrix(self.plan, self.old, self.new),
                self.confirmed,
                qualified=True,
            )["accepted"]

        self.assertFalse(self.gate()["accepted"])
        self.assertTrue(qualified())
        self.report["accepted"] = False
        self.assertFalse(qualified())
        self.report["accepted"] = True
        self.report["precision"]["rollback"] = False
        self.assertFalse(qualified())
        self.report["precision"]["rollback"] = True
        self.report["provider_tests"]["changes"] = ["case"]
        self.assertFalse(qualified())

    def inherited(self, status="FAIL", kind="java.lang.AssertionError"):
        for group in (self.old, self.new):
            for label in ("control", "focus"):
                group[label]["Check#old()"] = result("stable", status, kind=kind)
        self.report.update(status="FOCUS_FAILED", accepted=False)
        self.report["precision"]["unchanged_failures"] = ["Check#old()"]

    def test_complete(self):
        self.assertTrue(self.gate()["accepted"])

    def test_strict_veto(self):
        for state, accepted in [
            ("FIX_EVIDENCE", False),
            ("BLOCKED", True),
            ("FOCUS_FAILED", False),
        ]:
            self.report.update(status=state, accepted=accepted)
            self.assertFalse(self.gate()["accepted"])

    def test_historical_difference_still_needs_review(self):
        self.inherited()
        self.assertEqual(self.gate()["status"], "REVIEW_EXISTING_FAILURES")
        self.assertFalse(self.gate()["accepted"])

    def test_equal_counts_different_cases(self):
        self.new["focus"]["Check#old()"] = result("stable", "FAIL")
        for entries in (self.old, self.new):
            self.assertEqual(sum(x[1] == "FAIL" for x in entries["focus"].values()), 1)
        self.assertEqual(self.gate()["status"], "REJECTED")

    def test_changed_message_or_type_is_not_an_old_failure(self):
        self.inherited()
        for error in [
            result("stable", "FAIL", "b"),
            result("stable", "FAIL", kind="OtherError"),
        ]:
            self.new["focus"]["Check#old()"] = error
            self.assertEqual(self.gate()["comparison"]["existing_failures"], [])
            self.assertIn("unexplained_non_target", self.gate()["blockers"])

    def test_existing_exception_never_exempt(self):
        for state in ("ERROR", "FAIL"):
            self.inherited(state, "java.lang.IllegalStateException")
            self.assertEqual(self.gate()["comparison"]["existing_failures"], [])

    def test_old_failure_in_legacy_is_blocking_even_if_recovered(self):
        self.old["legacy"]["A#old()"] = result("legacy", "FAIL")
        self.assertIn("legacy_not_green", self.gate()["blockers"])

    def test_old_suite_required(self):
        del self.old["legacy"]
        self.assertIn("legacy_unavailable", self.gate()["blockers"])

    def test_lost_or_reidentified_instance(self):
        self.new["focus"][self.test] = result("other")
        self.assertIn("focus_identity_drift", self.gate()["blockers"])
        del self.new["focus"][self.test]
        self.assertFalse(self.gate()["accepted"])

    def test_new_legacy_failure(self):
        self.new["legacy"]["A#old()"] = result("legacy", "ERROR")
        self.assertEqual(self.gate()["status"], "REJECTED")

    def test_unstable_or_skipped(self):
        for label in self.old:
            self.assertFalse(self.gate([label])["accepted"])
        self.old["legacy"]["A#old()"] = self.new["legacy"]["A#old()"] = result(
            "legacy", "SKIP"
        )
        self.assertIn("legacy_skipped", self.gate()["blockers"])

    def test_test_removed(self):
        self.plan["removed"] = ["Check#other()"]
        self.assertFalse(self.gate()["accepted"])

    def test_compatibility_independent_of_behavior(self):
        self.report["compatibility"]["bytecode"] = "JVM_REVIEW"
        self.assertIn("compatibility_unverified", self.gate()["blockers"])
        self.report["overloads"]["changes"] = ["call"]
        self.assertEqual(self.gate()["status"], "REJECTED")

    def test_changed_method_requires_evidence(self):
        self.report["contract"]["existing"].append("Other#f()")
        self.assertIn("Other#f()", self.gate()["unsupported"])

    def test_api_link_is_insufficient(self):
        self.report["contract"]["expected"] = {"Lib#added()": "x"}
        self.assertIn("api_contract_review", self.gate()["blockers"])

    def mixed(self):
        key = "Lib#added()"
        self.report["contract"].update(
            kind="MIXED",
            expected={key: "hash"},
            mixed=dict(
                inherited={key: dict(origin="Parent", descriptor="()I")},
                declarations={key: "hash"},
                unresolved={},
                state={},
            ),
        )
        self.report["checks"] = {"mixed": {"verified": {key: "()I"}}}
        self.report["intent"]["effectiveness"]["methods"][key] = dict(
            status="ASSERTION_SENSITIVE", execution="EXECUTED"
        )
        self.confirmed[key] = dict(status="CONFIRMED", matched=[self.test])
        return key

    def test_mixed_requires_individual_override_confirmation(self):
        key = self.mixed()
        self.assertTrue(self.gate()["accepted"])
        del self.confirmed[key]
        self.assertIn("change_not_proven", self.gate()["blockers"])

    def test_mixed_requires_every_fixed_assertion_attributed(self):
        self.mixed()
        self.report["precision"]["fixed"].append("Check#unrelated()")
        self.assertIn("unattributed_mixed_assertion", self.gate()["blockers"])

    def test_mixed_cannot_waive_state_or_rollback(self):
        self.mixed()
        self.report["contract"]["mixed"]["state"] = {"Lib#flag": {"kind": "field"}}
        self.report["contract"]["existing"].append("Lib#flag")
        self.assertIn("state_change_unproven", self.gate()["blockers"])
        self.report["precision"]["rollback"] = False
        self.assertIn("full_rollback_unverified", self.gate()["blockers"])

    def test_mixed_unbound_or_inconsistent_declaration_never_passes(self):
        key = self.mixed()
        self.report["contract"]["mixed"]["declarations"][key] = "drift"
        self.assertIn("api_contract_review", self.gate()["blockers"])

    def test_coverage_absent_or_not_hit(self):
        evidence = self.report["intent"]["effectiveness"]
        evidence["coverage"] = "UNAVAILABLE"
        self.assertFalse(self.gate()["accepted"])
        evidence["coverage"] = "COMPLETE"
        evidence["methods"][self.method]["execution"] = "NOT_EXECUTED"
        self.assertIn("change_not_proven", self.gate()["blockers"])

    def test_migrated_and_full_failure_must_agree(self):
        self.confirmed[self.method]["matched"] = ["Check#other()"]
        self.assertIn("full_assertion_mismatch", self.gate()["blockers"])
        self.confirmed[self.method]["status"] = "DIFFERENT_FAILURE"
        self.assertIn("change_not_proven", self.gate()["blockers"])

    def test_relative_assertion_location(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "focus-xml").mkdir()
            s = Snapshot(
                {"Check.java": "class Check {\n @Test void delta(){\n check();\n }\n}"}
            )
            for line, expected in [(3, {self.test: 1}), (5, {})]:
                (d / "focus-xml/TEST-x.xml").write_text(
                    f'<testsuite><testcase classname="Check" name="delta()"><failure type="java.lang.AssertionError">at Check.delta(Check.java:{line})</failure></testcase></testsuite>'
                )
                self.assertEqual(assertion_sites(d, self.plan, s), expected)

    def test_frozen_inputs_cannot_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = SimpleNamespace(
                root=Path(tmp),
                lock={},
                target_tests=self.plan,
                test_lock={},
                fingerprint=lambda: {},
            )
            lock = freeze(
                v, {}, self.report["contract"], SimpleNamespace(id="abc"), None
            )
            save(v.root / "acceptance/frozen.json", {})
            with patch("backportx.acceptance.confirm_bodies", return_value={}):
                with self.assertRaisesRegex(ValueError, "input drift"):
                    evaluate(v, self.report, lock, None)
