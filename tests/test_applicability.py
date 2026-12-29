import copy
import subprocess
import tempfile
import unittest
from pathlib import Path

from backportx.acceptance import matrix
from backportx.applicability import assess
from backportx.contracts import classify
from backportx.model import Snapshot
from backportx.precision import resolve
from backportx.test_identity import bind, intact, simple
from backportx.verify import jdk


def row(key, status="PASS"):
    return (key, status, None)


class Applicability(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.pre = Snapshot({"T.java": "class T { int n(){ return 1; } }"})
        self.post = Snapshot({"T.java": "class T { int n(){ return 2; } }"})
        self.case = "Trial#limit()"
        self.plan = dict(
            status="READY",
            targets={self.case: "added"},
            methods={"Trial#limit": [self.case], "Trial#old": ["Trial#old()"]},
            unchanged=["Trial#old()"],
            removed=[],
            intent={self.case: dict(after=["assertEquals(2, t.n())"])},
        )
        rows = {
            "legacy": {"Legacy#x()": row("lx")},
            "control": {"Trial#old()": row("o")},
            "focus": {"Trial#old()": row("o"), self.case: row("t")},
        }
        self.suites = {k: dict(status="STABLE", rows=r) for k, r in rows.items()}

    def result(self, target=None):
        target = target or self.pre
        frozen = dict(
            contract=classify(self.pre.sources, self.post.sources),
            target=target.id,
            plan=self.plan,
            suites=self.suites,
        )
        return assess(
            frozen, self.pre, self.post, target, self.folder / "a", self.folder / "b"
        )

    def test_green_is_not_proof(self):
        self.assertEqual(self.result()["status"], "TARGETS_ALREADY_PASS")
        similar = Snapshot({"T.java": "class T { int n(){ return 2; } int extra; }"})
        self.assertEqual(self.result(similar)["status"], "TARGETS_ALREADY_PASS")
        self.assertEqual(self.result(self.post)["status"], "ALREADY_APPLIED")

    def test_unstable_or_missing_veto(self):
        self.suites["legacy"]["status"] = "UNSTABLE"
        self.assertEqual(self.result(self.post)["status"], "REVIEW")
        self.suites["legacy"]["status"] = "STABLE"
        del self.suites["focus"]["rows"][self.case]
        self.assertIn("missing_target", self.result(self.post)["blockers"])

    def test_no_assertions(self):
        self.plan["intent"][self.case]["after"] = []
        self.assertEqual(self.result(self.post)["status"], "REVIEW")

    def test_duplicates_skips_and_errors(self):
        for r in [row("o"), row("t", "SKIP"), row("t", "ERROR")]:
            self.suites["focus"]["rows"][self.case] = r
            self.assertEqual(self.result(self.post)["status"], "REVIEW")

    def test_direct_failure_on_both_runs(self):
        self.suites["focus"]["rows"][self.case] = (
            "t",
            "FAIL",
            {"type": "java.lang.AssertionError"},
        )
        for side in ["a", "b"]:
            dest = self.folder / side / "focus-xml"
            dest.mkdir(parents=True)
            (dest / "TEST-s.xml").write_text(
                '<testsuite><testcase classname="Trial" name="limit()"><failure type="java.lang.AssertionError">at Trial.limit(Trial.java:7)</failure></testcase></testsuite>'
            )
            self.assertEqual(
                self.result()["status"], "REVIEW" if side == "a" else "REPRODUCED"
            )
        self.assertEqual(self.result(self.post)["status"], "REVIEW")
        self.assertIn("target_not_green", self.result()["baseline_gate_blockers"])


class Inheritance(unittest.TestCase):
    def test_unsupported_names(self):
        self.assertIsNone(
            simple("C#t()[2]", "[engine:junit-jupiter]/[class:C]/[method:t()]")
        )
        self.assertIsNone(
            simple("C#t()", "[engine:junit-jupiter]/[class:Other]/[method:t()]")
        )
        self.assertIsNone(simple("C#t(int)", "unknown"))
        self.assertEqual(
            simple("C#t", "[engine:junit-vintage]/[runner:C]/[test:t(C)]"), "C#t"
        )

    def test_concrete_children_separate_and_locked(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Path(tmp)
            java = jdk()
            src = b / "Parent.java"
            src.write_text("""package p;
abstract class Parent { public void testValue() {} }
abstract class Middle extends Parent {}
class Child extends Middle { public void own() {} }
class Another extends Parent {}
class Over extends Parent { public void testValue() {} }
class Foreign { public void testValue() {} }""")
            for name in ("control", "focus"):
                subprocess.run(
                    [java / "javac", "-proc:none", "-d", b / (name + "-classes"), src],
                    check=True,
                )

            def execution(owner, symbol="testValue"):
                return {
                    f"p.{owner}#{symbol}()": row(
                        f"[engine:junit-jupiter]/[class:p.{owner}]/[method:{symbol}()]"
                    )
                }

            declared = "p.Parent#testValue()"
            plan = dict(
                status="READY",
                targets={declared: "modified"},
                methods={"p.Parent#testValue": [declared]},
                removed=[],
                unchanged=[],
            )
            good = execution("Child") | execution("Another") | execution("Child", "own")
            rows = good | execution("Over") | execution("Foreign")
            suites = dict(legacy={"other": row("other")}, control=rows, focus=rows)
            new = bind(plan, suites, b, b / "lookup", java, [])
            self.assertEqual(len(new["inherited"]), 2)
            self.assertEqual(len(new["verified_peers"]), 1)
            self.assertEqual(resolve(new["methods"], "p.Child#testValue()"), declared)
            for unknown in (
                "p.Other#testValue()",
                "p.Over#testValue()",
                "p.Foreign#testValue()",
                "p.Child#testValue()[1]",
            ):
                self.assertIsNone(resolve(new["methods"], unknown))
            self.assertIn(
                "unmapped_non_target", matrix(new, suites, suites)["blockers"]
            )
            baseline = dict(suites, control=good, focus=good)
            self.assertFalse(matrix(new, baseline, baseline)["blockers"])
            candidate = copy.deepcopy(baseline)
            candidate["focus"].pop("p.Another#testValue()")
            self.assertIn(
                "focus_identity_drift", matrix(new, baseline, candidate)["blockers"]
            )
            self.assertTrue(intact(new, b / "focus-classes"))
            (b / "focus-classes/p/Middle.class").write_bytes(b"changed")
            self.assertFalse(intact(new, b / "focus-classes"))
            self.assertNotIn("inherited", plan)
