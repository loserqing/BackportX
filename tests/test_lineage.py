"""Repository-independent cross-version call and prerequisite tests."""

import unittest
from backportx.port import generate
from backportx.model import Snapshot


def unit(body, cls="A"):
    return {cls + ".java": "package p; class " + cls + " { " + body + " }"}


def change(helper, legacy, expr="limit(i, j)"):
    pre = "long read(int i, long j){return 0;}"
    post = "long read(int i, long j){return " + expr + ";}"
    return generate(unit(pre + helper), unit(post + helper), unit(pre + legacy))


class LineageTests(unittest.TestCase):
    helper = "private static long limit(int x,long y){return y-x;}"

    def test_reorder_by_type_and_verify_expression(self):
        old = "private static long gap(long high,int low){return high-low;}"
        _, c, p = change(self.helper, old)
        self.assertIn("return gap(j, i);", c.sources["A.java"])
        self.assertEqual(p["api_mapping"][0]["order"], [1, 0])
        self.assertEqual(p["inferred"], [])

    def test_no_guess_on_reversed_expression(self):
        _, _, p = change(
            self.helper, "private static long gap(long high,int low){return low-high;}"
        )
        self.assertFalse(p["api_mapping"])
        self.assertEqual(p["inferred"], ["p.A#limit(int,long)"])

    def test_ambiguous_alias(self):
        old = "private static long old(int x,long y){return y-x;}"
        with self.assertRaisesRegex(ValueError, "ambiguous legacy API"):
            change(self.helper, old + old.replace("old", "earlier"))

    def test_argument_effects_are_not_reordered(self):
        _, _, p = change(
            self.helper,
            "private static long gap(long y,int x){return y-x;}",
            "limit(i++,j)",
        )
        self.assertFalse(p["api_mapping"])

    def test_ordered_chain_with_constant(self):
        helpers = """private static final int STEP=3;
        private static long limit(int x,long y){return inside(x)-y;}
        private static int inside(int v){return v+STEP;}"""
        _, c, p = change(helpers, "")
        self.assertEqual(
            p["inferred"], ["p.A#STEP", "p.A#inside(int)", "p.A#limit(int,long)"]
        )
        self.assertEqual(len(p["prerequisite_edges"]), 3)
        self.assertIn("inside(int v)", c.sources["A.java"])

    def test_no_inferred_cycle(self):
        with self.assertRaisesRegex(ValueError, "cyclic"):
            change(
                "private static long limit(int x,long y){return inner(x,y);} private static long inner(int x,long y){return limit(x,y);}",
                "",
            )

    def test_no_public_expansion(self):
        _, _, p = change(self.helper.replace("private", "public"), "")
        self.assertEqual(p["inferred"], [])
        self.assertEqual(p["api_gaps"][0]["kind"], "missing_helper")

    def test_local_binding_not_remote(self):
        _, _, p = change(self.helper, "", "other.limit(i,j)")
        self.assertFalse(p["inferred"])
        self.assertFalse(p["api_mapping"])

    def test_constructor_drift_exposed_on_conflict(self):
        rows = []

        def src(n):
            return unit("Object value(int i){return new " + n + "(i);}")

        with self.assertRaisesRegex(ValueError, "conflicting bodies"):
            generate(
                src("Prev"), src("Next"), src("Older"), report_dependencies=rows.append
            )
        self.assertEqual(rows[0]["api_gaps"][0]["legacy"], "Older")


class PrerequisiteTests(unittest.TestCase):
    def run_call(self, expr):
        old = unit("static int score(String s){return 0;}", "B")
        pre = unit("int f(int n){return 0;}")
        post = unit("int f(int n){return B.score(" + expr + ");}")

        def pair(label, typ):
            return (
                label,
                Snapshot(old),
                Snapshot(
                    unit(
                        "static int score(String s){return 0;} static int score("
                        + typ
                        + " n){return 1;}",
                        "B",
                    )
                ),
            )

        return generate(
            pre,
            post,
            {**pre, **old},
            catalog=[pair("long", "long"), pair("int", "int")],
        )

    def test_choose_exact_provider(self):
        _, _, p = self.run_call("n")
        self.assertEqual(p["graph"]["order"], ["int", "@patch"])

    def test_long_literal(self):
        _, _, p = self.run_call("42L")
        self.assertEqual(p["graph"]["order"], ["long", "@patch"])

    def test_unknown_overload_is_not_guessed(self):
        with self.assertRaisesRegex(ValueError, "ambiguous prerequisite"):
            self.run_call("read()")


class JavaIntegrationTests(unittest.TestCase):
    def test_compile_and_execute_composed_chain(self):
        import subprocess
        import tempfile
        from pathlib import Path
        from backportx.verify import jdk

        base = "public static long read(int x,long y){return 0;}"
        helper = """private static final int DIVISOR=2;
        private static long adjusted(int x,long y){return span(x,y)/DIVISOR;}
        private static long span(int x,long y){return y-x;}"""
        prior = "private static long width(long end,int start){return end-start;}"
        api = unit("static int offset(String s){return 99;}", "B")
        provider = unit(
            "static int offset(String s){return 99;} static int offset(int i){return i;}",
            "B",
        )
        other = unit(
            "static int offset(String s){return 99;} static int offset(long i){return 0;}",
            "B",
        )
        before = unit(base + helper)
        after = unit(
            base.replace("return 0", "return adjusted(x,y)+B.offset(x)") + helper
        )
        target = {**unit(base + prior), **api}
        _, c, plan = generate(
            before,
            after,
            target,
            catalog=[
                ("wide", Snapshot(api), Snapshot(other)),
                ("exact", Snapshot(api), Snapshot(provider)),
            ],
        )
        self.assertEqual(plan["graph"]["order"], ["exact", "@patch"])
        self.assertEqual(plan["api_mapping"][0]["legacy"], "p.A#width(long,int)")
        self.assertEqual(plan["inferred"], ["p.A#DIVISOR", "p.A#adjusted(int,long)"])
        self.assertNotIn("span(", c.sources["A.java"])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for tag, files, expected in [
                ("old", target, 0),
                ("backport", c.sources, 6),
            ]:
                path = folder / tag
                path.mkdir()
                for file, body in files.items():
                    (path / file).write_text(body)
                (path / "Check.java").write_text(
                    "package p; class Check { public static void main(String[] args){System.out.print(A.read(2,10L));}}"
                )
                subprocess.run(
                    [
                        jdk() / "javac",
                        "-proc:none",
                        "-d",
                        path,
                        *sorted(path.glob("*.java")),
                    ],
                    check=True,
                    timeout=25,
                )
                result = subprocess.run(
                    [jdk() / "java", "-cp", path, "p.Check"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=True,
                )
                self.assertEqual(result.stdout, str(expected))


class DelegationTests(unittest.TestCase):
    def attempt(self, old="write(x);", extra=""):
        before = unit(
            "static void apply(int x){check(x); write(x);} private static void check(int x){}"
        )
        after = unit(
            "static void apply(int x){apply(x,true);} private static void apply(int x,boolean flag){check(x,flag);"
            + extra
            + " write(x);} private static void check(int x,boolean flag){}"
        )
        target = unit("static void apply(int x){" + old + "}")
        return generate(before, after, target)

    def test_extracted_call(self):
        _, _, p = self.attempt()
        self.assertEqual(p["routes"]["p.A#apply(int)"], "overload-delegation")

    def test_do_not_drop_legacy_setup(self):
        with self.assertRaisesRegex(ValueError, "conflicting bodies"):
            self.attempt(old="prepare(x); write(x);")

    def test_no_extra_effect(self):
        with self.assertRaisesRegex(ValueError, "conflicting bodies"):
            self.attempt(extra="write(x);")
