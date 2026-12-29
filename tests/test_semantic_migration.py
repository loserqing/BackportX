"""Project-independent positive and negative controls for version transfer."""

import tempfile
import unittest
from pathlib import Path
from backportx.model import Snapshot, changed
from backportx.port import generate
from backportx.intent import enforce, compare_bindings, absent_provider_rename
from backportx.testbridge import discover
from backportx.verify import Verifier, settings


def source(body):
    return {"X.java": "class X { " + body + " }"}


def method(body):
    return Snapshot(source("int read(int n){" + body + "}")).members["X#read(int)"]


class SemanticTests(unittest.TestCase):
    def test_keep_exit_and_cleanup(self):
        control = method("return n;")
        old = method("if(n<0)return 0; record(); try{return n;}finally{done();}")
        enforce(
            control,
            control,
            old,
            method("if(n<0)return 0; record(); try{return n+1;}finally{done();}"),
        )
        with self.assertRaisesRegex(ValueError, "legacy guard"):
            enforce(
                control, control, old, method("record(); if(n<0)return 0; return n;")
            )

    def test_new_call_blocked(self):
        origin = method("return n;")
        with self.assertRaisesRegex(ValueError, "unrelated call"):
            enforce(origin, origin, origin, method("return unrelated(n);"))

    def test_lost_check_triggers_model_correction(self):
        from backportx.revision import adapt
        from unittest.mock import Mock
        from types import SimpleNamespace

        client = Mock(side_effect=[{"m0": "{}"}, {"m0": "{f();}"}])

        def build(call):
            if call({"conflicts": {"m0": "x"}})["m0"] == "{}":
                raise ValueError("model changed a legacy guard or effect")
            return None, SimpleNamespace(id="v"), {}

        adapt(build, client, lambda *a: dict(status="OK"), Mock())
        self.assertEqual(
            client.call_args.args[0]["correction"]["diagnostics"],
            [{"code": "legacy_behavior_lost"}],
        )

    def test_real_compiler_detects_overload_shift(self):
        with tempfile.TemporaryDirectory() as w:
            root = Path(w)
            v = Verifier(settings({"classpath": [w], "release": 8}, root), root)
            code = "int call(){return pick(null);} int pick(Object x){return 1;}"
            a, b = [
                Snapshot(source(s))
                for s in (code, code + "int pick(String s){return 2;}")
            ]
            old = v.bind("first", a)
            new = v.bind("second", b)
            self.assertEqual(compare_bindings(a, a, old, old)["status"], "STABLE")
            result = compare_bindings(a, b, old, new)
            self.assertEqual(result["status"], "BINDING_DRIFT")
            self.assertEqual(result["changes"][0]["caller"], "X#call()")
            self.assertEqual(compare_bindings(a, b, None, new)["status"], "UNAVAILABLE")

    def test_recognize_unrelated_version_path(self):
        def make(symbol, delta=""):
            return Snapshot(
                {
                    "X.java": "abstract class X {abstract int "
                    + symbol
                    + "(); int run(){return "
                    + symbol
                    + "()"
                    + delta
                    + ";}}"
                }
            )

        a = make("older")
        t = Snapshot(source("int run(){return 5;}"))
        k = "X#run()"

        def check(b):
            return absent_provider_rename(
                a.members[k], b.members[k], t.members[k], a, b, t, changed(a, b)
            )

        self.assertTrue(check(make("newer")))
        self.assertFalse(check(make("newer", "+1")))

    def test_anonymous_contract(self):
        template = "abstract static class Base {%s} Base get(){return new Base(){%s};}"
        a = source(template % ("", ""))
        b = source(
            template % ("abstract int added();", "@Override int added(){return 1;}")
        )
        t = source(template % ("", "int retained(){return 4;}"))
        _, c, r = generate(a, b, t)
        self.assertIn("retained", c.sources["X.java"])
        self.assertIn("anonymous-contract", r["routes"].values())
        self.assertTrue(r["prerequisite_edges"])

    def test_lower_bound_widening(self):
        x = source("static <E> E first(E x, Box<E> arg){return x;}")
        y = source("static <E> E first(E x, Box<? super E> arg){return x;}")
        _, c, r = generate(x, y, x)
        self.assertEqual(c.sources, y)
        self.assertEqual(len(r["variance_pairs"]), 2)
        with self.assertRaises(ValueError):
            generate(
                x, source("static <E> E first(E x, Box<? extends E> arg){return x;}"), x
            )

    def test_joint_parameterization(self):
        a = {"B.java": "abstract class B {}", "C.java": "class C extends B {}"}
        b = {
            "B.java": "abstract class B<S extends B<S>> { S self(){return (S)this;} }",
            "C.java": "class C extends B<C> {}",
        }
        _, c, info = generate(a, b, a)
        self.assertIn("extends B<C>", c.sources["C.java"])
        self.assertEqual(info["generic_family"][0]["consumer"], "C")
        with self.assertRaisesRegex(ValueError, "class header drift"):
            generate(a, dict(b, **{"C.java": "class C extends B<Other> {}"}), a)

    def test_keep_annotation_identity(self):
        a = {"X.java": "import api.Tag;\nclass X {}"}
        b = {"X.java": "import api.Tag;\nclass X { @Tag void update(){} }"}
        t = {"X.java": "import prior.Tag;\nclass X { @Tag void original(){} }"}
        _, c, _ = generate(a, b, t)
        self.assertIn("@api.Tag void update()", c.sources["X.java"])
        self.assertIn("@Tag void original()", c.sources["X.java"])

    def test_reject_type_collision(self):
        a = {"X.java": "import api.Data;\nclass X {}"}
        b = {"X.java": "import api.Data;\nclass X { void update(Data x){} }"}
        t = {"X.java": "import prior.Data;\nclass X {}"}
        with self.assertRaisesRegex(ValueError, "import collision"):
            generate(a, b, t)

    def test_discovery(self):
        with tempfile.TemporaryDirectory() as w:
            root = Path(w)
            f = root / "p/XTest.java"
            f.parent.mkdir()
            f.write_text("package p; class XTest {}")
            target = Snapshot({"p/X.java": "package p; class X {}"})
            self.assertEqual(discover(target, [root], set()), [f])
            cfg = settings(
                dict(focus=[str(f)], sources=[str(root)], classpath=[w]), root
            )
            with self.assertRaisesRegex(ValueError, "overlaps"):
                discover(target, cfg["sources"], set(cfg["focus"]))
            f.write_text("package unrelated; class XTest {}")
            self.assertEqual(discover(target, [root], set()), [])

    def test_diagnostic_jar_must_be_pinned(self):
        with tempfile.TemporaryDirectory() as w:
            root = Path(w)
            (root / "sim.jar").write_bytes(b"no")
            with self.assertRaisesRegex(ValueError, "unverified ECJ"):
                settings(dict(test_compiler="sim.jar", classpath=[w]), root)
