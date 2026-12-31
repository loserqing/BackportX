"""Do not infer optionality from one passing candidate or an uncovered branch."""

import unittest
from copy import deepcopy

from backportx.java_attribution import compare
from backportx.python_attribution import plan, projection, validate, measure


class FieldProbe(unittest.TestCase):
    def setUp(self):
        self.before = {
            "test": ("id", "FAIL", {"site": "assert:8", "type": "AssertionError"})
        }
        self.after = {"test": ("id", "PASS", None)}

    def role(self, only, without):
        return compare((self.before, self.after, only, without), ["test"])

    def test_double_contrast(self):
        self.assertEqual(
            self.role(self.before, self.after), "INCIDENTAL_TO_OBSERVED_FIX"
        )
        self.assertEqual(self.role(self.after, self.before), "FIX_WITNESS")
        self.assertEqual(self.role(self.before, self.before), "INTERACTING_CHANGE")
        self.assertEqual(self.role(self.after, self.after), "INCONCLUSIVE")

    def test_evidence_identity_and_diagnostic_stability(self):
        for variant in (
            {},
            {"test": ("another", "PASS", None)},
            {"test": ("id", "ERROR", None)},
            {"test": ("id", "FAIL", {"site": "assert:9", "type": "AssertionError"})},
            {"test": ("id", "FAIL", {"site": "assert:8", "nonportable": True})},
        ):
            self.assertEqual(self.role(variant, self.after), "INCONCLUSIVE")

    def test_different_failure_population(self):
        self.assertEqual(
            compare([self.before, self.after] * 2, ["other"]), "INCONCLUSIVE"
        )
        self.before["test"][2].pop("site")
        self.assertEqual(self.role(self.before, self.after), "INCONCLUSIVE")


OLD = """def cost(items):
    total = sum(items)
    if items:
        return total
    return total
"""
NEW = OLD.replace("total", "amount").replace(
    "    return amount\n    return amount",
    "    return amount\n    return max(amount, 1)",
)


class LocalBinding(unittest.TestCase):
    def test_projection_is_never_the_fix(self):
        control, row = projection(OLD, NEW)
        self.assertEqual(control, OLD.replace("total", "amount"))
        self.assertEqual((row["store"], row["uses"], row["behavior"]), (2, [4], 5))

    def test_mutations_rejected(self):
        for text in (
            NEW.replace("return amount", "return amount+1"),
            NEW.replace("sum(items)", "len(items)"),
            NEW.replace("amount", "items"),
            NEW.replace("return amount", "amount = 0"),
            NEW.replace("return amount", "return total"),
            NEW.replace("return amount", "return locals()"),
            NEW.replace("return amount", "return (lambda: amount)()"),
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                projection(OLD, text)

    def test_debug_format_not_a_pure_rename(self):
        a, b = [
            s.replace("return " + n + "\n", 'return f"{' + n + '=}"\n')
            for s, n in [(OLD, "total"), (NEW, "amount")]
        ]
        with self.assertRaises(ValueError):
            projection(a, b)

    def test_upstream_and_candidate_need_same_residual(self):
        sources = {
            k: {"p.py": v}
            for k, v in dict(
                before=OLD, after=NEW, target=OLD, candidate=NEW.replace("1)", "2)")
            ).items()
        }
        controls, scope = plan(sources, {"p.py"})
        self.assertFalse(controls)
        self.assertEqual(scope["status"], "UNRESOLVED")

    def test_each_use_and_binding_need_real_coverage(self):
        _, row = projection(OLD, NEW)
        parent = dict(
            results={"focus": {"fix": "ASSERT:9", "normal": "PASS"}},
            lines={"p.py": {"2": ["fix", "normal"], "4": ["normal"], "5": ["fix"]}},
        )
        current = deepcopy(parent)
        current["results"]["focus"]["fix"] = "PASS"
        self.assertEqual(validate(row, parent, current, "p.py"), ["fix"])
        for line in ("2", "4", "5"):
            broken = deepcopy(current)
            broken["lines"]["p.py"][line] = []
            with self.assertRaises(ValueError):
                validate(row, parent, broken, "p.py")

    def test_drift_in_extra_control_preserves_raw_gap(self):
        trees = {
            k: {"p.py": v}
            for k, v in dict(before=OLD, after=NEW, target=OLD, candidate=NEW).items()
        }
        controls, scope = plan(trees, {"p.py"})
        parent = dict(
            results={"focus": {"fix": "ASSERT:9", "normal": "PASS"}},
            lines={"p.py": {"2": ["fix"], "4": ["normal"], "5": ["fix"]}},
        )
        current = deepcopy(parent)
        current["results"]["focus"]["fix"] = "PASS"
        gaps, result, _ = measure(
            None,
            trees,
            {"p.py"},
            {"focus": {}},
            {"before": parent, "after": current},
            controls,
            scope,
            lambda *a: current,
            lambda *a: ["after:p.py:4"],
        )
        self.assertEqual(gaps, ["after:p.py:4"])
        self.assertEqual(result["status"], "UNRESOLVED")
