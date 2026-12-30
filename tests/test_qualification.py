"""Independent Java fixture and prerequisite evidence tests."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from backportx import fixture_recovery as fixtures
from backportx import qualification as q
from backportx.model import Snapshot
from backportx.verify import Verifier, save, sha, load


class Qualification(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.v = SimpleNamespace(
            root=root, lock={}, fingerprint=lambda: {}, test_lock={}
        )
        self.path = "p/Support.java"
        self.key = "p.Support#n()"
        source = "package p; class Support { }"
        self.before = Snapshot({self.path: source})
        self.after = Snapshot(
            {self.path: "package p; class Support { static int n(){return 1;} }"}
        )
        plan = dict(
            base="b",
            target="a",
            status="FILE_MINIMAL",
            providers=[
                dict(
                    required=True,
                    path=self.path,
                    consumer="p/A.java",
                    owner="p.Support",
                    commit="c",
                    static_method="n",
                    withdrawal="without-0",
                )
            ],
            trials=[
                dict(label="providers", compiled=True),
                dict(
                    label="without-0",
                    compiled=False,
                    methods=[("p/A.java", "Support", "n")],
                ),
            ],
        )
        self.history = SimpleNamespace(
            base="b", old="a", record=plan, read=lambda rev, path: source
        )
        self.reg = dict(
            status="MATCH",
            counts={"UNCHANGED": 1},
            tests={"p.Support": ["UseTest.java"]},
            coverage={"methods": {self.key: "EXECUTED"}},
        )
        self.audit = dict(
            status="MATCH",
            blockers=[],
            dependencies_only=True,
            environment=dict(status="REBUILT"),
            regression={"providers": self.reg},
        )
        self.report = dict(
            historical_audit=self.audit,
            provider_tests=dict(status="MATCH", tests=["UseTest.java"]),
        )
        p = root / "history/providers/src" / self.path
        p.parent.mkdir(parents=True)
        p.write_text(self.after.sources[self.path])
        save(root / "history/plan.json", plan)
        for name in (
            "history/regression/old",
            "history/regression/new",
            "audit/providers/reference",
            "audit/providers/repeat",
            *(
                f"audit/providers/{x}/{s}"
                for x in ("rebuilt", "dependencies", "candidate")
                for s in ("run", "repeat")
            ),
        ):
            folder = root / name
            folder.mkdir(parents=True)
            label = "legacy" if name.startswith("history") else "focus"
            for suffix, data in (
                ("", {"case": "PASS"}),
                ("-ids", {"case": "id"}),
                ("-errors", {}),
            ):
                save(folder / (label + suffix + ".json"), data)

    def proof(self):
        return q.qualify(self.v, self.report, self.before, self.after, self.history)

    def test_complete_and_clean(self):
        self.assertTrue(self.proof()["qualified"])
        self.audit.update(status="REVIEW", blockers=["control_changed"])
        self.assertEqual(self.proof()["status"], "LOCAL_MATCH")
        self.assertFalse(self.proof()["qualified"])

    def test_unaccounted_class_header_change(self):
        self.after = Snapshot(
            {self.path: "package p; final class Support { static int n(){return 1;} }"}
        )
        (self.v.root / "history/providers/src" / self.path).write_text(
            self.after.sources[self.path]
        )
        self.assertIn("provider_scope_unverified", self.proof()["blockers"])

    def test_same_counts_changed_identity(self):
        save(
            self.v.root / "audit/providers/dependencies/repeat/focus-ids.json",
            {"case": "other"},
        )
        self.assertIn("missing_or_changed_instances", self.proof()["blockers"])

    def test_wrong_missing_symbol(self):
        self.history.record["trials"][1]["methods"] = [("p/A.java", "Support", "other")]
        save(self.v.root / "history/plan.json", self.history.record)
        self.assertIn("withdrawal_unverified", self.proof()["blockers"])

    def test_missing_coverage_and_companion(self):
        self.reg["coverage"]["methods"].clear()
        self.history.record["providers"][0]["companions"] = [
            dict(member=self.key, cases=["case"])
        ]
        self.assertTrue(
            {"changed_method_coverage", "companion_unverified"}
            <= set(self.proof()["blockers"])
        )

    def test_regression_and_source_drift(self):
        self.audit["regressions"] = {"providers": ["case"]}
        self.assertEqual(self.proof()["status"], "REGRESSION")
        (self.v.root / "history/providers/src" / self.path).write_text("class Other {}")
        self.assertIn("provider_scope_unverified", self.proof()["blockers"])


class Fixtures(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Exercise aliased temp paths even on runners where /tmp is not a symlink.
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        self.root = workspace.with_name("alias")
        self.root.symlink_to(workspace, target_is_directory=True)
        self.case = self.root / "UseTest.java"
        self.case.write_text("package p; class UseTest { int n(){return Helper.n();} }")
        self.helper = "src/test/java/p/Helper.java"
        self.history = SimpleNamespace(
            roots={"src/main/java/"},
            base="b",
            old="a",
            paths={"a": set(), "b": {self.helper}},
            git=lambda *args: "",
            read=lambda *args: "package p; class Helper { static int n(){return 2;} }",
        )
        self.v = Verifier(
            dict(
                classpath=[],
                resources=[],
                support=[],
                production=[],
                legacy=[],
                control=[],
                sources=[],
                focus=[self.case],
                release="17",
            ),
            self.root,
        )

    def test_real_javac_native_recovery(self):
        old = sha(self.case)
        fixtures.native(self.v, self.history)
        d = self.root / "fixture-probe"
        self.assertEqual(load(d / "report.json")["suites"]["focus"]["status"], "NATIVE")
        self.assertEqual(sha(self.case), old)
        self.assertEqual(len(self.v.cfg["sources"]), 1)
        self.assertEqual(
            self.v.compile(
                self.root, "clean", [self.case], self.root / "output", [], True
            ),
            0,
        )
        self.assertTrue((self.root / "output/p/Helper.class").exists())

    def test_partial_closure_does_not_mask_another_missing_api(self):
        self.case.write_text(
            "package p; class UseTest { int n(){return Helper.n()+missing();} }"
        )
        fixtures.native(self.v, self.history)
        entry = load(self.root / "fixture-probe/report.json")["suites"]["focus"]
        self.assertEqual(entry["status"], "PARTIAL")
        self.assertEqual(entry["resolved"], ["Helper"])
        self.assertFalse(self.v.cfg["sources"])
        self.assertEqual(
            self.v.suite(self.root, "focus", [])["status"], "TEST_COMPILE_ERROR"
        )
        self.assertEqual(
            fixtures.missing_symbols(self.root / "focus-compile.log"), {"missing"}
        )
        (helper,) = self.v.native_helpers[(self.case,)]
        helper.write_text("package p; class Helper {}")
        with self.assertRaisesRegex(ValueError, "overlay drift"):
            self.v.suite(self.root, "focus", [])

    def test_frozen_replay_is_independent_of_native_helper_selection(self):
        # The upstream dependency exists only in the diagnostic compiler.
        helper = self.root / "Helper.java"
        helper.write_text(self.history.read())
        classes = self.root / "api"
        self.assertEqual(
            self.v.compile(self.root, "fixture", [helper], classes, [], True), 0
        )
        self.v.baseline.mkdir()
        (self.v.baseline / "focus-compile.log").write_text("symbol: class Helper")
        report = {"focus": {"status": "TEST_COMPILE_ERROR"}}
        with (
            patch.object(fixtures, "build", return_value=(self.v, [classes])),
            patch.object(
                fixtures, "repeated", side_effect=ValueError("runtime unavailable")
            ),
        ):
            fixtures.freeze(
                self.v,
                self.history,
                Snapshot({"Helper.java": helper.read_text()}),
                report,
            )
        data = load(self.v.fixture_manifest)
        self.assertEqual(data["mode"], "DIAGNOSTIC_ONLY")
        self.assertEqual(data["suites"]["focus"]["status"], "COMPILED")
        self.assertEqual(data["suites"]["focus"]["reason"], "runtime unavailable")
        self.assertEqual(report["focus"]["status"], "TEST_COMPILE_ERROR")
        self.assertFalse(self.v.libs)

    def test_uncompilable_helper_not_installed(self):
        self.history.read = lambda *args: (
            "package p; class Helper { static int n(){return missing();} }"
        )
        fixtures.native(self.v, self.history)
        self.assertFalse(self.v.native_helpers)
        self.assertFalse(self.v.cfg["sources"])

    def test_common_prerequisite_must_be_unchanged_and_symmetric(self):
        from backportx.test_dependencies import overlays
        from backportx.fixture_methods import index

        def snap(body):
            return Snapshot({"C.java": "class C { " + body + " }"})

        before = snap("static int helper(){return n();} static int n(){return 1;}")
        after = snap(
            "static int helper(){return n();} static int n(){return 1;} int other;"
        )
        tests = Snapshot({"Test.java": "class Test { int run(){return C.helper();} }"})
        refs = index(
            self.v,
            self.root / "bindings",
            Snapshot({**before.sources, **tests.sources}),
            [],
            [],
        )
        old = snap("")
        left, right, members = overlays(
            before, after, old, snap("int other;"), tests, refs, {"helper"}
        )
        self.assertEqual(set(members), {"C#helper()", "C#n()"})
        self.assertNotEqual(left.id, right.id)
        changed = snap("static int helper(){return n();} static int n(){return 2;}")
        with self.assertRaisesRegex(ValueError, "changed by upstream"):
            overlays(before, changed, old, old, tests, refs, {"helper"})
        with self.assertRaises(ValueError):
            overlays(before, after, old, before, tests, refs, {"helper"})

    def test_missing_value_is_not_a_class(self):
        self.case.write_text("package p; class UseTest { int n(){return Helper;} }")
        fixtures.native(self.v, self.history)
        self.assertFalse((self.root / "fixture-probe/focus/helpers").exists())

    def test_production_name_rejected(self):
        self.history.paths["b"].add("src/main/java/p/Helper.java")
        fixtures.native(self.v, self.history)
        self.assertFalse((self.root / "fixture-probe/focus/helpers").exists())

    def test_existing_helper_never_replaced(self):
        self.history.paths["a"].add(self.helper)
        fixtures.native(self.v, self.history)
        self.assertFalse(self.v.cfg["sources"])

    def test_shadowing_rejected(self):
        jar = self.root / "library.jar"
        with ZipFile(jar, "w") as z:
            z.writestr("Helper.class", b"x")
        (self.root / "Helper.class").write_bytes(b"y")
        with self.assertRaisesRegex(ValueError, "shadows"):
            fixtures.independent(self.root, [jar])

    def test_linkage_classified_without_approval(self):
        classes = self.root / "tests"
        classes.mkdir()
        f = classes / "UseTest.class"
        f.write_bytes(b"frozen")
        jar = self.root / "candidate/overlay.jar"
        jar.parent.mkdir()
        with ZipFile(jar, "w") as z:
            z.writestr("A.class", b"x")
        self.v.fixture_manifest = self.root / "manifest"
        save(self.v.fixture_manifest, {})
        self.v.fixture_stamp = sha(self.v.fixture_manifest)
        self.v.lock = self.v.fingerprint()
        self.v.test_lock = {}
        self.v.fixture_runs = {"focus": (classes, {f: sha(f)}, None)}
        report = dict(accepted=False, artifact=sha(jar))
        with patch.object(
            fixtures,
            "repeated",
            return_value={
                "k": ("id", "ERROR", dict(type="java.lang.NoSuchMethodError"))
            },
        ) as mock:
            fixtures.evaluate(self.v, report)
            self.assertEqual(mock.call_args.args[3], [jar.resolve(strict=True)])
        row = report["fixture_diagnostics"]["suites"]["focus"]
        self.assertEqual(row["status"], "NO_BASELINE")
        self.assertEqual(row["candidate"], {"LINKAGE": 1})
        self.assertFalse(report["accepted"])
