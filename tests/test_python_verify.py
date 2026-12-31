"""Python adapter integration tests plus the runner-independent verdict gate."""

import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from importlib.util import find_spec
from io import StringIO
from pathlib import Path

from backportx.cli import main
from backportx.port import diff
from backportx.verification_matrix import evaluate


class MatrixTest(unittest.TestCase):
    def setUp(self):
        self.runs = {}
        for stage in (
            "before",
            "after",
            "target",
            "candidate",
            "rollback",
            "reference",
        ):
            outcome = "PASS" if stage in ("after", "candidate") else "ASSERT:6"
            self.runs[stage] = {
                "focus": {"fix": outcome},
                "control": {"stable": "PASS"},
            }
            if stage not in ("before", "after"):
                self.runs[stage]["legacy"] = {"old": "PASS"}

    def decide(self, **overrides):
        checks = {"api_breaks": [], "uncovered": [], "audit_blockers": []}
        return evaluate(self.runs, **{**checks, **overrides})

    def test_every_stage_contributes_to_acceptance(self):
        self.assertTrue(self.decide()["accepted"])
        baseline = deepcopy(self.runs)
        for stage, suites in baseline.items():
            for group in suites:
                for mutation in (
                    {},
                    {"another": "PASS"},
                    {"fix": "ERROR"},
                    {"fix": "SKIPPED"},
                ):
                    with self.subTest(stage=stage, group=group, mutation=mutation):
                        self.runs = deepcopy(baseline)
                        self.runs[stage][group] = mutation
                        self.assertFalse(self.decide()["accepted"])

    def test_evidence_cannot_be_omitted(self):
        for field in ("api_breaks", "uncovered", "audit_blockers"):
            self.assertFalse(self.decide(**{field: ["gap"]})["accepted"])
        del self.runs["reference"]
        self.assertEqual(self.decide()["status"], "HISTORICAL_AUDIT_REVIEW")

    def test_rollback_and_upstream_must_match_same_assertion(self):
        self.runs["rollback"]["focus"]["fix"] = "PASS"
        self.assertIn(
            "ROLLBACK_MISMATCH", self.decide()["historical_acceptance"]["blockers"]
        )
        self.runs["rollback"]["focus"]["fix"] = "ASSERT:6"
        self.runs["before"]["focus"]["fix"] = "ASSERT:9"
        self.assertFalse(self.decide()["accepted"])

    def test_already_green_and_regression(self):
        for stage in ("target", "rollback", "reference"):
            self.runs[stage]["focus"]["fix"] = "PASS"
        self.assertEqual(self.decide()["status"], "TARGETS_ALREADY_PASS")
        self.runs["candidate"]["legacy"]["old"] = "ASSERT:1"
        self.assertEqual(self.decide()["status"], "LEGACY_CONFLICT")


@unittest.skipUnless(
    all(find_spec(k) for k in ("pytest", "coverage", "griffe")),
    "install the python-verify extra",
)
class PythonVerifyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.config = {
            k: k for k in ("before", "after", "target", "focus", "control", "legacy")
        }
        for key in self.config:
            (self.base / key).mkdir()
        self.original = "def limit(n):\n    return n\n\ndef other():\n    return 42\n"
        self.fix = self.original.replace("return n", "return max(n, 0)")
        for name in ("before", "after", "target"):
            (self.base / name / "sample.py").write_text(
                self.fix if name == "after" else self.original
            )
        self.focus = self.base / "focus/test_numbers.py"
        self.focus.write_text("""import pytest
from sample import limit
@pytest.mark.parametrize("n",[-2,-1])
def test_floor(n):
    assert limit(n) == 0
""")
        for group, n in [("control", 5), ("legacy", 2)]:
            (self.base / group / "test_numbers.py").write_text(
                f"from sample import limit\ndef test_{group}():\n    assert limit({n}) == {n}\n"
            )
        self.wheel = self.base / "sample-1-py3-none-any.whl"
        self.reference(self.original)
        self.patch = self.base / "input.patch"
        self.submit(self.fix)

    def reference(self, source):
        with zipfile.ZipFile(self.wheel, "w") as f:
            f.writestr("sample.py", source)
            f.writestr(
                "sample-1.dist-info/WHEEL",
                "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            )
        self.config.update(
            reference=self.wheel.name,
            reference_sha256=sha256(self.wheel.read_bytes()).hexdigest(),
        )

    def submit(self, source):
        self.patch.write_text(diff({"sample.py": self.original}, {"sample.py": source}))

    def run_cli(self, expected, out="out", trust=True):
        cfg = self.base / "cfg.json"
        cfg.write_text(json.dumps(self.config))
        stream = StringIO()
        with redirect_stdout(stream):
            code = main(
                [
                    "verify",
                    "--language",
                    "python",
                    "--patch",
                    str(self.patch),
                    "--config",
                    str(cfg),
                    "--out",
                    str(self.base / out),
                    "--json",
                ]
                + (["--trust-tests"] if trust else [])
            )
        data = json.loads(stream.getvalue())
        self.assertEqual(data["schema"], "backportx.verify/v1")
        self.assertEqual(code, expected, data)
        self.assertEqual(data["accepted"], code == 0)
        return data

    def binding_fixture(self, extra=False, silent_change=False):
        self.original = """def limit(n):
    value = int(n)
    if n > 0:
        return value
    return value
"""
        self.fix = (
            self.original.replace("value", "amount").rstrip()[: -len("amount")]
            + "max(amount, 0)\n"
        )
        if silent_change:
            self.fix = self.fix.replace("return amount", "return abs(amount)")
        for stage in ("before", "after", "target"):
            (self.base / stage / "sample.py").write_text(
                self.fix if stage == "after" else self.original
            )
        if extra:
            with self.focus.open("a") as f:
                f.write("\ndef test_positive():\n    assert limit(8) == 8\n")
        self.reference(self.original)
        self.submit(self.fix)

    def test_proven_binding_change_with_strict_failure_replay(self):
        self.binding_fixture(extra=True)
        self.run_cli(0)
        proof = json.loads((self.base / "out/attribution.json").read_bytes())
        self.assertTrue(proof["raw_coverage_gaps"])
        self.assertEqual(proof["status"], "LOCAL_BINDING_CONFIRMED")

    def test_consumer_not_in_focus_suite(self):
        self.binding_fixture()
        self.assertIn("CHANGE_NOT_EXERCISED", self.run_cli(3)["blockers"])

    def test_extra_operation_cannot_be_excused_as_a_rename(self):
        self.binding_fixture(extra=True, silent_change=True)
        self.assertIn("CHANGE_NOT_EXERCISED", self.run_cli(3)["blockers"])

    def test_unittest_assertions_and_repeated_subtest_arguments(self):
        import pytest

        if not hasattr(pytest, "Subtests"):
            self.skipTest("pytest 9 native subtests")
        self.focus.write_text("""from unittest import TestCase
from sample import limit
class Limits(TestCase):
    def test_minimum(self):
        for value in (-2, -2, 1):
            with self.subTest(value=value):
                self.assertEqual(limit(value), max(value,0))
""")
        data = self.run_cli(0)
        self.assertEqual(len(set(data["target_fixes"])), 2)

    def test_native_subtest_isolated_coverage(self):
        import pytest

        if not hasattr(pytest, "Subtests"):
            self.skipTest("pytest 9 native subtests")
        self.focus.write_text("""from sample import limit
def test_bounds(subtests):
    for n in (-3,4):
        with subtests.test(n=n):
            assert limit(n) == max(n,0)
""")
        self.assertEqual(len(self.run_cli(0)["target_fixes"]), 1)
        self.submit(
            self.fix.replace(
                "return max(n, 0)", "if n > 0:\n        return n\n    return max(n, 0)"
            )
        )
        self.assertIn("CHANGE_NOT_EXERCISED", self.run_cli(3, "gap")["blockers"])

    def test_production_unittest_assertion_is_not_test_evidence(self):
        self.original = "from unittest import TestCase\ndef limit(n):\n    TestCase().assertGreaterEqual(n,0)\n    return n\n"
        fixed = self.original.replace(
            "TestCase().assertGreaterEqual(n,0)", "n = max(n,0)"
        )
        for stage in ("before", "after", "target"):
            (self.base / stage / "sample.py").write_text(
                fixed if stage == "after" else self.original
            )
        self.reference(self.original)
        self.submit(fixed)
        self.assertIn("before:focus:INCOMPLETE_EXECUTION", self.run_cli(3)["blockers"])

    def test_same_test_and_line_but_different_failure_is_not_a_witness(self):
        (self.base / "before/sample.py").write_text(
            self.original.replace("return n", "return n - 5")
        )
        decision = self.run_cli(3)
        self.assertIn("TARGET_ASSERTIONS_DO_NOT_MATCH", decision["blockers"])
        self.assertFalse(decision["target_fixes"])

    def test_temporary_path_cannot_prove_a_fix(self):
        self.focus.write_text(
            "from sample import limit\ndef test_limit(tmp_path):\n    assert limit(-1) == 0, str(tmp_path)\n"
        )
        result = self.run_cli(3)
        self.assertIn("target:focus:NON_PORTABLE_ASSERTION", result["blockers"])
        self.assertFalse(result["rollback"])

    def test_positive_evidence_and_immutable_inputs(self):
        data = self.run_cli(0)
        self.assertEqual(len(data["target_fixes"]), 2)
        self.assertEqual(data["audit"], "MATCH")
        self.assertEqual(
            data["patch_sha256"], sha256(self.patch.read_bytes()).hexdigest()
        )
        self.assertTrue(data["rollback"])
        self.assertEqual((self.base / "target/sample.py").read_text(), self.original)
        report = Path(data["report"])
        original = report.read_bytes()
        self.assertEqual(json.loads(original)["model_calls"], 0)
        self.run_cli(4)
        self.assertEqual(report.read_bytes(), original)

    def test_no_trust_invalid_paths_or_hash_never_execute(self):
        self.assertIn("--trust-tests", self.run_cli(4, trust=False)["reason"])
        self.run_cli(4, out="target/new")
        self.config["reference_sha256"] = "0" * 64
        self.assertIn("digest", self.run_cli(4)["reason"])

    def test_patch_outside_production(self):
        self.patch.write_bytes(
            self.patch.read_bytes().replace(b"sample.py", b"focus/test_numbers.py")
        )
        self.run_cli(4)

    def test_no_reference_or_different_history(self):
        self.reference(self.original + "# different release\n")
        self.assertIn("HISTORICAL_SOURCES_DIFFER", self.run_cli(3)["blockers"])
        del self.config["reference"], self.config["reference_sha256"]
        self.assertIn("NO_HISTORICAL_REFERENCE", self.run_cli(3, "missing")["blockers"])

    def test_unrelated_edit_and_api_removal(self):
        self.submit(self.fix.replace("42", "43"))
        self.assertIn("CHANGE_NOT_EXERCISED", self.run_cli(3)["blockers"])
        self.submit(self.fix.replace("other()", "replacement()"))
        self.assertIn("API_INCOMPATIBLE", self.run_cli(3, "removed")["blockers"])

    def test_ambiguous_definitions_must_be_unchanged(self):
        from backportx.python_verify import body_changes

        extra = "def get(x): ...\ndef get(x, y): ...\n"
        before = {"x.py": extra + self.original}
        fixed = {"x.py": extra + self.fix}
        self.assertEqual(
            list(body_changes(before, fixed, {"x.py"})), [("x.py", "limit")]
        )
        fixed["x.py"] = fixed["x.py"].replace("x, y", "x, z")
        self.assertEqual(body_changes(before, fixed, {"x.py"}), {})

    def test_incidental_covered_edit_has_no_independent_effect(self):
        # Both functions are called and every modified line is covered.
        # The assertion still passes after restoring only other().
        self.focus.write_text(
            "from sample import limit, other\ndef test_fix():\n    other()\n    assert limit(-1) == 0\n"
        )
        self.submit(self.fix.replace("42", "43"))
        (self.base / "after/sample.py").write_text(self.fix.replace("42", "43"))
        data = self.run_cli(3)
        self.assertIn("CHANGE_NOT_PROVEN", data["blockers"])
        self.assertNotIn("CHANGE_NOT_EXERCISED", data["blockers"])
        self.assertEqual(
            json.loads(Path(data["report"]).read_bytes())["body_replay"][
                "sample.py:other"
            ],
            "UNCONFIRMED",
        )

    def test_production_exception_is_not_a_test_assertion(self):
        self.focus.write_text(
            "from sample import limit\ndef test_fix():\n    1 / 0 if limit(-1) < 0 else 1\n"
        )
        self.assertIn("before:focus:INCOMPLETE_EXECUTION", self.run_cli(3)["blockers"])

    def test_skip_and_empty_collection_do_not_pass(self):
        self.focus.write_text(
            "import pytest\n@pytest.mark.skip\ndef test_skip(): pass\n"
        )
        self.run_cli(4)
        self.focus.write_text("# empty")
        self.run_cli(4, "empty")

    def test_regression_despite_focus_fix(self):
        self.submit(self.fix.replace("max(n, 0)", "0 if n == 2 else max(n, 0)"))
        data = self.run_cli(3)
        self.assertEqual(data["verdict"], "LEGACY_CONFLICT")
        self.assertEqual(len(data["target_fixes"]), 2)
        self.assertEqual(
            data["legacy_regressions"], ["legacy/test_numbers.py::test_legacy"]
        )

    def test_unexecuted_branch_blocks_a_working_fix(self):
        self.submit(
            self.fix.replace(
                "    return max", "    if n == 999:\n        return 42\n    return max"
            )
        )
        data = self.run_cli(3)
        self.assertTrue(data["target_fixes"])
        self.assertIn("CHANGE_NOT_EXERCISED", data["blockers"])
        self.assertIn(
            "candidate:sample.py:3",
            json.loads(Path(data["report"]).read_bytes())["uncovered"],
        )

    def test_multiline_condition_in_a_fresh_interpreter(self):
        change = self.original.replace(
            "    return n",
            "    if (\n        n < 0\n        and n != -99\n    ):\n        return 0\n    return n",
        )
        (self.base / "after/sample.py").write_text(change)
        self.submit(change)
        self.run_cli(0)

    def test_multiline_call_must_measure_actual_argument_lines(self):
        from backportx.python_verify import coverage_gaps

        original = "def f():\n    return str(\n        1\n    )\n"
        sides = {"before": original, "after": original.replace("1", "2")}
        trees = {
            k: {"a.py": sides[key]}
            for k, key in (
                ("before", "before"),
                ("after", "after"),
                ("target", "before"),
                ("candidate", "after"),
            )
        }
        item = {
            "results": {"focus": {"case": "ASSERT:3"}},
            "hits": ["case"],
            "lines": {"a.py": {"2": ["case"]}},
        }
        evidence = {k: item for k in trees}
        self.assertTrue(coverage_gaps(trees, evidence, {"a.py"}))
        item["lines"]["a.py"]["3"] = ["case"]
        self.assertEqual(coverage_gaps(trees, evidence, {"a.py"}), [])
