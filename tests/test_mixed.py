"""Contract scope must be fixed by the compiler, independently of test outcomes."""

import tempfile
import unittest
from pathlib import Path

from backportx.contracts import classify
from backportx.mixed import check, methods_bound, obligations, plan
from backportx.model import Snapshot
from backportx.toolchain import call_bindings
from backportx.verify import command, jdk


class Dispatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        old = """interface Policy { default int limit(){return 0;} }
        class Parent { public int cost(int n){return n;} }
        public class Item extends Parent implements Policy {
            private static class View implements Policy { }
            public int index(){return -1;}
        }"""
        new = (
            old.replace("return -1;", "return 0;")
            .replace(
                "implements Policy {",
                "implements Policy { public int limit(){return 1;}",
            )
            .replace(
                "public int index()",
                "public int cost(int n){return n+1;} public int index()",
            )
        )
        cls.before, cls.after = (Snapshot({"Item.java": s}) for s in (old, new))
        cls.old, cls.up = [
            call_bindings(
                Path(folder.name) / label,
                s,
                "17",
                [],
                command,
                jdk() / "java",
                dispatch=True,
            )
            for label, s in [("old", cls.before), ("new", cls.after)]
        ]

    def contract(self, after=None, old=None, up=None):
        post = after or self.after
        spec = classify(self.before.sources, post.sources)
        spec["mixed"] = plan(
            spec, self.before, post, self.before, old or self.old, up or self.up
        )
        return spec

    def test_default_and_class_implementations_including_internal_view(self):
        spec = self.contract()
        rows = spec["mixed"]["inherited"]
        self.assertEqual(
            {k: r["origin"] for k, r in rows.items()},
            {
                "Item#cost(int)": "Parent",
                "Item#limit()": "Policy",
                "Item$View#limit()": "Policy",
            },
        )
        self.assertEqual(set(obligations(spec)), set(rows) | {"Item#index()"})
        bound = {k: r["descriptor"] for k, r in rows.items()}
        self.assertTrue(
            methods_bound(spec, check(spec, bound, self.up, self.before, self.after))
        )
        del bound["Item$View#limit()"]
        self.assertFalse(
            methods_bound(spec, check(spec, bound, self.up, self.before, self.after))
        )

    def test_overload_or_missing_compiler_information_is_not_inheritance(self):
        for old in (
            dict(status="TOOL_ERROR"),
            dict(inherited={"Item#cost(J)I": ["Parent"]}),
            dict(inherited={"Item#cost(I)I": ["Parent", "Other"]}),
        ):
            spec = self.contract(old=old)
            self.assertIn("Item#cost(int)", spec["mixed"]["unresolved"])
            self.assertFalse(methods_bound(spec, {}))

    def test_actual_addition_cannot_piggyback_on_a_repair(self):
        post = Snapshot(
            {
                "Item.java": self.after.sources["Item.java"].replace(
                    "public int index()",
                    "public int other(){return 1;} public int index()",
                )
            }
        )
        up = dict(self.up, methods={**self.up["methods"], "Item#other()": "()I"})
        spec = self.contract(post, up=up)
        self.assertIn("Item#other()", spec["mixed"]["unresolved"])
        self.assertFalse(methods_bound(spec, {"verified": up["methods"]}))

    def test_changed_ancestor_or_missing_binary_blocks(self):
        spec = self.contract()
        for new, tables in [
            (dict(overrides={"Item#cost(I)I": ["Different"]}), self.up["methods"]),
            (self.up, {}),
        ]:
            proof = check(spec, tables, new, self.before, self.after)
            self.assertFalse(methods_bound(spec, proof))

    def test_state_requires_separate_evidence_even_if_candidate_retains_it(self):
        def model(s, field):
            return Snapshot(
                {
                    "Item.java": s.sources["Item.java"].replace(
                        "public int index()", field + " int n; public int index()"
                    )
                }
            )

        before = model(self.before, "private static")
        after = model(self.after, "private")
        spec = classify(before.sources, after.sources)
        spec["mixed"] = plan(spec, before, after, before, self.old, self.up)
        self.assertIn("Item#n", spec["mixed"]["state"])
        proof = check(
            spec,
            self.up["methods"],
            self.up,
            before,
            model(self.after, "private static"),
        )
        self.assertEqual(proof["state"]["Item#n"]["status"], "RETAINED_UNPROVEN")
