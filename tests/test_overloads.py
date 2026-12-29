"""Project-independent regression checks for overload resolution and evidence boundaries."""

import unittest
from pathlib import Path
import tempfile
from backportx.toolchain import call_bindings
from backportx.verify import command, jdk
from backportx.contracts import (
    bindings,
    classify,
    direct_assertion,
    missing_methods_only,
    api_proof,
)
from backportx.model import Snapshot
from backportx.probes import variant, assertion_failures


def sources(text, imports=""):
    return {"X.java": "package demo; " + imports + " public class X {" + text + "}"}


def resolve(src, descriptors):
    before = sources("")
    base = {("public class demo.X", "", "")}
    rows = {
        ("public class demo.X", "public int size(int);", "descriptor: " + d)
        for d in descriptors
    }
    with tempfile.TemporaryDirectory() as tmp:
        actual = call_bindings(
            Path(tmp) / "javac", Snapshot(src), "17", [], command, jdk() / "java"
        )
    return bindings(
        classify(before, src),
        Snapshot(before),
        Snapshot(src),
        base,
        base | rows,
        actual["methods"],
    )


class OverloadMatching(unittest.TestCase):
    def test_nested_generics_arrays_and_varargs(self):
        data = sources("""public int size(java.util.Map<String,java.util.List<Long>> map,int[][] n){return 1;}
        public int size(String... values){return 2;}
        public int size(){return 3;}""")
        resolved = resolve(
            data, ["([Ljava/lang/String;)I", "()I", "(Ljava/util/Map;[[I)I"]
        )
        self.assertEqual(resolved["demo.X#size(String...)"], "([Ljava/lang/String;)I")
        self.assertEqual(
            resolved["demo.X#size(java.util.Map<String,java.util.List<Long>>,int[][])"],
            "(Ljava/util/Map;[[I)I",
        )
        self.assertEqual(resolved["demo.X#size()"], "()I")

    def test_name_collision_with_import(self):
        data = sources(
            "public int size(Date v){return 1;} public int size(java.sql.Date v){return 2;}",
            "import java.util.Date;",
        )
        resolved = resolve(data, ["(Ljava/sql/Date;)I", "(Ljava/util/Date;)I"])
        self.assertEqual(resolved["demo.X#size(Date)"], "(Ljava/util/Date;)I")
        self.assertEqual(resolved["demo.X#size(java.sql.Date)"], "(Ljava/sql/Date;)I")

    def test_missing_or_wrong_descriptor(self):
        data = sources(
            "public int size(int x){return 0;} public int size(long x){return 1;}"
        )
        self.assertFalse(resolve(data, ["(I)I"]))
        self.assertFalse(resolve(data, ["(I)I", "(F)I"]))

    def test_compile_diagnostics(self):
        methods = ["demo.X#size(int)"]
        self.assertTrue(
            missing_methods_only(
                "A.java:3: error: method size in class X cannot be applied to given types;",
                methods,
            )
        )
        self.assertTrue(
            missing_methods_only(
                "A.java:3: error: no suitable method found for size(int)", methods
            )
        )
        self.assertFalse(
            missing_methods_only(
                "A.java:3: error: no suitable method found for other(int)", methods
            )
        )


class ProbeChecks(unittest.TestCase):
    def test_preserves_nested_code_and_other_overloads(self):
        data = sources("""public int size(int n){
            java.util.function.IntSupplier helper=()->{return 3;};
            // 測試
            if(n<0)return 1; return helper.getAsInt()+n;
        }
        public int size(long n){return 20;}""")
        m = Snapshot(data).members["demo.X#size(int)"]
        rewritten = variant(m, "(I)I", data["X.java"])
        self.assertEqual(rewritten.count("^ 1"), 2)
        self.assertIn("()->{return 3;}", rewritten)
        self.assertIn("size(long n){return 20;}", rewritten)
        self.assertNotIn("^ 1", data["X.java"])

    def test_crash_drift_and_skip_are_not_evidence(self):
        original = {"t": "PASS", "other": "PASS"}
        failures = {"t": {"type": "org.opentest4j.AssertionFailedError"}}
        self.assertEqual(
            assertion_failures(original, dict(original, t="FAIL"), failures), {"t"}
        )
        for other in [
            {"t": "FAIL"},
            dict(original, t="ERROR"),
            dict(original, t="FAIL", other="SKIP"),
            dict(original, t="FAIL", other="ERROR"),
        ]:
            self.assertFalse(assertion_failures(original, other, failures))
        self.assertFalse(
            assertion_failures(
                original,
                dict(original, t="FAIL"),
                {"t": {"type": "NullPointerException"}},
            )
        )

    def test_non_terminal_or_message_cannot_pass_fast_path(self):
        for call in [
            "org/junit/jupiter/api/Assertions.assertTrue:(ZLjava/lang/String;)V",
            "custom/Checks.assertIgnored:(Ljava/lang/String;)V",
            "custom/Checks.assertThat:(Ljava/lang/String;)Lcustom/Chain;",
        ]:
            code = (
                "  public void example();\n   1: invokestatic #4 // Method demo/X.label:()Ljava/lang/String;\n   4: invokestatic #5 // Method "
                + call
            )
            self.assertFalse(
                direct_assertion(
                    code, "T#example()", "demo.X#label()", "()Ljava/lang/String;"
                )
            )

    def test_probe_requires_clean_control_and_descriptor(self):
        key = "demo.X#size(int)"
        for desc, stable in [("(J)I", True), ("(I)I", False)]:
            evidence = {
                key: dict(
                    descriptor=desc, control_stable=stable, verified=["T#example"]
                )
            }
            proof = api_proof(
                [key],
                {key: "(I)I"},
                {"T#example": "ERROR"},
                {"T#example": "PASS"},
                {},
                {},
                evidence,
            )
            self.assertFalse(proof["complete"])
