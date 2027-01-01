"""The agent can recommend a merge but cannot sign off a verifier result."""

import tempfile
import unittest
from pathlib import Path

from backportx import external, runtime_contract as runtime
from backportx.model import Snapshot


def snapshot(contents):
    return Snapshot({"X.java": "public class X {\n" + contents + "\n}"})


class PrivateChanges(unittest.TestCase):
    def test_exact_upstream_implementation_change(self):
        x = snapshot("private long cache; private int value(int n) { return n; }")
        y = snapshot("private long memo; private int value(long n) { return (int)n; }")
        self.assertEqual(
            external.candidate_snapshot(x, y.sources, x, y).private_removals,
            ["X#cache", "X#value(int)"],
        )

    def test_private_name_alone_is_insufficient(self):
        old = snapshot("private int f(){return 0;}")
        new = snapshot("")
        altered = snapshot("private int f(){return 1;}")
        for pre, post in [(None, None), (old, old), (altered, new)]:
            with self.assertRaises(ValueError):
                external.candidate_snapshot(old, new.sources, pre, post)

    def test_api_package_and_serialization_removals_are_blocked(self):
        new = snapshot("")
        for decl in (
            "public int f;",
            "protected int f;",
            "int f;",
            "private static final long serialVersionUID=1;",
            "private X() {}",
        ):
            old = snapshot(decl)
            with self.subTest(decl=decl), self.assertRaises(ValueError):
                external.candidate_snapshot(old, new.sources, old, new)


class Gate(unittest.TestCase):
    def test_advice_never_overrides_veto(self):
        for blocked in (True, False):
            result = external.gate(
                dict(accepted=False, verdict="MERGE", gate={"decision": "PASS"}),
                "a",
                blocked=blocked,
            )
            self.assertEqual(result["decision"], "HOLD")
            self.assertEqual(result["exit_code"], 4 if blocked else 3)
            self.assertFalse(result["merge_authorized"])

    def test_unsubstantiated_acceptance(self):
        with self.assertRaises(ValueError):
            external.gate(dict(accepted=True, release=False), "a")

    def test_runtime_scope(self):
        err = (
            "id",
            "ERROR",
            dict(
                type="java.lang.IllegalArgumentException", full_message_sha256="a" * 64
            ),
        )
        rows = {"x": err, "y": ("other", "PASS", None)}
        self.assertEqual(runtime.partition(rows, {"x"}), {"x"})
        for targets in ({"y"}, {"x", "y"}, set()):
            with self.assertRaises(ValueError):
                runtime.partition(rows, targets)
        for y in [("other", "SKIP", None), err]:
            with self.assertRaises(ValueError):
                runtime.compare(dict(rows, y=y), rows, {"x"}, projected=True)
        with self.assertRaises(ValueError):
            runtime.partition({"x": ("id", "ERROR", {"type": "Error"})}, {"x"})

    def test_origin(self):
        member = snapshot("int a(){return 0;}").members["X#a()"]
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "focus-xml"
            p.mkdir()

            def site(caller):
                (p / "TEST-x.xml").write_text(
                    '<testsuite><testcase classname="T" name="one()"><error>failure\n at '
                    + caller
                    + "\n at T.one(T.java:1)</error></testcase></testsuite>"
                )
                return runtime.origin(p.parent, {"T#one()"}, member)

            self.assertEqual(site("X.a(X.java:2)"), {"T#one()": 0})
            for x in (
                "Fixture.setup(Fixture.java:1)",
                "X.a(X.java:3)",
                "X.b(X.java:2)",
            ):
                with self.assertRaises(ValueError):
                    site(x)
