"""Exercise the history boundary and counterfactuals without a remote project."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from backportx.ancestry import History
from backportx.migration import main_delta, slice_provider
from backportx.model import Snapshot
from backportx.port import diff
from backportx.precision import next_step, plan
from backportx.toolchain import old_classes
from backportx.witness import isolate, observe, restore_body


class LocalChain(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git("init", "-q")
        self.unit = "src/main/java/p/Widget.java"
        self.parent = "src/main/java/p/Base.java"
        self.target = Snapshot(
            {self.unit: "package p;\nclass Widget extends Base {}\n"}
        )
        self.save(self.unit, self.target.sources[self.unit])
        self.save(self.parent, "package p;\nclass Base {}\n")
        self.old = self.commit()
        self.save(
            self.parent,
            "package p;\nclass Base { static class Choice {} void unrelated(){} }\n",
        )
        self.hit = self.commit()
        self.save("src/main/java/q/Choice.java", "package q;\nclass Choice {}\n")
        self.limit = self.commit()
        self.save("src/main/java/p/Later.java", "package p;\nclass Later {}\n")
        self.commit()

    def test_trace_one_guard_without_neighboring_change(self):
        from backportx.behavior_lineage import project

        def tree(body, extra=""):
            return Snapshot(
                {
                    self.unit: "package p;\nclass Widget {\n int price(int n) {\n"
                    + body
                    + "  return n;\n }\n"
                    + extra
                    + "}\n"
                }
            )

        old = tree("")
        self.save(self.unit, old.sources[self.unit])
        start = self.commit()
        guard = "  if (n < 0) { throw new IllegalArgumentException(); }\n"
        pre = tree(guard, " int adjacent;\n")
        self.save(self.unit, pre.sources[self.unit])
        intro = self.commit()
        self.save(self.parent, "package p;\nclass Base { int x; }\n")
        bound = self.commit()
        post = tree("  if (n <= 0) { throw new IllegalArgumentException(); }\n")
        history = History(self.repo, bound, start, pre, old)
        mid, proof = project(
            history, pre, post, old, "price", "IllegalArgumentException"
        )
        self.assertEqual(mid.id, tree(guard).id)
        self.assertEqual(proof["commit"], intro)
        with self.assertRaises(ValueError):
            project(history, pre, post, old, "price", "UnsupportedOperationException")
        with self.assertRaises(ValueError):
            project(history, pre, pre, old, "price", "IllegalArgumentException")

    def test_entangled_guard_cannot_be_migrated(self):
        from backportx.behavior_lineage import project

        def tree(body):
            return Snapshot(
                {
                    self.unit: "package p;\nclass Widget {\n void put(int x) {\n"
                    + body
                    + " }\n}\n"
                }
            )

        old = tree("")
        self.save(self.unit, old.sources[self.unit])
        start = self.commit()
        pre = tree("  if(x<0) throw new Error();\n  x++;\n")
        self.save(self.unit, pre.sources[self.unit])
        h = History(self.repo, self.commit(), start, pre, old)
        with self.assertRaisesRegex(ValueError, "other changes"):
            project(h, pre, old, old, "put", "Error")

    def save(self, p, s):
        f = self.repo / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(s)

    def git(self, *args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=t@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=self.repo,
            text=True,
            stderr=subprocess.PIPE,
        ).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def history(self):
        return History(self.repo, self.limit, self.old, self.target, self.target)

    def test_compiler_selects_two_pinned_providers_without_sibling_edits(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from backportx.migration import checker, finish
        from backportx.repair_scope import resolve_scope
        from backportx.verify import jdk

        files = [f"src/main/java/p/{n}.java" for n in ("Rates", "Fees")]
        for f in files:
            self.save(f, f"package p;\nclass {Path(f).stem} {{}}\n")
        self.old = self.commit()
        for f in files:
            self.save(
                f,
                f"package p;\nclass {Path(f).stem} {{\n public static int adjust(int x) {{ return x+1; }}\n private void sibling() {{}}\n}}\n",
            )
        self.limit = self.commit()
        h = self.history()
        edit = Snapshot(
            {
                self.unit: "package p; class Widget extends Base { int total(int i) { return Rates.adjust(i)+Fees.adjust(i); } }"
            }
        )
        root = self.repo / "probe"
        folder = root / "history"
        folder.mkdir(parents=True)
        javac = jdk() / "javac"
        old = root / "binary"
        subprocess.run(
            [javac, "-proc:none", "-d", old, self.parent], cwd=self.repo, check=True
        )
        # Compile the exact provider versions from the old revision.
        legacy = []
        for f in files:
            p = root / Path(f).name
            p.write_text(h.read(h.old, f))
            legacy.append(p)
        subprocess.run([javac, "-proc:none", "-d", old, *legacy], check=True)

        def compile_unit(work, label, paths, classes, libs):
            proc = subprocess.run(
                [
                    javac,
                    "-J-Duser.language=en",
                    "-proc:none",
                    "-cp",
                    libs[0],
                    "-d",
                    classes,
                    *paths,
                ],
                capture_output=True,
            )
            (work / (label + ".log")).write_bytes(proc.stderr)
            return proc.returncode

        v = SimpleNamespace(
            root=root,
            compile=compile_unit,
            baseline=root / "baseline",
            target_tests={},
            cfg={"classpath": [old]},
        )
        check = checker(v, folder, h.record)
        original = dict(self.target.sources)
        sources = dict(edit.sources)
        trial = check("projection", sources)
        self.assertFalse(trial["compiled"])
        with patch("backportx.repair_scope.failure_sites", return_value=set()):
            resolve_scope(v, h, edit, trial, sources, original, h.record, check)
        _, revised = finish(folder, h.record, sources, original, edit, check)
        self.assertEqual(set(revised.sources), {self.unit, *files})
        for item in h.record["providers"]:
            self.assertTrue(item["required"])
            self.assertEqual(item["commit"], self.limit)
            self.assertNotIn("sibling", revised.sources[item["path"]])

    def test_reject_changed_helper_after_introduction(self):
        from backportx.repair_scope import static_provider

        for n in (1, 2):
            self.save(
                self.parent,
                "package p;\nclass Base {\n public static int adjust(int x) { return x+"
                + str(n)
                + "; }\n}\n",
            )
            self.limit = self.commit()
        with self.assertRaisesRegex(ValueError, "changed since introduction"):
            static_provider(
                self.history(), self.target, (self.unit, "Base", "adjust"), {}, set()
            )

    def test_range_and_nested_provider(self):
        h = self.history()
        self.assertIsNone(h.locate(self.target, self.unit, "Later"))
        path, owner = h.locate(self.target, self.unit, "Choice")
        self.assertEqual(owner, "p.Base$Choice")
        rev, a, b = h.introduction(path, owner)
        self.assertEqual(rev, self.hit)
        text, skipped = slice_provider(path, owner, a, b, a, self.target)
        self.assertNotIn("unrelated", text)
        self.assertIn("class Choice", text)
        self.assertIn("p.Base#unrelated()", skipped)

    def test_snapshot_drift(self):
        with self.assertRaisesRegex(ValueError, "mismatch"):
            History(
                self.repo,
                self.limit,
                self.old,
                self.target,
                Snapshot({self.unit: "class Widget {}"}),
            )

    def test_ambiguous(self):
        self.save("src/main/java/p/Choice.java", "package p;\nclass Choice {}")
        self.limit = self.commit()
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.history().locate(self.target, self.unit, "Choice")

    def test_reintroduction_is_ambiguous(self):
        self.save(self.parent, "package p;\nclass Base {}")
        self.commit()
        self.save(self.parent, "package p;\nclass Base { static class Choice {} }")
        self.limit = self.commit()
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.history().introduction(self.parent, "p.Base$Choice")

    def test_visibility_requires_same_behavior(self):
        self.save(
            self.parent, "package p;\nclass Base { protected int read(){return 1;} }"
        )
        self.old = self.commit()
        self.save(
            self.parent, "package p;\nclass Base { public int read(){return 2;} }"
        )
        self.limit = self.commit()
        with self.assertRaisesRegex(ValueError, "visibility"):
            self.history().exposure(self.parent, "p.Base", "read")

    def test_additions_apply_and_do_not_shadow(self):
        patch = diff(
            self.target.sources,
            {**self.target.sources, "p/Flag.java": "package p;\nclass Flag {}"},
        )
        subprocess.run(
            ["git", "apply", "-"],
            input=patch,
            text=True,
            cwd=self.repo,
            check=True,
            capture_output=True,
        )
        self.assertTrue((self.repo / "p/Flag.java").exists())
        (self.repo / "p/Flag.class").write_bytes(b"existing")
        with self.assertRaisesRegex(ValueError, "shadows"):
            old_classes([self.repo], ["p.Flag"], additions=["p.Flag"])
        with self.assertRaisesRegex(ValueError, "missing original"):
            old_classes([self.repo], ["p.Absent"])


class Counterfactuals(unittest.TestCase):
    def test_only_target_body_restored(self):
        old = Snapshot(
            {"Foo.java": 'class Foo { @SuppressWarnings("x") int n(){return 1;} }'}
        )
        new = Snapshot(
            {"Foo.java": "class Foo { int n(){return 2;} int other(){return 9;} }"}
        )
        restored = restore_body(old, new, "Foo#n()")
        self.assertIn("return 1;", restored.sources["Foo.java"])
        self.assertIn("return 9;", restored.sources["Foo.java"])

    def test_conflict_does_not_erase_old_logic(self):
        a, b, c = [
            Snapshot({"X.java": "class X { Y get(){" + body + "} }"})
            for body in (
                "return new Y();",
                "return new Z();",
                "recordCall();return new Y();",
            )
        ]
        with self.assertRaisesRegex(ValueError, "conflict"):
            main_delta(a, b, c)

    def test_isolated_targets_are_frozen(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = [Path(tmp) / x for x in ("Old.java", "New.java")]
            source = "class Demo { @BeforeEach void init(){} @Test void other(){} @Test void it(){assertTrue(flag());} }"
            a.write_text(source.replace("assertTrue", "assertFalse"))
            b.write_text(source)
            spec = plan([a], [b])
            self.assertEqual(
                spec["intent"]["Demo#it()"]["after"], ["assertTrue(flag())"]
            )
            view = isolate(spec, [b]).sources["0/New.java"]
            self.assertIn("init()", view)
            self.assertNotIn("other()", view)
            b.write_text(a.read_text())
            with self.assertRaisesRegex(ValueError, "changed"):
                isolate(spec, [b])

    def test_runtime_and_assertion_distinct(self):
        spec = dict(targets={"A#test()": "added"}, methods={"A#test": ["A#test()"]})

        def rows(s):
            return {"A#test()": ("id", s, None)}

        for state, label in (
            ("PASS", "NO_TARGET_DELTA"),
            ("FAIL", "TARGET_ASSERTION_DELTA"),
            ("ERROR", "TARGET_RUNTIME_DELTA"),
            ("SKIP", "INCOMPLETE_TARGET"),
        ):
            self.assertEqual(
                observe(spec, rows("PASS"), rows(state), rows("PASS"))["status"], label
            )
        self.assertEqual(
            observe(spec, rows("PASS"), rows("ERROR"), rows("FAIL"))["status"],
            "UNSTABLE_REPLAY",
        )

    def test_dont_reroute_resolved_gap(self):
        report = dict(
            status="FOCUS_UNVERIFIED",
            readiness={"blockers": ["MISSING_SIGNATURE_TYPE"]},
        )
        self.assertEqual(next_step(report), "RESOLVE_PREREQUISITES")
        report["history"] = {"status": "FILE_MINIMAL"}
        self.assertEqual(next_step(report), "RESTORE_TESTS")


class Minimality(unittest.TestCase):
    def test_removal_rechecks_earlier_files(self):
        from backportx.migration import minimize

        record = {
            "providers": [dict(path=p, owner=p, consumer="App") for p in ("A", "B")]
        }
        sources = {"A": "source", "B": "source", "App": "source"}
        original = sources.copy()

        def check(label, files):
            return dict(
                label=label, compiled="A" in files, missing=[("App", "A")], arity=[]
            )

        minimize(record, sources, original, check)
        self.assertEqual(sources, {"A": "source", "App": "source"})
        self.assertNotIn("B", original)
        self.assertEqual(record["providers"][0]["withdrawal"], "without-2")

    def test_unrelated_failure_cannot_prove_dependency(self):
        from backportx.migration import minimize

        record = {"providers": [dict(path="A", owner="A", consumer="App")]}

        def check(label, files):
            return dict(
                label=label, compiled=False, missing=[("App", "Other")], arity=[]
            )

        with self.assertRaisesRegex(ValueError, "necessity unconfirmed"):
            minimize(record, {"App": "x", "A": "y"}, {}, check)
