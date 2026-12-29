"""Evidence isolation fixtures independent of the replay corpus."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
from backportx.audit_environment import locate, related
from backportx.behavior import classify, compare, original_suite, compile_deltas
from backportx.model import Snapshot
from backportx.toolchain import call_bindings
from backportx.verify import jdk, command

P = ("id", "PASS", None)
F = ("id", "FAIL", {"type": "AssertionError", "full_message_sha256": "a"})
G = ("id", "FAIL", {"type": "AssertionError", "full_message_sha256": "b"})


class BehaviorTests(unittest.TestCase):
    def test_isolation(self):
        for seq, reason in [
            ((P, P, P, P), "UNCHANGED"),
            ((F, F, F, F), "PREEXISTING_FAILURE"),
            ((P, F, P, F), "ENVIRONMENT_DRIFT"),
            ((P, P, F, F), "DEPENDENCY_REGRESSION"),
            ((P, P, P, F), "MAIN_REGRESSION"),
            ((F, F, F, G), "MAIN_FAILURE_CHANGED"),
            ((P, P, F, P), "MASKED_DEPENDENCY_CHANGE"),
            ((P, P, F, G), "MULTIPLE_LAYERS"),
            ((P, P, P, ("other", "PASS", None)), "IDENTITY_DRIFT"),
            ((P, P, P, ("id", "SKIP", None)), "SKIPPED"),
        ]:
            self.assertEqual(classify(*seq), reason)

    def test_target_only_by_frozen_identity(self):
        case = "p.T#test()[1]"
        rows = {
            k: {case: r}
            for k, r in zip(
                ("reference", "rebuilt", "dependencies", "candidate"), (F, F, F, P)
            )
        }
        self.assertEqual(compare(rows)["counts"], {"MAIN_OTHER_RECOVERY": 1})
        plan = dict(methods={"p.T#test": ["m"]}, targets={"m": True})
        self.assertEqual(compare(rows, plan)["counts"], {"MAIN_TARGET_RECOVERY": 1})
        rows["candidate"] = {}
        with self.assertRaisesRegex(ValueError, "inventory"):
            compare(rows)

    def test_missing_primary_cannot_be_replaced(self):
        self.assertEqual(
            original_suite(None, None, "legacy", [], [], {"baseline": {}})["status"],
            "UNAVAILABLE",
        )

    def test_repeat_paths_and_instability(self):
        v = SimpleNamespace(
            baseline=Path("i/baseline"), root=Path("r"), target_tests={}
        )
        complete = {"legacy": {"status": "COMPLETE"}}
        row = {"t": P}
        with (
            patch("backportx.behavior.suite", return_value=row) as read,
            patch("backportx.behavior.repeated", return_value=row),
        ):
            original_suite(
                v, Path("a"), "legacy", [], None, dict(complete, baseline=complete)
            )
            self.assertEqual(
                [str(c.args[0]) for c in read.call_args_list],
                [
                    "i/baseline",
                    "i/acceptance/original",
                    "r/candidate",
                    "r/acceptance/candidate",
                ],
            )
            read.side_effect = [row, {"t": F}]
            with self.assertRaisesRegex(ValueError, "unstable"):
                original_suite(
                    v, Path("a"), "legacy", [], None, dict(complete, baseline=complete)
                )


class HistoricalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = "package p; public class B {}"
        self.unit = Snapshot({"p/B.java": self.src})
        self.tests = self.root / "src/test/java"
        (self.tests / "p").mkdir(parents=True)

    def test_unique_and_identical_source_and_archive(self):
        main = self.root / "src/main/java/p/B.java"
        main.parent.mkdir(parents=True)
        main.write_text(self.src)
        jar = self.root / "b.jar"
        with ZipFile(jar, "w") as z:
            z.writestr("p/B.class", b"")
        v = SimpleNamespace(cfg=dict(sources=[self.tests], classpath=[jar]))
        self.assertEqual(locate(v, self.unit), (self.root, jar))
        v.cfg["classpath"].append(jar)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            locate(v, self.unit)
        main.write_text(self.src + " ")
        with self.assertRaisesRegex(ValueError, "module"):
            locate(v, self.unit)

    def test_discovery_uses_ast(self):
        real = self.tests / "p/OtherTest.java"
        real.write_text("package p; class OtherTest { void go(){ new B(); } }")
        (self.tests / "p/StringTest.java").write_text(
            'package p; class StringTest { String go(){ /* B */ return "B"; } }'
        )
        (self.tests / "p/ForeignTest.java").write_text(
            "package p; import q.B; class ForeignTest { void go(){ new B(); } }"
        )
        self.assertEqual(related(self.unit, [self.tests], set()), {"p.B": [real]})
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            related(self.unit, [self.tests], {real.resolve()})
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            related(self.unit, [self.tests, self.tests], set())

    def test_diagnostics_are_separate(self):
        (self.root / "control-compile.log").write_text(
            "  symbol: method a(int)\n  symbol: class X"
        )
        (self.root / "focus-compile.log").write_text(
            "  symbol: method a(int)\nerror: no suitable method found for b(int)"
        )
        self.assertEqual(
            compile_deltas(self.root),
            dict(shared=["a"], control_only=["X"], focus_only=["b"]),
        )

    def test_constructor_descriptors(self):
        src = {
            "B.java": "class B { B(int a) {} class C { C(int i){} } static class D { D(long j){} } }"
        }
        info = call_bindings(
            self.root / "compiler", Snapshot(src), "17", [], command, jdk() / "java"
        )
        self.assertCountEqual(info["constructors"].values(), ["(I)V", "(J)V"])
        self.assertFalse(info["methods"])


class AuditGateTests(unittest.TestCase):
    def test_supplemental_evidence_can_only_veto(self):
        from backportx import cli
        from unittest.mock import Mock

        args = SimpleNamespace(
            verify=True,
            isolate_targets=False,
            evidence=None,
            historical_acceptance=True,
            historical_audit=True,
            target_coverage=None,
        )
        old = Snapshot({"A.java": "class A { int n=0; }"})
        new = Snapshot({"A.java": "class A { int n=1; }"})
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(cli, "next_step", return_value=None),
            patch("backportx.acceptance.evaluate", return_value={"accepted": True}),
            patch("backportx.historical_audit.evaluate") as audit,
            patch("backportx.conditions.check"),
        ):
            for accepted, gaps in (
                (True, []),
                (True, ["audit_incomplete"]),
                (False, []),
                (False, ["observed_regression"]),
            ):
                verifier = Mock()
                verifier.evaluate.return_value = dict(status="OLD", accepted=accepted)
                audit.return_value = dict(blockers=gaps)
                result = cli.evaluate_attempt(
                    args,
                    Path(tmp),
                    verifier,
                    None,
                    old,
                    new,
                    dict(
                        api_gaps=[],
                        api_mapping={},
                        prerequisite_edges=[],
                        inferred=[],
                        graph={},
                    ),
                    {},
                    None,
                    {},
                    None,
                    None,
                )
                self.assertEqual(result["accepted"], accepted and not gaps)
                self.assertEqual(
                    result["status"],
                    "HISTORICAL_AUDIT_REVIEW" if accepted and gaps else "OLD",
                )

    def test_unstable_replay_stops_attribution(self):
        from backportx.behavior import repeated

        with patch("backportx.behavior.replay", side_effect=[{"test": F}, {"test": G}]):
            with self.assertRaisesRegex(ValueError, "unstable"):
                repeated(None, Path("trial"), "focus", [], None)

    def test_missing_coverage_does_not_erase_a_known_regression(self):
        from backportx import historical_audit as audit

        class Fake:
            cfg = {}
            libs = []

            def suite(self, root, label, libs):
                d = root / "focus-classes"
                d.mkdir()
                (d / "T.class").write_bytes(b"test")
                return dict(status="COMPLETE")

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(audit, "suite", return_value={"t": P}),
            patch("backportx.acceptance.replay", return_value={"t": P}),
            patch.object(audit, "repeated", side_effect=[{"t": P}, {"t": F}, {"t": F}]),
            patch.object(audit, "coverage", side_effect=ValueError("missing")),
        ):
            v = Fake()
            v.root = Path(tmp)
            data = audit.regression(
                v,
                v.root / "providers",
                {"T": [Path("TTest.java")]},
                [],
                ["deps"],
                None,
                None,
                None,
                [],
            )
            self.assertEqual(data["status"], "INDETERMINATE")
            self.assertEqual(
                data["differences"]["t"]["status"], "DEPENDENCY_REGRESSION"
            )
