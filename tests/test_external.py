"""External submissions are isolated and fail closed at the CLI boundary."""

import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from argparse import Namespace
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from backportx import external
from backportx.cli import main
from backportx.model import Snapshot
from backportx.port import diff


class SubmittedPatch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.path = "src/main/java/A.java"
        self.old = {self.path: "class A { int n() { return 1; } }\n"}
        self.new = {self.path: "class A { int n() { return 2; } }\n"}
        self.target = Snapshot(self.old)
        self.raw = diff(self.old, self.new).encode()
        self.config = self.base / "verification.json"
        self.patch = self.base / "change.patch"
        self.patch.write_bytes(self.raw)
        paths = dict(
            before="before.json",
            after="after.json",
            target="before.json",
            environment="env.json",
            target_coverage="coverage.json",
        )
        self.config.write_text(json.dumps(paths))
        (self.base / "before.json").write_text(json.dumps(self.old))
        (self.base / "after.json").write_text(json.dumps(self.new))

    def run_cli(self, *args):
        stream = io.StringIO()
        with redirect_stdout(stream):
            code = main(
                [
                    "verify",
                    "--patch",
                    str(self.patch),
                    "--config",
                    str(self.config),
                    "--out",
                    str(self.base / "out"),
                    "--json",
                    *args,
                ]
            )
        return code, json.loads(stream.getvalue())

    def test_git_snapshot_and_index_leave_checkout_untouched(self):
        with chdir(self.base):

            def git(*args):
                return subprocess.check_output(
                    [
                        "git",
                        "-c",
                        "user.name=Test",
                        "-c",
                        "user.email=test@example.org",
                        "-c",
                        "commit.gpgsign=false",
                        *args,
                    ]
                )

            git("init", "-q", "--template=")
            source = Path(self.path)
            source.parent.mkdir(parents=True)
            for tree in (self.old, self.new):
                source.write_text(tree[self.path])
                git("add", self.path)
                git("commit", "-qm", "maintenance")
            source.write_text("uncommitted")
            left, right, original = external.snapshots("HEAD", "HEAD^")
            self.assertEqual((left, right, original), (self.old, self.new, self.old))
            raw = git("diff", "HEAD^", "HEAD")
            with patch.dict(
                os.environ,
                {
                    "GIT_DIR": str(self.base / ".git"),
                    "GIT_INDEX_FILE": str(self.base / ".git/index"),
                },
            ):
                applied = external.apply(Snapshot(original), raw)
            self.assertEqual(applied.sources, self.new)
            self.assertEqual(source.read_text(), "uncommitted")
            self.assertEqual(git("diff", "--cached"), b"")

    def test_block_empty_malformed_and_mismatched(self):
        for data in (
            b"",
            b"text",
            self.raw.replace(b"return 1", b"return 3"),
            self.raw.replace(b"A.java", b"B.java"),
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                external.apply(self.target, data)

    def test_refuse_extra_changes_and_member_removal(self):
        for new in (
            dict(self.new, **{"src/test/java/T.java": "class T {}\n"}),
            {self.path: "class A {}\n"},
        ):
            with self.assertRaises(ValueError):
                external.apply(self.target, diff(self.old, new).encode())

    def test_coverage_symlink_preserves_manifest_relative_tools(self):
        folder = self.base / "tool bundle"
        folder.mkdir()
        manifest = folder / "coverage.json"
        manifest.write_text('{"agent":"jacocoagent.jar"}')
        (self.base / "coverage.json").symlink_to(manifest)

        def inspect(parser, supplied):
            self.assertIn(f"--target-coverage={manifest}", supplied)
            return Namespace()

        args = Namespace(
            config=self.config,
            trust_tests=True,
            upstream=None,
            target=None,
            json=True,
            out=self.base / "out",
            patch=self.patch,
        )

        class Parser:
            parse_args = inspect

        params = external.configure(args, Parser())
        self.assertEqual(params.submitted, self.raw)

    def test_ci_pin_blocks_wrong_patch(self):
        code, result = self.run_cli("--trust-tests", "--require-patch-sha256", "0" * 64)
        self.assertEqual(code, 4)
        self.assertIn("CI pin", result["reason"])
        self.assertEqual(result["gate"]["decision"], "HOLD")
        self.assertEqual(
            result["gate"]["patch_sha256"], hashlib.sha256(self.raw).hexdigest()
        )

    def test_cli_trust_is_mandatory(self):
        code, decision = self.run_cli()
        self.assertEqual(code, 4)
        self.assertFalse(decision["accepted"])
        self.assertIn("--trust-tests", decision["reason"])
        self.assertIsNone(decision["report"])
        self.assertFalse((self.base / "out").exists())

    def test_extra_config_key_cannot_enable_repairs(self):
        cfg = json.loads(self.config.read_bytes())
        self.config.write_text(json.dumps(dict(cfg, repair=True)))
        code, decision = self.run_cli("--trust-tests")
        self.assertEqual(code, 4)
        self.assertIn("config paths", decision["reason"])

    def test_blocked_inputs_never_generate_or_replace_result(self):
        with (
            patch("backportx.cli.generate", side_effect=AssertionError),
            patch("backportx.rescope.retry", side_effect=AssertionError),
        ):
            code, decision = self.run_cli("--trust-tests")
            self.assertEqual(code, 4)
            self.assertEqual(decision["schema"], "backportx.verify/v1")
            self.assertEqual(
                decision["patch_sha256"], hashlib.sha256(self.raw).hexdigest()
            )
            self.assertIn("env.json", decision["reason"])
            self.assertEqual(decision["next_step"], "CHECK_REQUIRED_PATH")
            report = Path(decision["report"])
            first = report.read_bytes()
            code, again = self.run_cli("--trust-tests")
            self.assertEqual(code, 4)
            self.assertIsNone(again["report"])
            self.assertEqual(again["next_step"], "CHECK_OUTPUT_PATH")
            self.assertFalse(again["recovery"]["retry_unchanged"])
            self.assertEqual(first, report.read_bytes())

    def test_internal_collision_does_not_suggest_a_new_output(self):
        with patch.object(
            external, "evaluate", side_effect=FileExistsError("busy")
        ) as run:
            code, decision = self.run_cli("--trust-tests")
        run.assert_called_once()
        self.assertEqual(code, 4)
        self.assertFalse(decision["accepted"])
        self.assertEqual(decision["next_step"], "CHECK_WORKSPACE_COLLISION")
        self.assertFalse(decision["recovery"]["retry_unchanged"])
        report = json.loads(Path(decision["report"]).read_bytes())
        self.assertEqual(report["recovery"], decision["recovery"])

    def test_incomplete_audit_is_a_finished_non_pass(self):
        data = dict(
            status="HISTORICAL_AUDIT_REVIEW",
            accepted=False,
            historical_audit=dict(status="REVIEW", blockers=["audit_incomplete"]),
            next_step="REVIEW_HISTORICAL_AUDIT",
        )
        with patch.object(external, "evaluate", return_value=data) as run:
            code, decision = self.run_cli("--trust-tests")
        run.assert_called_once()
        self.assertEqual(code, 3)
        self.assertFalse(decision["accepted"])
        self.assertEqual(decision["next_step"], "REVIEW_HISTORICAL_AUDIT")
        self.assertFalse(decision["recovery"]["retry_unchanged"])
        self.assertEqual(decision["blockers"], ["audit_incomplete"])

    def test_regression_without_paired_test_has_name(self):
        result = external.decision(
            dict(
                status="LEGACY_CONFLICT",
                historical_audit={"regressions": {"legacy": ["A#n"]}},
            ),
            Namespace(),
            None,
        )
        self.assertEqual(result["legacy_regressions"], ["A#n"])
        self.assertIsNone(result["rollback"])
        self.assertFalse(result["accepted"])

    def test_binding_requires_frozen_inputs_binary_and_clean_gates(self):
        empty = hashlib.sha256(b"").hexdigest()
        opts = Namespace(submitted=self.raw)
        for part in ("baseline", "candidate", "acceptance"):
            (self.base / part).mkdir()
        for part in ("baseline", "candidate"):
            (self.base / part / "legacy.json").write_text('{"old":"PASS"}')
        (self.base / "acceptance/frozen.json").write_bytes(b"")
        (self.base / "candidate/overlay.jar").write_bytes(b"")
        (self.base / "candidate.patch").write_bytes(self.raw)
        candidate = Snapshot(self.new)
        report = dict(
            status="FIX_EVIDENCE",
            accepted=True,
            compiled=True,
            artifact=empty,
            applicability={"frozen_sha256": empty},
            candidate=candidate.id,
            patch_sha256=hashlib.sha256(self.raw).hexdigest(),
            model_calls=0,
            historical_acceptance=dict(accepted=True, blockers=[]),
            historical_audit=dict(status="MATCH", blockers=[], regressions={}),
        )

        def verify(**updates):
            external.check_binding(
                opts, self.base, self.target, candidate, dict(report, **updates)
            )

        verify()
        for change in [
            dict(model_calls=1),
            dict(artifact="changed"),
            dict(candidate="other"),
            dict(status="REVIEW"),
            dict(historical_acceptance=dict(accepted=False)),
            dict(historical_audit=dict(status="REVIEW")),
            dict(applicability=dict(frozen_sha256="other")),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify(**change)
        (self.base / "candidate/legacy.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "legacy test"):
            verify()
