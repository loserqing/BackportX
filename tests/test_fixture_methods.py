"""Real javac selection, transitive projection and rejection of semantic drift."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backportx import fixture_recovery as fixtures
from backportx.fixture_methods import locked_files
from backportx.verify import Verifier, load, sha


class HelperMethods(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = self.root / "old"
        self.up = self.root / "upstream"
        self.out = self.root / "run"
        self.out.mkdir()
        self.test = self.root / "Check.java"
        self.test.write_text(
            "package q; class Check { int check(){return Tools.score(1);} }"
        )
        self.pair(
            "Tools",
            "static int historical(){return 1;}",
            "static int score(int n){return n;}",
        )
        self.history = SimpleNamespace(
            base="b", old="a", paths={"a": set(), "b": set()}, roots={"src/main/java/"}
        )
        self.v = Verifier(
            dict(
                classpath=[],
                agent=None,
                resources=[],
                support=[],
                production=[],
                legacy=[],
                control=[],
                sources=[self.old],
                focus=[self.test],
                release="17",
            ),
            self.out,
        )

    def pair(self, owner, before, extra):
        for folder, body in [(self.old, before), (self.up, before + " " + extra)]:
            p = folder / "q" / (owner + ".java")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("package q; class " + owner + " { " + body + " }")

    def recover(self):
        with patch.object(fixtures, "materialize", return_value=(None, self.up)):
            fixtures.native(self.v, self.history)
        return load(self.out / "fixture-probe/report.json")["suites"]["focus"]

    def test_transitive_overload_and_constant(self):
        self.pair(
            "Tools",
            "static int score(String n){return 0;}",
            """
        static int score(long n){return 999;}
        static int score(int n){return pass(n);}
        static int pass(int n){return Scale.mul(n);}
        """,
        )
        self.pair(
            "Scale",
            "static int old(){return 17;}",
            """
        private static final int FACTOR=7;
        static int mul(int n){return n * FACTOR;}
        static int mul(double n){return 0;}
        """,
        )
        before = {f: sha(f) for f in [*self.old.rglob("*.java"), self.test]}
        row = self.recover()
        self.assertEqual(row["status"], "NATIVE", row)
        self.assertEqual(
            set(row["methods"]["members"]),
            {
                "q.Tools#score(int)",
                "q.Tools#pass(int)",
                "q.Scale#mul(int)",
                "q.Scale#FACTOR",
            },
        )
        self.assertTrue(all(sha(f) == stamp for f, stamp in before.items()))
        overlay = self.v.native_helpers[(self.test,)]
        self.assertEqual(len(overlay), 2)
        with patch("backportx.verify.command", return_value=(0, "")) as cmd:
            self.v.suite(self.out, "focus", [])
            self.assertTrue(set(overlay) <= set(cmd.call_args_list[0].args[2]))
            self.assertEqual(
                [
                    str(x)
                    for x in cmd.call_args_list[1].args[2]
                    if str(x).startswith("--select-class=")
                ],
                ["--select-class=q.Check"],
            )
        next(iter(overlay)).write_text("changed")
        with self.assertRaisesRegex(ValueError, "drift"):
            locked_files(overlay)

    def test_transitive_test_only_type(self):
        self.pair("Tools", "", "static int score(int n){return Units.scale(n);}")
        p = self.up / "q/Units.java"
        p.write_text("package q; class Units { static int scale(int n){return n*3;} }")
        path = "src/test/java/q/Units.java"
        self.history.paths["b"].add(path)
        self.history.read = lambda rev, f: p.read_text()
        row = self.recover()
        self.assertEqual(row["status"], "NATIVE", row)
        self.assertEqual(row["transitive"], [path])

    def test_reject_rebinding_of_old_calls(self):
        self.pair(
            "Tools",
            "static int pass(long x){return 1;} static int existing(){return pass(1);}",
            "static int score(int x){return pass(x);} static int pass(int x){return 2;}",
        )
        row = self.recover()
        self.assertEqual(row["status"], "UNRESOLVED", row)
        self.assertIn("binding drift", row["reason"])
        self.assertFalse(self.v.native_helpers)

    def test_reject_lifecycle(self):
        self.pair(
            "Tools",
            "@interface BeforeAll {}",
            "@BeforeAll static int score(int n){return 2;}",
        )
        self.assertIn("annotation", self.recover()["reason"])
        self.assertFalse(self.v.native_helpers)

    def test_do_not_replace_changed_existing_body(self):
        self.pair(
            "Tools",
            "static int pass(int n){return n;}",
            "static int score(int n){return pass(n);}",
        )
        p = self.up / "q/Tools.java"
        p.write_text(p.read_text().replace("return n;", "return 42;"))
        self.assertIn("divergent", self.recover()["reason"])
        self.assertFalse(self.v.native_helpers)
