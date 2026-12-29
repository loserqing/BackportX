"""Selection must not confuse a cleaner diagnostic with a verified fix."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from backportx import composition as c
from backportx.model import Snapshot
from backportx.verify import save, sha


class Composition(TestCase):
    def setUp(self):
        self.source = dict(
            provider_tests=dict(tests=["ProviderTest.java"]),
            lifecycle=dict(
                status="REPLAYED_FOR_REVIEW",
                scope=dict(outside=[], unverified_readers=[]),
                feedback=dict(status="NO_OBSERVED_CONFLICT"),
                source_id="state",
            ),
        )
        self.report = dict(
            accepted=True,
            historical_acceptance=dict(accepted=True),
            historical_audit=dict(status="MATCH", blockers=[]),
            overloads=dict(status="STABLE"),
            provider_tests=dict(
                status="MATCH",
                tests=["ProviderTest.java", "MoreTest.java"],
                baseline=dict(counts={"PASS": 2}),
                candidate=dict(counts={"PASS": 2}),
            ),
        )
        self.rows = {
            k: dict(stable=True, counts={"PASS": 2}) for k in ("focus", "control")
        }

    def test_green_tests_cannot_override_contract_conflict(self):
        life = self.source["lifecycle"]
        life["feedback"] = dict(
            status="HISTORICAL_NULL_CONFLICT", remaining={}, source_id="revised"
        )
        self.assertEqual(c.choose(life)["source_id"], "revised")
        self.assertIn(
            "historical_null_conflict", c.blockers(self.source, self.report, self.rows)
        )

    def test_unmeasured_feedback_does_not_fall_back_to_first(self):
        life = self.source["lifecycle"]
        life["feedback"] = dict(status="REGRESSION", source_id="bad")
        with self.assertRaises(ValueError):
            c.choose(life)
        life["feedback"].update(
            status="CONFLICT_RESOLVED_FOR_REVIEW", remaining={"failed": True}
        )
        with self.assertRaises(ValueError):
            c.choose(life)

    def test_gate_vetoes_and_control_inventory(self):
        self.assertEqual(c.blockers(self.source, self.report, self.rows), [])
        for key, update in (
            ("historical_acceptance", {"accepted": False}),
            ("provider_tests", {"tests": ["MoreTest.java"]}),
            ("historical_audit", {"blockers": ["missing"]}),
            ("overloads", {"status": "UNAVAILABLE"}),
        ):
            result = deepcopy(self.report)
            result[key].update(update)
            self.assertTrue(c.blockers(self.source, result, self.rows))
        for label in self.rows:
            changed = deepcopy(self.rows)
            changed[label]["counts"]["ERROR"] = 1
            self.assertIn(
                label + "_incomplete", c.blockers(self.source, self.report, changed)
            )
        self.source["lifecycle"]["scope"]["outside"] = ["Child#write()"]
        self.assertIn("outside", c.blockers(self.source, self.report, self.rows))

    def test_frozen_test_support_cannot_replace_a_test_or_drift(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "composed"
            folder.mkdir()
            test = root / "Case.java"
            test.write_text("package pkg; class Case {}")
            helper = root / "focus/overlay/pkg/Helper.java"
            helper.parent.mkdir(parents=True)
            old = "package pkg; class Helper {}"
            src = "package pkg; class Helper {static int value(){return 1;}}"
            helper.write_text(src)
            prior = Snapshot({"pkg/Helper.java": old})
            after = Snapshot({"pkg/Helper.java": src})
            plan = ({"pkg/Case.java": test.read_text()}, prior, after, {})
            manifest = root / "frozen.json"
            save(
                manifest,
                dict(
                    suites=dict(
                        focus=dict(
                            methods=dict(
                                original=prior.id,
                                overlay={"overlay/pkg/Helper.java": sha(helper)},
                                members=["pkg.Helper#value()"],
                            )
                        )
                    )
                ),
            )
            original = {}
            v = SimpleNamespace(
                root=folder,
                fixture_manifest=manifest,
                fixture_stamp=sha(manifest),
                cfg=dict(control=[], focus=[test]),
                native_helpers=original,
                diagnostic_helpers=dict(focus=({helper: sha(helper)}, plan)),
            )
            h = SimpleNamespace(
                roots={"src/main/java/"}, old="old", read=lambda *args: old
            )
            info = c.fixtures(v, h)
            self.assertEqual(info["files"], ["src/test/java/pkg/Helper.java"])
            self.assertEqual(original, {})
            self.assertNotIn("Case.java", (folder / "test-support.patch").read_text())
            test.write_text("package pkg; class Case { int changed; }")
            with self.assertRaisesRegex(ValueError, "test input drift"):
                c.fixtures(v, h)
            test.write_text(plan[0]["pkg/Case.java"])
            helper.write_text(old)
            with self.assertRaisesRegex(ValueError, "overlay drift"):
                c.fixtures(v, h)

    def test_provider_baseline_errors_veto_a_matching_candidate(self):
        for side in ("baseline", "candidate"):
            self.report["provider_tests"][side]["counts"]["ERROR"] = 1
        self.assertIn(
            "provider_not_green", c.blockers(self.source, self.report, self.rows)
        )

    def test_external_method_source_only_from_unique_trusted_file(self):
        from backportx.readiness import method_sources

        with TemporaryDirectory() as t:
            root = Path(t).resolve()
            roots = [root / "one", root / "two"]
            unit = "package fixtures; class Inputs {static int[] data(){return new int[0];}}"
            prior = roots[0] / "fixtures/Inputs.java"
            prior.parent.mkdir(parents=True)
            prior.write_text(unit)
            code = """import org.junit.jupiter.params.provider.MethodSource;
            class Test {
                @MethodSource(value = {"fixtures.Inputs#data", "local"})
                void t(int a){}
            }"""
            self.assertEqual(method_sources(code, roots), {prior})
            self.assertFalse(
                method_sources(
                    code.replace("org.junit.jupiter.params.provider", "other"), roots
                )
            )
            self.assertFalse(
                method_sources(code.replace("@MethodSource", "// @MethodSource"), roots)
            )
            duplicate = roots[1] / "fixtures/Inputs.java"
            duplicate.parent.mkdir(parents=True)
            duplicate.write_text(unit)
            self.assertFalse(method_sources(code, roots))
            duplicate.unlink()
            duplicate.symlink_to(prior)
            self.assertFalse(method_sources(code, [roots[1]]))

    def test_parameterized_factory_runs_without_becoming_a_selector(self):
        from backportx.readiness import restore

        with TemporaryDirectory() as t:
            root = Path(t).resolve()
            test = root / "Case.java"
            test.write_text(
                'class Case { @org.junit.jupiter.params.provider.MethodSource("inputs.Data#values") void test(){} }'
            )
            helper = root / "inputs/Data.java"
            helper.parent.mkdir()
            helper.write_text("package inputs; class Data {}")
            files = [test]
            extras, _ = restore(root / "work", [root], files, ["Case"])
            self.assertEqual(extras, [helper])
            self.assertEqual(files, [test])
