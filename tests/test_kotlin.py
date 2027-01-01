"""Fast Kotlin contract tests. The compiler integration lives in examples/strict."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from backportx import kotlin
from backportx.model import digest
from backportx.precision import resolve
from backportx.testbridge import discover
from backportx.verify import sha, settings
from backportx.model import Snapshot


class KotlinIdentity(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.records = {}

    def fixture(self, file, method="sample case", expr="true"):
        path = self.root / file
        name = "p.RealTests#" + method + "()"
        source = "@Test fun `" + method + "`() { check(" + expr + ") }"
        header = "package p\nclass RealTests {\n"
        path.write_text(header + source + "\n}")
        row = dict(
            start=len(header),
            end=len(header + source),
            digest=digest(source),
            close=len(header + source) + 1,
        )
        self.records[path] = dict(tests={name: row}, sha256=sha(path))
        return path

    def test_no_implicit_compiler(self):
        p = self.fixture("Old.kt")
        with self.assertRaisesRegex(ValueError, "kotlin_compiler"):
            settings(dict(classpath=[p.name], legacy=[p.name]), self.root)

    def test_file_name_does_not_determine_method_or_owner(self):
        old = self.fixture("Original.kt", "empty (list)")
        new = self.fixture("Other.kt", "empty (list)", "false")
        plan = kotlin.extend_plan(self.records, [old], [new])
        k = "p.RealTests#empty (list)()"
        self.assertEqual(plan["targets"], {k: "modified"})
        self.assertEqual(resolve(plan["methods"], k), k)
        self.assertEqual(kotlin.observed([k], {k: "id"}), [])
        for observed in ({k: None}, {"p.RealTests#empty()": "id"}, {}):
            self.assertEqual(kotlin.observed([k], observed), [k])

    def test_reject_missing_or_divergent_history(self):
        old = self.fixture("Old.kt", expr="a")
        pre = self.fixture("Pre.kt", expr="b")
        post = self.fixture("Post.kt", expr="c")
        plan = kotlin.extend_plan(self.records, [pre], [post])
        for legacy in ([], [old]):
            v = SimpleNamespace(
                kotlin_index=self.records,
                cfg=dict(focus=[post], control=[pre], legacy=legacy),
            )
            with self.assertRaises(ValueError):
                kotlin.project(v, plan)

    def test_removal_and_collision_not_silently_dropped(self):
        old = self.fixture("Old.kt")
        post = self.fixture("New.kt", "replacement")
        self.assertTrue(kotlin.extend_plan(self.records, [old], [post])["removed"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            kotlin.declarations(self.records, [old, self.fixture("Duplicate.kt")])
        post.write_text("changed")
        with self.assertRaisesRegex(ValueError, "modified"):
            kotlin.declarations(self.records, [post])

    def test_conventional_discovery(self):
        path = self.fixture("WindowTests.kt")
        snap = Snapshot({"Window.java": "public class Window {}"})
        self.assertEqual(discover(snap, [self.root], set()), [path])
        with self.assertRaisesRegex(ValueError, "overlaps"):
            discover(snap, [self.root], {path})
