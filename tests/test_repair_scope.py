from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backportx.repair_scope import guard_effect, missing_methods, repeated_focus
from backportx.rescope import retry
from backportx.verify import save


class ScopeTests(TestCase):
    def setUp(self):
        self.before = {
            "one": ("id", "ERROR", {"type": "E"}),
            "old": ("old", "PASS", None),
        }
        self.after = {**self.before, "one": ("id", "PASS", None)}

    def test_guard_only_fixes_matching_error(self):
        self.assertEqual(
            guard_effect(self.before, self.before, self.after, ["one"]), "REQUIRED"
        )
        self.assertEqual(
            guard_effect(self.before, self.after, self.after, ["one"]), "REDUNDANT"
        )

    def test_guard_rejects_drift(self):
        for change in [
            {"one": ("other", "PASS", None)},
            {"one": ("id", "FAIL", {})},
            {"old": ("old", "ERROR", {})},
            {"old": ("old", "SKIP", None)},
        ]:
            with self.assertRaises(ValueError):
                guard_effect(
                    self.before, self.before, {**self.after, **change}, ["one"]
                )
        with self.assertRaises(ValueError):
            guard_effect(self.before, self.before, self.after, ["unrelated"])

    def test_duplicate_diagnostics_and_mixed_errors(self):
        method = ("A.java", "B", "call")
        self.assertEqual(missing_methods(dict(methods=[method, method])), [method])
        for trial in [
            {},
            dict(methods=[method], missing=["Type"]),
            dict(methods=[method], arity=["wrong"]),
        ]:
            with self.assertRaises(ValueError):
                missing_methods(trial)

    def test_unstable_probe_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            classes = root / "variant/classes"
            classes.mkdir(parents=True)
            (classes / "C.class").write_bytes(b"unchanged")
            v = SimpleNamespace(
                baseline=root, libs=[], suite=Mock(return_value={"status": "COMPLETE"})
            )
            with (
                patch(
                    "backportx.repair_scope.suite",
                    side_effect=[self.before, self.after],
                ),
                self.assertRaisesRegex(ValueError, "unstable"),
            ):
                repeated_focus(v, root, "variant")

    def test_visibility_is_local_even_with_model_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "initial"
            (root / "acceptance").mkdir(parents=True)
            save(root / "acceptance/frozen.json", {})
            planner = Mock(model="demo")
            report = dict(
                candidate="x",
                accepted=False,
                status="FOCUS_UNVERIFIED",
                contract={},
                history={"providers": [dict(path="Foo.java", visibility="read")]},
                historical_acceptance=dict(
                    status="INCOMPLETE",
                    frozen_sha256="a",
                    blockers=["prerequisite_review"],
                    conflicts=[],
                    comparison=dict(pending=[]),
                ),
            )
            with patch(
                "backportx.rescope.regenerate", side_effect=ValueError("unsupported")
            ) as generate:
                _, trace = retry(
                    report,
                    SimpleNamespace(root=root),
                    None,
                    None,
                    None,
                    None,
                    None,
                    {},
                    None,
                    planner,
                )
            planner.request.assert_not_called()
            self.assertIsNone(generate.call_args.args[-1])
            self.assertEqual(trace["planner"]["status"], "NOT_ROUTED")
