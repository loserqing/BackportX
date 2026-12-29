"""Contract-level negative cases. No external repository or network required."""

from pathlib import Path
import tempfile
import unittest

from backportx.contracts import (
    api_proof,
    api_verdict,
    bindings,
    classify,
    java_signature,
    missing_methods_only,
)
from backportx.model import Snapshot
from backportx.verify import judge, save


def source(body):
    return {"M.java": "package demo; public class M {" + body + "}"}


A = source("public int f(){return 1;}")
NEW = "public static int inc(int n){return n+1;}"
B = source("public int f(){return 1;}" + NEW)
KEY = "demo.M#inc(int)"
DESC = "(I)I"
TEST = "demo.MTest#testInc()"
ASM = """  public void testInc();
    Code:
       2: invokestatic #88  // Method demo/M.inc:(I)I
       5: invokestatic #73  // Method org/junit/Assert.assertEquals:(II)V
"""
MESSAGE = "'int demo.M.inc(int)'"


class Categories(unittest.TestCase):
    def test_addition(self):
        plan = classify(A, B)
        self.assertEqual(plan["kind"], "NEW_API")
        self.assertEqual(list(plan["expected"]), [KEY])

    def test_private_helper(self):
        self.assertEqual(
            classify(
                A, source("public int f(){return h();} private int h(){return 1;}")
            )["kind"],
            "REPAIR",
        )

    def test_hidden_type(self):
        b = source("public int f(){return 1;} private static class Hidden{" + NEW + "}")
        self.assertEqual(classify(A, b)["kind"], "UNCLASSIFIED")

    def test_mixed(self):
        self.assertEqual(
            classify(A, source("public int f(){return 2;}" + NEW))["kind"], "MIXED"
        )

    def test_read_descriptor(self):
        self.assertEqual(
            java_signature("d.C#x(String[],int)", "([Ljava/lang/String;I)[J"),
            "long[] d.C.x(java.lang.String[], int)",
        )

    def test_bound(self):
        prev = {("public class demo.M", "", "")}
        gained = (
            "public class demo.M",
            "public static int inc(int);",
            "descriptor: (I)I",
        )
        now = prev | {gained}

        def get(old=prev, after=now, candidate=B):
            return bindings(
                classify(A, B),
                Snapshot(A),
                Snapshot(candidate),
                old,
                after,
                {KEY: DESC},
            )

        self.assertEqual(get(), {KEY: DESC})
        self.assertFalse(get(old=now))
        self.assertFalse(get(candidate=source(NEW.replace("n+1", "n+2"))))
        self.assertFalse(
            get(
                after=now
                | {(gained[0], "public static int inc(long);", "descriptor: (J)I")}
            )
        )

    def test_missing_symbol_is_specific(self):
        diag = "MTest.java:4: error: cannot find symbol\n  symbol: method inc(int)\n"
        self.assertTrue(missing_methods_only(diag, [KEY]))
        for log in [
            "",
            diag.replace("inc", "unrelated"),
            diag + "MTest.java:6: error: package junit does not exist",
            diag + "only showing the first 100 errors",
        ]:
            self.assertFalse(missing_methods_only(log, [KEY]))


class Evidence(unittest.TestCase):
    def proof(
        self,
        asm=ASM,
        message=MESSAGE,
        typ="java.lang.NoSuchMethodError",
        more=None,
        old=None,
        now=None,
    ):
        return api_proof(
            [KEY, *(more or [])],
            {KEY: DESC},
            old or {TEST: "ERROR"},
            now or {TEST: "PASS"},
            {TEST: dict(type=typ, message=message)},
            {"demo.MTest": asm},
        )

    def test_direct_assertion(self):
        self.assertEqual(api_verdict(self.proof(), True), "API_EVIDENCE")

    def test_missing_method_on_wrong_class_or_overload(self):
        for msg in [
            MESSAGE.replace("demo.M", "other.M"),
            MESSAGE.replace("(int)", "(long)"),
        ]:
            self.assertFalse(self.proof(message=msg)["complete"])

    def test_ordinary_error(self):
        self.assertFalse(self.proof(typ="java.io.IOException")["complete"])

    def test_unexecuted_call_or_unused_return(self):
        for asm in [
            ASM.replace("testInc", "someOtherTest"),
            ASM.replace("assertEquals", "log"),
            ASM.replace("(I)I", "(J)I"),
            ASM.replace("5:", "5: pop\n       6:"),
        ]:
            self.assertFalse(self.proof(asm=asm)["complete"])

    def test_incomplete_coverage(self):
        self.assertEqual(
            api_verdict(self.proof(more=["demo.M#other()"]), True), "API_UNVERIFIED"
        )

    def test_skip_or_test_set_drift(self):
        self.assertFalse(self.proof(now={TEST: "SKIP"})["complete"])
        self.assertFalse(self.proof(old={TEST: "ERROR", "another": "PASS"})["complete"])
        self.assertFalse(
            self.proof(
                old={TEST: "ERROR", "other": "SKIP"},
                now={TEST: "PASS", "other": "PASS"},
            )["complete"]
        )

    def test_shared_failure_always_requires_review(self):
        p = self.proof()
        p.update(drift=["one"])
        self.assertEqual(api_verdict(p, False), "API_DRIFT_REVIEW")
        p.update(other_failures=["two"])
        self.assertEqual(api_verdict(p, False), "FOCUS_FAILED")

    def test_no_legacy_or_api_bypass(self):
        ok = dict(status="COMPLETE", counts={"PASS": 1})
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            save(d / "legacy.json", {"first": "PASS"})
            base = {"legacy": ok, "focus": {"status": "TEST_COMPILE_ERROR"}}
            for legacy, api, k, expected in [
                (ok, "CHANGED", "NEW_API", "API_REVIEW"),
                (
                    dict(status="COMPLETE", counts={"FAIL": 1}),
                    "OK",
                    "NEW_API",
                    "LEGACY_CONFLICT",
                ),
                (ok, "OK", "MIXED", "CONTRACT_REVIEW"),
                (ok, "OK", "REPAIR", "BASELINE_NOT_COMPILABLE"),
            ]:
                verdict = judge(d, d, base, legacy, ok, api, {"kind": k}, self.proof())
                self.assertEqual(verdict["status"], expected)
                self.assertFalse(verdict["accepted"])
