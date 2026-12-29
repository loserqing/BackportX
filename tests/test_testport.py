"""General Java fixtures for historical test projection and acceptance signals."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backportx.effectiveness import (
    classify,
    direct_failures,
    methods,
    test_outcomes as outcomes,
)
from backportx.model import Snapshot, txt
from backportx.precision import plan
from backportx.testport import project, validate, parse, compile_helpers, stage_helpers
from backportx.verify import Verifier, jdk


class Fixtures(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pre = self.file(
            "pre/Checks.java", "class Checks { @Test void unrelated(){} }"
        )
        self.post = self.file(
            "post/Checks.java",
            """import static other.Assert.assertEquals;
class Checks {
 @Test void unrelated(){}
 @Test void target(){assertEquals(42, sample());}
 private int sample(){return new Data().x;}
 private static class Data { int x=42; }
 private void unused(){ throw new Error(); }
}""",
        )
        self.spec = plan([self.pre], [self.post])

    def file(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def project(self, s):
        return project(
            self.spec,
            Snapshot({"Checks.java": s}),
            parse([self.pre]),
            parse([self.post]),
        )

    def test_projection_preserves_fixture_and_transitive_dependencies(self):
        old = "class Checks { @BeforeEach void init(){} @Test void original(){} }"
        s, extras = self.project(old)
        self.assertEqual(extras, ["Checks#sample()", "Checks$Data"])
        for k in ("Checks#init()", "Checks#original()", "Checks#target()"):
            self.assertIn(k, s.members)
        self.assertEqual(
            txt(s.members["Checks#target()"].node),
            txt(parse([self.post]).members["Checks#target()"].node),
        )
        self.assertNotIn("unused", s.sources["Checks.java"])
        self.assertNotIn("unrelated", s.sources["Checks.java"])
        self.assertIn(
            "import static other.Assert.assertEquals;", s.sources["Checks.java"]
        )

    def test_collision_and_shadow(self):
        with self.assertRaisesRegex(ValueError, "divergent"):
            self.project("class Checks { @Test void target(){fail();} }")
        with self.assertRaisesRegex(ValueError, "import collision"):
            self.project("import static prior.Assert.assertEquals; class Checks {}")

    def test_original_method_required_for_replacement(self):
        self.pre.write_text("class Checks { @Test void target(){check(2);} }")
        self.spec = plan([self.pre], [self.post])
        with self.assertRaisesRegex(ValueError, "divergent"):
            self.project("class Checks { @Test void target(){check(4);} }")
        updated, _ = self.project(self.pre.read_text())
        self.assertIn("assertEquals", txt(updated.members["Checks#target()"].node))

    def test_unrelated_test_loss_is_rejected(self):
        old = {"Checks#keep()": ("1", "PASS", None)}
        target = {"Checks#target()": ("2", "PASS", None)}
        self.assertEqual(validate(self.spec, old, target, target), "INVENTORY_DRIFT")
        actual = {**old, **target}
        self.assertEqual(
            validate(self.spec, old, actual, actual), "TARGETS_AND_LEGACY_PASS"
        )
        self.assertEqual(
            validate(
                self.spec, old, {**target, "Checks#keep()": ("1", "FAIL", None)}, actual
            ),
            "LEGACY_DRIFT",
        )

    def test_compiler_follows_import_then_same_package(self):
        a = "src/test/java/support/Box.java"
        b = "src/test/java/support/Value.java"
        files = {
            a: "package support; public class Box { Value v; }",
            b: "package support; class Value {}",
        }
        history = SimpleNamespace(
            roots={"src/main/java/"},
            old="A",
            base="B",
            paths={"A": set(), "B": set(files)},
            read=lambda r, p: files[p],
        )
        f = self.file(
            "client/Client.java",
            "package client; import support.Box; class Client { Box b; }",
        )
        v = Verifier.__new__(Verifier)
        v.bin = jdk()
        v.cfg = {"sources": [], "focus": [f]}
        v.baseline = self.root
        self.file("focus-compile.log", "symbol:   class Box")
        helpers = compile_helpers(v, history, self.root, parse([f]), [self.root])
        self.assertEqual([a, b], helpers)
        self.assertTrue((self.root / "probe-1/classes/client/Client.class").is_file())

    def test_existing_helper_never_overwritten(self):
        rel = "src/test/java/a/Box.java"
        f = self.file("src/Client.java", "package a; class Client { Box b; }")
        self.file("old/a/Box.java", "package a; class Box{}")
        h = SimpleNamespace(
            roots={"src/main/java/"}, old=1, base=2, paths={1: set(), 2: {rel}}
        )
        v = SimpleNamespace(cfg={"sources": [self.root / "old"]})
        self.assertEqual(
            stage_helpers(
                h,
                v,
                self.root / "helpers",
                parse([f]),
                self.file("log", "symbol: class Box"),
            ),
            [],
        )


class Quality(unittest.TestCase):
    def test_overloaded_methods_use_descriptors(self):
        s = Snapshot({"C.java": "class C {void f(int v){} void f(long v){} }"})
        with tempfile.TemporaryDirectory() as d:
            xml = Path(d) / "report.xml"
            xml.write_text(
                '<report><class name="C"><method name="f" desc="(I)V"><counter type="INSTRUCTION" covered="0"/></method><method name="f" desc="(J)V"><counter type="INSTRUCTION" covered="4"/></method></class></report>'
            )
            desc = {"C#f(int)": "(I)V", "C#f(long)": "(J)V"}
            self.assertEqual(
                methods(xml, desc, s, list(desc)),
                {"C#f(int)": "NOT_EXECUTED", "C#f(long)": "EXECUTED"},
            )
            self.assertEqual(methods(xml, {}, s, list(desc)), {})

    def test_coverage_alone_never_proves_repair(self):
        row = dict(status="NO_TARGET_DELTA")
        self.assertEqual(classify(row, "EXECUTED", set()), "EXECUTED_NO_DIFFERENCE")
        self.assertEqual(classify(row, "NOT_EXECUTED", set()), "NOT_EXERCISED")
        self.assertEqual(classify(row, "UNKNOWN", set()), "NO_DELTA_COVERAGE_UNKNOWN")
        self.assertEqual(
            classify(dict(status="TARGET_ASSERTION_DELTA"), "NOT_EXECUTED", {"x"}),
            "EVIDENCE_CONFLICT",
        )

    def test_fixture_failure_does_not_count(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "focus-xml"
            dest.mkdir()
            spec = dict(methods={"A#test": ["A#test()"]}, targets={"A#test()": "added"})
            for caller, kind, expected in [
                ("setup", "AssertionError", False),
                ("test", "Exception", False),
                ("test", "AssertionError", True),
            ]:
                (dest / "TEST-x.xml").write_text(
                    f'<testsuite><testcase classname="A" name="test()"><failure type="java.lang.{kind}">at A.{caller}(A.java:1)</failure></testcase></testsuite>'
                )
                self.assertEqual(bool(direct_failures(Path(d), spec)), expected)

    def test_parameter_cases_keep_separate_evidence(self):
        row = dict(
            status="TARGET_ASSERTION_DELTA",
            outcomes={"a": "FAIL -> PASS", "b": "PASS -> PASS", "c": "ERROR -> PASS"},
        )
        results = outcomes(
            row,
            {"X#f()": dict(assertions=["a"], status="ASSERTION_SENSITIVE")},
            {"c": dict(type="java.lang.NoSuchMethodError", message="'int X.g()'")},
            {"X#g()": "()I"},
        )
        self.assertEqual(
            [r["status"] for r in results.values()],
            ["ASSERTION_SENSITIVE", "NO_OBSERVED_DIFFERENCE", "API_LINK_ONLY"],
        )
