"""Machine-specific diagnostics cannot manufacture passing evidence."""

import unittest
from pathlib import Path

from backportx.reproducibility import assertion_signature, junit_noise, nonportable


class RenderedFailures(unittest.TestCase):
    def test_java_identity_equality_and_types_survive_rendering(self):
        def rendered(a, b, kind="example.Result"):
            message = (
                f"expected specific instance: example.Result@{a}\nbut was : {kind}@{b}"
            )
            return junit_noise(message, Path("/output"), "example.ResultTest")

        first = rendered("123456", "789abc")
        self.assertEqual(first, rendered("aaa", "bbb"))
        self.assertNotEqual(first, rendered("aaa", "aaa"))
        self.assertNotEqual(first, rendered("aaa", "bbb", "example.Other"))
        self.assertTrue(nonportable({"id": ("uid", "FAIL", {"nonportable": first})}))

    def test_temp_prefix_must_belong_to_the_runner(self):
        root = Path("/output")
        name = "example.AmountTest"

        def render(folder, run, suffix):
            return junit_noise(
                f"Source '{folder}/junit-{run}/AmountTest{run}/{suffix}' missing",
                Path(folder),
                name,
            )

        suffix = "d/" * 400 + "a"
        one = render("/output", 123456789012, suffix)
        self.assertEqual(one, render("/different/context", 234567890123, suffix))
        self.assertNotEqual(one, render("/output", 123456789012, suffix + "b"))
        self.assertIsNone(junit_noise("/other/junit-123456789012/a", root, name))
        self.assertIsNone(junit_noise("purchase@abcdef12 costs 18", root, name))

    def test_pytest_pointer_only_in_rendered_explanation(self):
        root = Path("/runner")

        def signature(addr, result="False"):
            return assertion_signature(
                f"assert {result}\n +  where {result} = <built-in method startswith of str object at 0x{addr}>('abc')",
                root,
            )

        self.assertIsNotNone(signature("1234"))
        self.assertEqual(signature("1234"), signature("abcd"))
        self.assertNotEqual(signature("1234"), signature("1234", "True"))
        self.assertIsNone(assertion_signature("assert <X object at 0x1234>", root))
        self.assertIsNone(assertion_signature("assert '/runner/input.txt'", root))
        self.assertNotEqual(
            assertion_signature("expected 0x1234", root),
            assertion_signature("expected 0x1235", root),
        )


class RollbackEvidence(unittest.TestCase):
    def test_baseline_variation_is_not_accepted_by_matching_one_failure(self):
        from backportx.reproducibility import rollback_comparison

        def failure(site, message):
            return {
                "C#test": (
                    "uid",
                    "FAIL",
                    {"type": "AssertionError", "site": site, "message": message},
                )
            }

        a = failure("T.java:10", "left")
        b = failure("T.java:11", "left")
        c = failure("T.java:10", "right")
        self.assertEqual(rollback_comparison([a, a], [a, a])["status"], "EXACT")
        for old, restored, reason in [
            ([a, b], [a, a], "UNSTABLE_BASELINE"),
            ([a, a], [a, b], "UNSTABLE_ROLLBACK"),
            ([a, a], [c, c], "MISMATCH"),
            ([a], [{}], "INCOMPLETE"),
        ]:
            self.assertEqual(rollback_comparison(old, restored)["status"], reason)
        self.assertEqual(
            rollback_comparison([a], [b])["differences"]["C#test"]["reason"],
            "ASSERTION_SITE",
        )

    def test_helper_erasure_does_not_hide_removed_tests(self):
        from backportx.precision import plan
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            old, new = (Path(tmp) / p / "T.java" for p in ("old", "new"))
            for f in (old, new):
                f.parent.mkdir()
            for prefix, moved in [
                ("private", True),
                ("@Test private", False),
                ("public", False),
            ]:
                src = (
                    "class T { "
                    + prefix
                    + " void check(List<String> arg) { run(arg); } }"
                )
                old.write_text(src)
                new.write_text(src.replace("String", "?"))
                self.assertEqual(bool(plan([old], [new])["removed"]), not moved)
                new.write_text(src.replace("String", "?").replace("run(arg);", ""))
                self.assertTrue(plan([old], [new])["removed"])
