"""Branch divergence exercises with no project-specific dependencies."""

import unittest
from backportx.model import Snapshot
from backportx.projection import small_delta
from backportx.port import generate


def code(body):
    return {"T.java": "class T { " + body + " }"}


def method(body):
    return next(iter(Snapshot(code("int read(int n){" + body + "}")).members.values()))


def project(*texts):
    return small_delta(*map(method, texts))


class GuardTests(unittest.TestCase):
    def test_keep_legacy_setup_and_comments(self):
        before = "setup(); if(n<0)return 1; if(n==0)return 2; return n;"
        after = "setup(); int k=readSize(); if(n<k)return 3; return n;"
        old = "setup(); /* 旧版 */ if(n<0)return 1; return n;"
        self.assertEqual(
            project(before, after, old),
            "{" + after.replace("setup();", "setup(); /* 旧版 */") + "}",
        )

    def test_new_exit_without_absent_moved_check(self):
        a = "if(skip())return 1; init(); while(next()){ consume(); } return n;"
        b = "init(); if(n==0)return 0; if(skip())return 1; while(next()){ consume(); } return n;"
        t = "init(); while(next()){ legacy(); } return n;"
        self.assertEqual(
            project(a, b, t),
            "{init(); if(n==0)return 0; while(next()){ legacy(); } return n;}",
        )
        self.assertIsNone(project(a, b, t.replace("next()", "other()")))

    def test_ambiguous_and_incomplete_replacements(self):
        a = "if(n<0)return 1; if(n==0)return 2; return n;"
        b = "if(n<1)return 3; return n;"
        for t in (
            "return n;",
            "if(n<0)return 1; if(n<0)return 1; return n;",
            "if(n<0)return 1; use(); return n;",
            "if(n<0)/* keep */return 1; return n;",
        ):
            with self.subTest(t=t):
                self.assertIsNone(project(a, b, t))

    def test_drifted_binding_and_shadowing(self):
        a = "int size=limit(); check(); return n;"
        b = "int size=limit(); check(); if(n>size)return 0; return n;"
        self.assertIsNone(project(a, b, a.replace("limit()", "other()")))
        self.assertIsNone(
            project(
                "check(); return n;",
                "check(); int x=limit(); if(n>x)return 0; return n;",
                "int x=1; check(); return n;",
            )
        )

    def test_legacy_local_must_not_capture_upstream_field(self):
        self.assertIsNone(
            project(
                "init(); return n;",
                "init(); if(n<limit)return 0; return n;",
                "int limit=5; init(); return n;",
            )
        )

    def test_do_not_carry_header_only_import(self):
        def upstream(n):
            return {
                "T.java": "import extra.Marker;\nclass T { @Marker int read(){return "
                + str(n)
                + ";} }"
            }

        t = code("int read(){return 1;}")
        out = generate(upstream(1), upstream(2), t)[1].sources["T.java"]
        self.assertNotIn("Marker", out)
        self.assertIn("return 2", out)

    def test_preserve_needed_import(self):
        def upstream(s):
            return {
                "T.java": "import java.util.Objects;\nclass T { int read(){return "
                + s
                + ";} }"
            }

        out = generate(
            upstream("1"), upstream("Objects.hash(2)"), code("int read(){return 1;}")
        )[1]
        self.assertIn("import java.util.Objects;", out.sources["T.java"])


class ConstructorTests(unittest.TestCase):
    a = "static T create(){return new T();} private T(){save(next());}"
    b = "static T create(){return new T(next());} T(int number){save(number);}"
    t = "static T create(){return new T();} private T(){legacy(next());}"

    def test_old_writer(self):
        _, out, plan = generate(code(self.a), code(self.b), code(self.t))
        self.assertIn("T(int number) {legacy(number);}", out.sources["T.java"])
        self.assertIn("parameterized-constructor", plan["routes"].values())

    def test_multiple_fields_and_local(self):
        def build(param, actual, body):
            return code(
                "static final int INIT=3; static T make(){return new T("
                + actual
                + ");} "
                + param
                + "{"
                + body
                + "}"
            )

        base = build("private T()", "", "save(INIT,INIT); int id=next(); use(id);")
        after = build(
            "T(int start,int id)", "INIT,next()", "save(start,start); use(id);"
        )
        old = build("private T()", "", "legacy(INIT,INIT); int id=next(); output(id);")
        out = generate(base, after, old)[1].sources["T.java"]
        self.assertIn("legacy(start,start);", out)
        self.assertIn("output(id);", out)
        self.assertEqual(out.count("next()"), 1)

    def test_decline_unconfirmed_extraction(self):
        for b, t in [
            (self.b.replace("save(number)", "save(number+1)"), self.t),
            (self.b, self.t + " static T extra(){return new T();}"),
            (
                self.b,
                self.t.replace("legacy(next());", "legacy(next()); legacy(next());"),
            ),
            (self.b, self.t.replace("legacy(", "int number=1; legacy(")),
            (self.b, self.t.replace("private ", "public ")),
            (self.b, self.t.replace("legacy(", "if(ready())legacy(")),
            (self.b.replace("T(int", "public T(int"), self.t),
        ]:
            with (
                self.subTest(b=b, t=t),
                self.assertRaisesRegex(ValueError, "removal needs review"),
            ):
                generate(code(self.a), code(b), code(t))

    def test_no_capture_of_a_different_local(self):
        a = self.a.replace("next()", "source.read()")
        b = self.b.replace("next()", "source.read()")
        t = self.t.replace(
            "legacy(next());", "Input source=other(); legacy(source.read());"
        )
        with self.assertRaisesRegex(ValueError, "removal needs review"):
            generate(code(a), code(b), code(t))

    def test_reordered_calls(self):
        with self.assertRaisesRegex(ValueError, "removal needs review"):
            generate(
                code(self.a.replace("save(next())", "save(next(),fresh())")),
                code(
                    self.b.replace("T(next())", "T(next(),fresh())")
                    .replace("int number", "int number,int other")
                    .replace("save(number)", "save(number,other)")
                ),
                code(self.t.replace("legacy(next())", "legacy(fresh(),next())")),
            )
