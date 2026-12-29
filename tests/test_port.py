import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from backportx.assistant import DeepSeek
from backportx.model import Snapshot
from backportx.port import generate, body_only
from backportx.verify import jdk


def unit(body, cls="X", imports=""):
    return {
        cls + ".java": "package demo;\n"
        + imports
        + "class "
        + cls
        + " {\n"
        + body
        + "\n}\n"
    }


A = unit("int f(){return 0;}")
B = unit("int f(){return 1;}")
C = unit("int f(){return 2;}")


class PortTests(unittest.TestCase):
    def test_preserves_target(self):
        old = unit("int f(){return 0;}\nlong extra(){return 4;}")
        self.assertIn("long extra()", generate(A, B, old)[1].sources["X.java"])

    def test_move(self):
        self.assertEqual(
            generate(A, B, {"old/X.java": A["X.java"]})[2]["moves"],
            {"X.java": "old/X.java"},
        )

    def test_rename(self):
        old = unit("int f(){return 0;}", "Y")
        self.assertEqual(
            generate(A, B, old)[1].sources, unit("int f(){return 1;}", "Y")
        )

    def test_ambiguous(self):
        old = {**unit("int f(){return 0;}", "Y"), **unit("int f(){return 0;}", "Z")}
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            generate(A, B, old)

    def test_no_overwrite(self):
        with self.assertRaisesRegex(ValueError, "conflicting bodies"):
            generate(A, B, C)

    def test_optional_model(self):
        def reply(data):
            self.assertIn("demo.X", data["target_types"])
            self.assertEqual(list(data["conflicts"]), ["m0"])
            return {"m0": "{ return 3; }"}

        self.assertEqual(
            generate(A, B, C, reply)[2]["routes"]["demo.X#f()"], "model-body"
        )

    def test_reject_noop(self):
        with self.assertRaisesRegex(ValueError, "unchanged"):
            generate(A, B, C, lambda x: {"m0": "{return 2;}"})

    def test_reject_unplanned_edits(self):
        with self.assertRaises(ValueError):
            generate(A, B, C, lambda x: {"m0": "{return 1;}", "m1": "{}"})
        with self.assertRaises(ValueError):
            body_only("{} int unexpected(){return 1;}")

    def test_no_request_for_clean_target(self):
        generate(A, B, A, lambda data: self.fail("unexpected model request"))

    def test_model_is_opt_in(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(ValueError, "API_KEY"):
                DeepSeek()

    def test_public_deletion(self):
        old = unit("public int f(){return 0;}")
        with self.assertRaisesRegex(ValueError, "removal"):
            generate(old, unit(""), old)

    def test_import_from_existing_upstream(self):
        a = unit("int f(){return 0;}", imports="import java.util.ArrayList;\n")
        b = unit(
            "int f(){return new ArrayList<>().size();}",
            imports="import java.util.ArrayList;\n",
        )
        self.assertIn(
            "import java.util.ArrayList;", generate(a, b, A)[1].sources["X.java"]
        )

    def test_import_collision(self):
        b = unit(
            "int f(){return new ArrayList<>().size();}",
            imports="import java.util.ArrayList;\n",
        )
        with self.assertRaisesRegex(ValueError, "collision"):
            generate(
                A, b, unit("int f(){return 0;}", imports="import other.ArrayList;\n")
            )

    def test_nested_private(self):
        b = unit(
            "int f(){return new Nested().value();}\nprivate static class Nested { int value(){return 5;} }"
        )
        self.assertIn(
            "private static class Nested", generate(A, b, A)[1].sources["X.java"]
        )

    def test_missing_overload(self):
        extra = "\nstatic int size(CharSequence x){return x.length();}"
        a = unit("int f(CharSequence x){return 0;}" + extra)
        b = unit("int f(CharSequence x){return size(x);}" + extra)
        old = unit("int f(CharSequence x){return 0;}")
        self.assertEqual(
            generate(a, b, old)[2]["inferred"], ["demo.X#size(CharSequence)"]
        )

    def test_prerequisite_chain(self):
        def pair(cls, body):
            return cls, Snapshot(unit("", cls)), Snapshot(unit(body, cls))

        y = pair("Y", "static int value(){return Z.value();}")
        z = pair("Z", "static int value(){return 42;}")
        old = {**A, **y[1].sources, **z[1].sources}
        result = generate(A, unit("int f(){return Y.value();}"), old, catalog=[y, z])
        self.assertEqual(result[2]["graph"]["order"], ["Z", "Y", "@patch"])

    def test_cycle(self):
        empty = Snapshot(unit("", "Y"))
        old = {**A, **empty.sources, **unit("", "Z")}
        with self.assertRaisesRegex(ValueError, "cyclic"):
            generate(
                A,
                unit("int f(){return Y.v();}"),
                old,
                catalog=[
                    ("Y", empty, Snapshot(unit("static int v(){return Z.v();}", "Y"))),
                    (
                        "Z",
                        Snapshot(unit("", "Z")),
                        Snapshot(unit("static int v(){return Y.v();}", "Z")),
                    ),
                ],
            )

    def test_path_boundary(self):
        with self.assertRaises(ValueError):
            Snapshot({"../X.java": "class X {}"})

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for key, s in [("before", A), ("after", B), ("target", A)]:
                (d / key).mkdir()
                (d / key / "X.java").write_text(s["X.java"])
            args = [
                sys.executable,
                "-m",
                "backportx",
                "port",
                "--before",
                "before",
                "--after",
                "after",
                "--target",
                "target",
                "--out",
                "out",
            ]
            self.assertEqual(
                subprocess.run(
                    [*args, "--verify", "missing"], cwd=d, capture_output=True
                ).returncode,
                4,
            )
            result = subprocess.run(
                args, cwd=d, capture_output=True, text=True, check=True
            )
            self.assertEqual(json.loads(result.stdout)["status"], "REVIEW")
            self.assertEqual((d / "target/X.java").read_text(), A["X.java"])
            self.assertEqual(
                subprocess.run(args, cwd=d, capture_output=True).returncode, 4
            )
            subprocess.run(
                ["git", "apply", d / "out/candidate.patch"],
                cwd=d / "target",
                check=True,
            )
            self.assertEqual((d / "target/X.java").read_text(), B["X.java"])
            subprocess.run(
                [jdk() / "javac", "-proc:none", "X.java"], cwd=d / "target", check=True
            )


class ExtraDeclarations(unittest.TestCase):
    def test_enum_preserve(self):
        a = {"Mode.java": "enum Mode { A, B; }"}
        b = {"Mode.java": "enum Mode { A, C, B; }"}
        c = generate(a, b, a)[1]
        self.assertEqual(c.classes["Mode"]["states"], ["A", "B", "C"])

    def test_enum_reorder(self):
        a = {"Mode.java": "enum Mode { A, B; }"}
        with self.assertRaises(ValueError):
            generate(a, {"Mode.java": "enum Mode { B, A, C; }"}, a)

    def test_literal_field(self):
        field = "\nprivate static final int LIMIT=5;"
        b = unit("int f(){return LIMIT;}" + field)
        old = unit("int f(){return 0;}" + field)
        self.assertIn("demo.X#LIMIT", generate(old, b, A)[2]["inferred"])

    def test_inner_private(self):
        a = unit("private class Y { Y(int n){} }")
        b = unit("private class Y { Y(int n, int m){} }")
        c = generate(a, b, a)[1]
        self.assertIn("demo.X$Y#Y(int,int)", c.members)
