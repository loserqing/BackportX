"""The shared verifier must fail closed even when an adapter is wrong."""

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from backportx import external
from backportx.cli import main
from backportx.port import diff


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.original = {"example.txt": "old\n"}
        self.fixed = {"example.txt": "new\n"}
        self.patch = self.root / "change.patch"
        self.patch.write_bytes(diff(self.original, self.fixed).encode())
        self.config = self.root / "verification.json"
        self.config.write_text("{}")
        self.calls = []
        self.report = dict(
            status="FIX_EVIDENCE",
            candidate="candidate-id",
            observations={"focus": {"test": ["FAIL", "PASS"]}},
            accepted=True,
            compiled=True,
            release=False,
            api="OK",
            model_calls=0,
            patch_sha256=hashlib.sha256(self.patch.read_bytes()).hexdigest(),
            precision=dict(rollback=True, fixed=["test"], legacy_regressions=[]),
            historical_acceptance=dict(status="VERIFIED", accepted=True, blockers=[]),
            historical_audit=dict(status="MATCH", blockers=[], regressions={}),
        )

    def configure(self, args, cfg, port):
        args.inputs = {}
        return args

    def prepare(self, submission, out):
        self.calls.append("prepare")

        def measure(candidate, restored):
            self.calls.append((candidate, restored))
            return self.report

        return external.Plan(self.original, measure)

    def submit(self, name, expected):
        out = self.root / name
        stdout = io.StringIO()
        with (
            patch.object(external, "adapters", return_value={"fixture": self}),
            redirect_stdout(stdout),
        ):
            code = main(
                [
                    "verify",
                    "--language",
                    "fixture",
                    "--patch",
                    str(self.patch),
                    "--config",
                    str(self.config),
                    "--out",
                    str(out),
                    "--trust-tests",
                    "--json",
                ]
            )
        data = json.loads(stdout.getvalue())
        self.assertEqual(code, expected, data)
        self.assertEqual(data["accepted"], code == 0)
        self.assertEqual(data["schema"], "backportx.verify/v1")
        report = json.loads((out / "report.json").read_bytes())
        self.assertEqual(report["gate"], data["gate"])
        self.assertEqual(data["gate"]["exit_code"], code)
        self.assertEqual(data["gate"]["decision"], "PASS" if code == 0 else "HOLD")
        self.assertEqual(report["accepted"], data["accepted"])
        self.assertEqual(report["status"], data["verdict"])
        return data

    def test_new_adapter_uses_shared_git_and_decision(self):
        self.submit("ok", 0)
        self.assertEqual(self.calls, ["prepare", (self.fixed, self.original)])
        self.report.update(status="REVIEW", accepted=False)
        self.assertEqual(self.submit("review", 3)["verdict"], "REVIEW")

    def test_missing_observations_cannot_pass(self):
        del self.report["observations"]
        self.assertIn("missing observations", self.submit("empty", 4)["reason"])

    def test_reverse_drift_prevents_execution(self):
        with patch.object(external, "apply_sources", side_effect=[self.fixed, {}]):
            self.assertIn("reverse", self.submit("wrong", 4)["reason"])
        self.assertEqual(self.calls, ["prepare"])

    def test_changed_submission_invalidates_an_apparent_pass(self):
        for path in (self.config, self.patch):
            saved = path.read_bytes()

            def change(*_):
                path.write_bytes(b'{"changed":true}')
                return self.report

            plan = external.Plan(self.original, change)
            with (
                self.subTest(path=path),
                patch.object(self, "prepare", return_value=plan),
            ):
                self.assertIn(
                    "input changed", self.submit(path.name + "-out", 4)["reason"]
                )
            path.write_bytes(saved)

    def test_missing_evidence_cannot_pass(self):
        del self.report["precision"]
        self.assertEqual(self.submit("missing", 4)["verdict"], "BLOCKED")

    def test_adapter_cannot_override_strict_vetoes(self):
        expected = self.report["patch_sha256"]
        for section, field, value in [
            (None, "model_calls", 1),
            (None, "patch_sha256", "changed"),
            (None, "compiled", False),
            (None, "candidate", None),
            (None, "api", "UNKNOWN"),
            (None, "release", True),
            (None, "status", "REVIEW"),
            ("precision", "fixed", []),
            ("precision", "rollback", False),
            ("precision", "legacy_regressions", ["old"]),
            ("precision", "control_regressions", ["control"]),
            ("historical_acceptance", "accepted", False),
            ("historical_acceptance", "status", "INCOMPLETE"),
            ("historical_acceptance", "blockers", ["gap"]),
            ("historical_audit", "status", "REVIEW"),
            ("historical_audit", "blockers", ["gap"]),
            ("historical_audit", "regressions", {"legacy": ["old"]}),
        ]:
            data = self.report[section] if section else self.report
            with (
                self.subTest(section=section, field=field),
                patch.dict(data, {field: value}),
            ):
                with self.assertRaises(ValueError):
                    external.validate(self.report, expected)
