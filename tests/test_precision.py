import tempfile
import unittest
from pathlib import Path
from backportx.precision import compare, plan, resolve, suite
from backportx.model import Snapshot
from backportx.contracts import classify
from backportx.readiness import assess, restore
from backportx.verify import save


def testrow(key, status):
    return (
        key,
        status,
        None if status == "PASS" else dict(type="Exception", message="unchanged"),
    )


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pre = self.root / "pre.java"
        self.post = self.root / "post.java"
        self.pre.write_text("class Suite { @Test void known(){} }")
        self.post.write_text(
            "class Suite { @Test void known(){} @Test void change(){} }"
        )
        self.spec = plan([self.pre], [self.post])
        self.k = "Suite#change()"
        self.x = "Suite#known()"
        self.base = {self.x: testrow("x", "FAIL")}
        self.initial = {**self.base, self.k: testrow("k", "FAIL")}
        self.last = {**self.base, self.k: testrow("k", "PASS")}
        self.legacy = {self.x: testrow("x", "PASS")}

    def result(self, **kw):
        args = dict(
            plan=self.spec,
            old=self.initial,
            new=self.last,
            pre=self.base,
            post=self.base,
            legacy=self.legacy,
            updated=self.legacy,
            paired=self.last,
        )
        return compare(**{**args, **kw})

    def test_existing_identical_failure(self):
        r = self.result()
        self.assertEqual(r["status"], "TARGET_ASSERTIONS_FIXED")
        self.assertEqual(r["unchanged_failures"], [self.x])
        self.assertEqual(r["fixed"], [self.k])
        self.assertNotIn("accepted", r)

    def test_different_signature_is_unresolved(self):
        row = ("x", "FAIL", {"message": "different"})
        self.assertEqual(
            self.result(pre={self.x: row}, post={self.x: row})["status"],
            "TARGET_WITH_UNRESOLVED_FAILURE",
        )

    def test_regression_cannot_be_hidden(self):
        self.assertEqual(
            self.result(updated=self.base)["status"], "TARGET_WITH_CONFLICT"
        )
        self.assertEqual(self.result(pre=self.legacy)["status"], "TARGET_WITH_CONFLICT")

    def test_removed_or_missing_tests(self):
        self.spec["removed"] = ["Suite#lost()"]
        self.assertEqual(self.result()["status"], "INCOMPLETE_TARGET")
        self.spec["removed"] = []
        self.spec["targets"]["Suite#notRun()"] = "added"
        self.assertEqual(self.result()["status"], "INCOMPLETE_TARGET")

    def test_control_before_already_failed(self):
        self.spec["targets"][self.k] = "modified"
        self.assertEqual(
            self.result(pre=self.initial, post=self.initial)["status"],
            "INCOMPLETE_TARGET",
        )

    def test_control_passed_before(self):
        self.spec["targets"][self.k] = "modified"
        self.assertEqual(
            self.result(pre=self.last, post=self.last)["status"],
            "TARGET_ASSERTIONS_FIXED",
        )

    def test_no_observed_change(self):
        self.assertEqual(self.result(old=self.last)["status"], "NO_TARGET_DELTA")

    def test_runtime_not_assertion(self):
        self.initial[self.k] = testrow("k", "ERROR")
        self.assertEqual(self.result()["status"], "TARGET_RUNTIME_RECOVERY")

    def test_diverged(self):
        self.assertEqual(self.result(paired=self.initial)["status"], "UNSTABLE_REPLAY")
        self.assertEqual(self.result(paired=self.base)["status"], "UNSTABLE_IDS")
        self.initial[self.k] = testrow("k", "SKIP")
        self.assertEqual(self.result()["status"], "UNSTABLE_IDS")

    def test_ambiguous_and_parameterized(self):
        methods = {"C#f": ["C#f()", "C#f(int)"]}
        self.assertIsNone(resolve(methods, "C#f"))
        self.assertEqual(resolve(methods, "C#f(int)[3]"), "C#f(int)")

    def test_incomplete_ids(self):
        for suffix, data in [
            ("", {self.k: "PASS"}),
            ("-ids", {self.k: None}),
            ("-errors", {}),
        ]:
            save(self.root / ("focus" + suffix + ".json"), data)
        with self.assertRaises(ValueError):
            suite(self.root, "focus")

    def test_no_control_no_inference(self):
        self.assertEqual(plan([], [self.post])["status"], "NO_TEST_PAIR")


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.a = {"X.java": "public class X {}"}
        self.b = {
            "X.java": "public class X {\n public Missing make(){\n return new Missing();\n } }"
        }
        self.contract = classify(self.a, self.b)
        self.ok = {"status": "COMPLETE", "counts": {"PASS": 1}}
        self.base = {"legacy": self.ok, "focus": {"status": "TEST_COMPILE_ERROR"}}

    def assess(self, line, pre=(), file="X.java"):
        error = f"ERROR\tSimpleFileObject[/src/{file}]:{line}\tcompiler.err.cant.resolve.location\tcannot find symbol symbol: class Missing"
        return assess(
            Snapshot(self.b),
            self.contract,
            {"status": "UNRESOLVED", "errors": [error]},
            self.base,
            pre,
        )

    def test_signature_gap(self):
        self.assertEqual(self.assess(2)["blockers"], ["MISSING_SIGNATURE_TYPE"])
        self.assertTrue(self.assess(3)["model_eligible"])
        self.assertTrue(self.assess(2, file="Other.java")["model_eligible"])
        self.assertTrue(self.assess(2, pre=["prerequisite"])["model_eligible"])

    def test_changed_supertype_only(self):
        from backportx.readiness import missing_api_types

        post = Snapshot({"X.java": "class X extends Parent<String> {}"})
        earlier = Snapshot({"X.java": "class X extends Other<String> {}"})
        error = "ERROR\tSimpleFileObject[/src/X.java]:1\tcompiler.err.cant.resolve.location\tcannot find symbol symbol: class Parent"
        compiler = dict(errors=[error])
        self.assertEqual(
            missing_api_types(
                post, self.contract | {"expected": {}}, compiler, earlier
            ),
            [dict(declaration="X", missing="Parent")],
        )
        self.assertFalse(missing_api_types(post, {"expected": {}}, compiler, post))

    def test_missing_baseline(self):
        self.base["legacy"] = {"status": "NO_TESTS"}
        self.assertEqual(self.assess(3)["blockers"], ["LEGACY_BASELINE_UNAVAILABLE"])

    def test_restore_fixtures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "tests"
            (src / "a").mkdir(parents=True)
            aux = src / "a/Helper.java"
            aux.write_text("package a; class Helper {}")
            (root / "Outside.java").write_text("class Outside {}")
            test = src / "a/Example.java"
            test.write_text(
                'class Example { String[] paths={"Helper.class","../../Outside.class","src/test/java"}; }'
            )
            files, staged = restore(root / "work", [src], [test], ["a.Example"])
            self.assertEqual(files, [aux.resolve()])
            self.assertEqual(staged, ["src/test/java"])
            self.assertTrue((root / "work/src/test/java/a/Helper.java").exists())


class DecisionTests(unittest.TestCase):
    def test_confirm_preserves_failures(self):
        from backportx.precision import confirm
        from unittest.mock import Mock

        for change in [False, True]:
            with self.subTest(change=change), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                baseline = root / "original"
                baseline.mkdir()

                def write(folder, signature):
                    save(folder / "focus.json", {"case": "FAIL"})
                    save(folder / "focus-ids.json", {"case": "id"})
                    save(
                        folder / "focus-errors.json",
                        {"case": {"type": "AssertionError", "message": signature}},
                    )
                    return {"status": "COMPLETE"}

                write(baseline, "original")
                verifier = Mock(baseline=baseline)
                verifier.suite.side_effect = lambda folder, *_: write(
                    folder, "new" if change else "original"
                )
                result = confirm(
                    verifier,
                    root,
                    {"status": "TARGET_ASSERTIONS_FIXED", "fixed": ["case"]},
                )
                self.assertEqual(result["rollback"], not change)
                self.assertEqual(
                    result["status"],
                    "ROLLBACK_UNCONFIRMED" if change else "TARGET_ASSERTIONS_FIXED",
                )
                verifier.suite.assert_called_once_with(
                    root / "rollback",
                    "focus",
                    verifier.libs,
                    baseline / "focus-classes",
                )

    def test_parameter_factory_not_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "pre.java"
            b = Path(tmp) / "post.java"
            a.write_text("class F {}")
            b.write_text(
                "class F { static Object testIt(){return null;} @ParameterizedTest void testIt(int i){} public void testOther(){} }"
            )
            self.assertEqual(
                set(plan([a], [b])["targets"]), {"F#testIt(int)", "F#testOther()"}
            )

    def test_agent_routing(self):
        from backportx.agent import compact, should_retry
        from backportx.precision import next_step

        status = dict(
            accepted=False,
            status="FOCUS_FAILED",
            precision={"status": "TARGET_ASSERTIONS_FIXED", "rollback": True},
        )
        self.assertEqual(next_step(status), "REVIEW_PREEXISTING_FAILURES")
        self.assertFalse(should_retry(compact(status)))
        status["precision"] = dict(status="INCOMPLETE_TARGET", pending=["case"])
        self.assertTrue(should_retry(compact(status)))
        status["precision"] = dict(status="ROLLBACK_UNCONFIRMED")
        self.assertFalse(should_retry(compact(status)))
        status["status"] = "LEGACY_CONFLICT"
        self.assertEqual(next_step(status), "REVIEW_COMPATIBILITY")

    def test_missing_or_ambiguous_target(self):
        from backportx.precision import next_step

        self.assertEqual(next_step({"status": "BLOCKED"}), "REVIEW_MIGRATION_SCOPE")
        self.assertEqual(
            next_step(
                {
                    "status": "BLOCKED",
                    "readiness": {"blockers": ["MISSING_SIGNATURE_TYPE"]},
                }
            ),
            "RESOLVE_PREREQUISITES",
        )
