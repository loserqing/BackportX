import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backportx import java_runtime as runtime


class JavaRuntimeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.test = self.root / "Fixture.java"
        self.test.write_text(
            "class Fixture { void z() { Fixture.class.getDeclaredMethods(); }"
            " void first() {} class Nested { void last() {} } }"
        )
        (self.root / "java").write_bytes(b"launcher")
        self.v = SimpleNamespace(
            root=self.root,
            baseline=self.root / "baseline",
            bin=self.root,
            cfg=dict(focus=[self.test], control=[], legacy=[], production=[]),
            lock={},
            fingerprint=dict,
            test_lock={},
            observations={},
        )
        self.report = dict(
            status="FIX_EVIDENCE",
            candidate="c",
            patch_sha256="p",
            accepted=True,
            compiled=True,
            precision=dict(rollback=True, fixed=["f"]),
            historical_audit=dict(status="MATCH", blockers=[]),
        )
        self.row = {"f": ("id", "FAIL", {"site": "Test.java:5", "message": "x"})}

    def test_method_symbols_sorted_unique_from_fixture_only(self):
        self.assertEqual(runtime.symbols([self.test] * 2), ["first", "last", "z"])
        self.test.write_text("class Test {void check() { Test.class.getMethods(); }}")
        self.assertEqual(runtime.symbols([self.test]), ["check"])

    def test_comments_and_strings_do_not_trigger_archive(self):
        self.test.write_text(
            'class T { /* getMethods() */ String s(){return "getDeclaredMethods()";} }'
        )
        with patch.object(runtime, "command") as command:
            self.assertIsNone(runtime.setup(self.v))
            command.assert_not_called()

    def test_profile_pins_both_inputs_without_application_classpath(self):
        def execute(folder, label, args):
            if label == "dump":
                (folder / "symbols.jsa").write_bytes(b"archive")
            self.assertFalse(any("classpath" in str(a) for a in args))
            return 0, ""

        with patch.object(runtime, "command", side_effect=execute):
            meta = runtime.setup(self.v)
        self.assertEqual(meta["mode"], "CDS")
        self.assertEqual(
            [f.name for f in self.v.cfg["production"]], ["symbols.txt", "symbols.jsa"]
        )
        self.assertIn("-Xshare:on", self.v.replay_vm)

    def test_unsupported_vm_keeps_normal_execution(self):
        with patch.object(runtime, "command", return_value=(1, "unsupported")):
            profile = runtime.setup(self.v)
        self.assertEqual(profile["mode"], "DEFAULT")
        self.assertFalse(self.v.replay_vm or self.v.cfg["production"])
        callback = Mock()
        runtime.cross_check(self.v, {"accepted": False}, profile, callback)
        callback.assert_not_called()

    def test_profile_can_never_rescue_a_blocked_default_verdict(self):
        other = dict(self.report, accepted=False, status="ROLLBACK_REVIEW")
        with patch.object(runtime, "rollback_suite", return_value=self.row):
            runtime.cross_check(
                self.v, self.report, {"mode": "CDS"}, lambda: (other, self.root)
            )
        self.assertFalse(self.report["accepted"])
        self.assertEqual(self.report["status"], "RUNTIME_REVIEW")
        self.assertEqual(
            self.report["historical_audit"]["blockers"], ["default_gate_blocked"]
        )

    def test_same_failure_id_with_different_site_or_message_requires_review(self):
        for key in ("site", "message"):
            row = deepcopy(self.row)
            row["f"][2][key] = "different"
            result = runtime.reconcile(self.report, self.report, self.row, row)
            self.assertEqual(result["status"], "RUNTIME_DRIFT")
            self.assertNotEqual(result["primary_sha256"], result["default_sha256"])

    def test_acceptance_requires_same_patch_candidate_and_targets(self):
        for delta in (
            dict(candidate="other"),
            dict(patch_sha256="other"),
            dict(precision=dict(fixed=["g"])),
        ):
            other = dict(self.report, **delta)
            self.assertNotEqual(
                runtime.reconcile(self.report, other, self.row, self.row)["status"],
                "MATCH",
            )
        self.assertNotEqual(
            runtime.reconcile(self.report, self.report, {}, {})["status"], "MATCH"
        )
        self.assertEqual(
            runtime.reconcile(self.report, self.report, self.row, self.row)["status"],
            "MATCH",
        )
