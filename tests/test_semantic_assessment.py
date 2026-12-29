import copy
import unittest
from backportx.model import Snapshot
from backportx.semantic_assessment import compare, methods


def source(body):
    return Snapshot({"T.java": "class T { int amount(int x){\n" + body + "\n} }"})


class Scope(unittest.TestCase):
    def test_conditional_removed_or_rewritten(self):
        pre = source("if (x<0) return -1; return x;")
        post = source("if (x<0) return 0; return x;")
        for body, absent in [
            ("return Math.max(0,x);", True),
            ("return x<0 ? 0 : x;", False),
            ("if(x>0)return x;return 0;", False),
        ]:
            scope = methods(pre, post, source(body))
            self.assertEqual(scope["T#amount(int)"]["local_guard_absent"], absent)

    def test_changed_condition_not_retained(self):
        pre = source("if (x<0) return -1; return x;")
        post = source("if (x==1) return 0; return x;")
        self.assertFalse(
            methods(pre, post, source("return x;"))["T#amount(int)"][
                "local_guard_absent"
            ]
        )


class Comparison(unittest.TestCase):
    def setUp(self):
        self.scope = {
            "x": dict(local_guard_absent=False, different_body=True, guarded_lines=[12])
        }
        self.passrow = dict(
            status="PASS", hits={"x": "(I)I"}, covered_changes={"x": [12]}
        )
        self.fail = dict(
            status="FAIL",
            type="java.lang.AssertionError",
            message="receipt",
            hits={"x": "(I)I"},
            direct=True,
            production=[],
        )
        self.case = dict(
            before=copy.deepcopy(self.fail),
            after=copy.deepcopy(self.passrow),
            legacy=copy.deepcopy(self.passrow),
        )

    def result(self, isolated=False):
        return compare(self.scope, {"one": self.case}, isolated)[0]

    def test_observed_not_global(self):
        self.assertEqual(self.result(), "POST_BEHAVIOR_OBSERVED")
        self.scope["x"]["local_guard_absent"] = True
        self.assertEqual(self.result(), "LOCAL_GUARD_ABSENT")
        self.scope["x"]["guarded_lines"] = [11]
        self.assertEqual(self.result(), "INCONCLUSIVE")

    def test_unchanged_test_and_miss(self):
        self.case["before"] = self.passrow
        self.assertEqual(self.result(), "INCONCLUSIVE")
        self.case["before"] = self.fail
        self.case["after"]["covered_changes"] = {}
        self.assertEqual(self.result(), "INCONCLUSIVE")

    def test_method_signature_drift(self):
        self.case["legacy"]["hits"]["x"] = "(J)I"
        self.assertEqual(self.result(), "INCONCLUSIVE")

    def test_isolated_evidence(self):
        self.assertEqual(self.result(True), "INCONCLUSIVE")
        self.case["legacy"] = self.fail
        self.assertEqual(self.result(True), "BLOCKED_SUITE_REPRODUCED")
        self.case["legacy"]["message"] = "different"
        self.assertEqual(self.result(True), "INCONCLUSIVE")

    def test_exception_origin(self):
        self.case["before"].update(
            status="ERROR", type="java.lang.IllegalArgumentException"
        )
        self.case["legacy"] = copy.deepcopy(self.case["before"])
        self.assertEqual(self.result(), "INCONCLUSIVE")
        for side in ["before", "legacy"]:
            self.case[side]["production"] = ["x"]
        self.assertEqual(self.result(), "SAME_FAILURE_OBSERVED")
        for side in ["before", "legacy"]:
            self.case[side]["type"] = "java.lang.NoSuchFieldError"
        self.assertEqual(self.result(), "INCONCLUSIVE")

    def test_missing_direct_and_mixed_results(self):
        self.case["before"]["direct"] = False
        self.assertEqual(self.result(), "INCONCLUSIVE")
        self.case["before"]["direct"] = True
        other = dict(self.case, legacy=self.fail)
        self.assertEqual(
            compare(self.scope, dict(one=self.case, two=other), False)[0],
            "INCONCLUSIVE",
        )
