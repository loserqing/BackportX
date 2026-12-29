"""Only stable, bound, non-skipped evidence is useful for further review."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from backportx.contract_decision import decide
from backportx.semantic_agent import route
from backportx.proof_completion import rollback_check, suites, complete
from backportx.model import Snapshot
from backportx.verify import sha


class Supplement(TestCase):
    def test_replay_error_is_not_an_assertion(self):
        ok = {"a": ("id", "PASS", None)}
        bad = {"a": ("id", "ERROR", {"full_message_sha256": "f"})}
        self.assertEqual(rollback_check(bad, ok, bad)["status"], "RUNTIME_REPRODUCED")
        self.assertEqual(rollback_check(ok, ok, ok)["status"], "NO_DELTA")
        for other in [
            {},
            {"a": ("wrong", "PASS", None)},
            {"a": ("id", "ERROR", {"full_message_sha256": "g"})},
            {"a": ("id", "SKIP", None)},
        ]:
            with self.assertRaises(ValueError):
                rollback_check(bad, ok, other)
        with self.assertRaises(ValueError):
            rollback_check(bad, bad, bad)

    def test_discovery_stays_in_frozen_package(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "p").mkdir()

            def file(label):
                f = root / "p" / (label + ".java")
                f.write_text("package p;\npublic class " + label + " {}\n")
                return f

            unrelated = file("OldTest")
            historical = file("FacadeTests")
            v = SimpleNamespace(
                cfg=dict(sources=[root], focus=[], legacy=[unrelated], control=[]),
                lock={str(historical): sha(historical)},
            )
            src = Snapshot({"p/Logic.java": "package p;\nclass Logic {}\n"})
            self.assertEqual(suites(v, src), {"p.Logic": [historical]})
            file("NewTest")
            with self.assertRaises(ValueError):
                suites(v, src)

    def test_skip_existing_pass_and_unsupported(self):
        for report in [
            dict(accepted=True, contract_decision={"action": "KEEP_VERDICT"}),
            dict(accepted=False),
        ]:
            before = report.copy()
            complete(None, None, report, None, None, None)
            self.assertEqual(report, before)

    def test_completed_trials_do_not_reopen_editing(self):
        decision = decide(
            dict(
                status="HISTORICAL_REVIEW",
                accepted=False,
                historical_acceptance=dict(
                    unsupported={"m": "NOT_EXERCISED"},
                    blockers=["full_rollback_unverified"],
                ),
            ),
            {},
        )
        decision["facts"]["supplemental"] = dict(
            coverage="MEASURED",
            uncovered_after=0,
            execution_only=1,
            rollback="RUNTIME_REPRODUCED",
        )
        for count in (0, 1):
            decision["facts"]["supplemental"]["uncovered_after"] = count
            report = dict(
                status="HISTORICAL_REVIEW", accepted=False, contract_decision=decision
            )
            self.assertEqual(
                route({"blockers": []}, {"kind": "REPAIR"}, report), "VERIFY_EVIDENCE"
            )
            self.assertFalse(report["accepted"])

    def test_production_frame_must_match_method_and_source_line(self):
        from backportx.contract_decision import site

        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            snap = Snapshot(
                {"M.java": "class M {\n void run() {}\n void other() {}\n}"}
            )
            (folder / "TEST-a.xml").write_text(
                '<testsuite><testcase classname="T" name="t"><error type="Error">at M.run(M.java:2)\nat T.t(T.java:6)</error></testcase></testsuite>'
            )
            self.assertEqual(
                site(
                    folder, "T#t", xml_root=folder, production=snap.members["M#run()"]
                ),
                (6, "Error"),
            )
            with self.assertRaises(ValueError):
                site(
                    folder, "T#t", xml_root=folder, production=snap.members["M#other()"]
                )

    def test_supplemental_observations_cannot_override_conflicts(self):
        report = dict(status="LEGACY_CONFLICT", accepted=False)
        decision = decide(report, {"x": {"finding": "EXCEPTION_EXPECTED_BEFORE_PATCH"}})
        report["contract_decision"] = decision
        for extra in (
            dict(execution_only=1),
            dict(rollback="RUNTIME_REPRODUCED"),
            dict(legacy_exception_reproduced=True),
            dict(review="NO_AUTOMATIC_CHANGE"),
        ):
            decision["facts"]["supplemental"] = extra
            self.assertEqual(
                route({"blockers": []}, {"kind": "REPAIR"}, report), "REVIEW_CONTRACT"
            )
            self.assertFalse(report["accepted"])
