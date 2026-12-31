from pathlib import Path
import tempfile
import unittest
import zipfile

from backportx.history import materialize, selectors, source_map
from backportx.verify import preflight, settings
from backportx.model import Snapshot
from backportx.port import generate


def code(s):
    return {"X.java": "package demo; class X { " + s + " }"}


class Semantics(unittest.TestCase):
    def setUp(self):
        self.inputs = [code("int f(){return " + str(n) + ";}") for n in [1, 2, 3]]

    def test_declaration(self):
        _, c, p = generate(
            *self.inputs, assistant=lambda _: {"m0": "int f () {return 4;}"}
        )
        self.assertEqual(p["response_formats"]["demo.X#f()"], "exact-declaration")
        self.assertIn("int f(){return 4;}", c.sources["X.java"])

    def test_decl_rejected(self):
        for text in [
            "public int f(){return 4;}",
            "int f(int x){return 4;}",
            "int g(){return 4;}",
            "int f(){return 4;} class Y{}",
            "int f(){return 4;} int y;",
            None,
        ]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                generate(*self.inputs, assistant=lambda _: {"m0": text})

    def test_rename(self):
        a = code('String f(int n){return "n"+n;}')
        b = code('String f(int n){return "n"+(n+1);}')
        t = code('String f(int i){return "n"+i;}')
        _, c, p = generate(a, b, t)
        self.assertIn('"n"+(i+1)', c.sources["X.java"])
        self.assertIn("parameter-map", p["routes"].values())

    def test_collision(self):
        with self.assertRaisesRegex(ValueError, "conflicting bodies"):
            generate(
                code("int f(int n){return n;}"),
                code("int f(int n){return n+i;}"),
                code("int f(int i){return i;}"),
            )

    def test_local_guard(self):
        _, c, p = generate(
            *self.inputs[:2], code("int f(){if (old()) return 0; return 1;}")
        )
        self.assertIn("if (old()) return 0; return 2;", c.sources["X.java"])
        self.assertIn("statement-map", p["routes"].values())

    def test_missing_context(self):
        a, b, t = [
            code("int f(){return " + x + ";}")
            for x in ("K.add(1)", "K.add(2)", "old()")
        ]

        def reply(msg):
            self.assertEqual(
                msg["conflicts"]["m0"]["api_drift"]["not_declared_in_old_type"],
                ["K.add"],
            )
            self.assertNotIn("privateField", str(msg))
            return {"m0": "{return K.add(2);}"}

        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            generate(
                a,
                b,
                t,
                reply,
                production={
                    "demo/K.java": "package demo; class K{ int privateField; }"
                },
            )

    def test_confirmed_api(self):
        a, b, t = [
            code("int f(){return " + x + ";}")
            for x in ("K.add(1)", "K.add(2)", "old()")
        ]
        _, _, p = generate(
            a,
            b,
            t,
            lambda _: {"m0": "{return K.add(2);}"},
            production={
                "demo/K.java": "package demo; class K{static int add(int a){return a;}}"
            },
        )
        self.assertEqual(p["api_drift"]["demo.X#f()"]["not_declared_in_old_type"], [])


class History(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.main = self.root / "src/main/java"
        self.main.mkdir(parents=True)
        self.src = "class X {}"
        (self.main / "X.java").write_text(self.src)
        self.jar = self.root / "old.jar"
        with zipfile.ZipFile(self.jar, "w") as z:
            z.writestr("X.class", bytes.fromhex("cafebabe00000034"))
            z.writestr("META-INF/maven/g/a/pom.properties", "version=1.2.3")
        self.cfg = dict(
            classpath=["old.jar"], rebuild=dict(module=".", reference="old.jar")
        )

    def test_bytecode_and_template(self):
        templates = self.main.with_name("java-templates")
        templates.mkdir()
        (templates / "Config.java").write_text(
            'class Config {String version="${project.version}";}'
        )
        cfg = settings(self.cfg, self.root)
        self.assertEqual(cfg["release"], "8")
        self.assertNotIn(self.jar, cfg["classpath"])
        self.assertIn('version="1.2.3"', source_map(cfg["rebuild"])[0]["Config.java"])

    def test_version_mismatch(self):
        with self.assertRaisesRegex(ValueError, "bytecode"):
            settings(dict(self.cfg, release=17), self.root)

    def test_shadow_blocked(self):
        with self.assertRaisesRegex(ValueError, "also present"):
            settings(dict(self.cfg, classpath=["old.jar", "old.jar"]), self.root)

    def test_target_binding(self):
        spec = settings(self.cfg, self.root)["rebuild"]
        with self.assertRaisesRegex(ValueError, "historical source"):
            materialize(
                spec, self.root, Snapshot(code("int y;")), Snapshot(code("int j;"))
            )

    def test_concrete_inherited_test(self):
        base = self.main / "Parent.java"
        base.write_text("abstract class Parent {}")
        child = self.main / "Child.java"
        child.write_text("class Child extends Parent {}")
        self.assertEqual(selectors([base], [self.main]), ([base, child], ["Child"]))

    def test_green(self):
        ok = dict(status="COMPLETE", counts={"PASS": 2})
        self.assertEqual(preflight(dict(legacy=ok, focus=ok)), "NO_DELTA")
        self.assertIsNone(
            preflight(
                dict(
                    legacy=ok,
                    focus=dict(status="COMPLETE", counts={"PASS": 1, "SKIP": 1}),
                )
            )
        )
        self.assertEqual(
            preflight(dict(legacy=dict(status="NO_TESTS"), focus=ok)),
            "LEGACY_BASELINE_UNAVAILABLE",
        )


class Control(unittest.TestCase):
    def test_no_filter(self):
        from backportx.verify import compare_suites, save

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            ok = {"status": "COMPLETE"}
            for tag in ["control", "focus"]:
                save(
                    d / (tag + ".json"),
                    {"a": "FAIL", **({"b": "ERROR"} if tag == "focus" else {})},
                )
                save(
                    d / (tag + "-errors.json"),
                    {"a": {"type": "AssertionError", "message": "different versions"}},
                )
            r = compare_suites(d, {"control": ok, "focus": ok})
            self.assertEqual(r["same_failure_signature"], ["a"])
            self.assertEqual(r["other_failures"], ["b"])
            self.assertEqual(r["added"], ["b"])
            self.assertEqual(
                compare_suites(d, {"control": {"status": "NO_TESTS"}, "focus": ok})[
                    "status"
                ],
                "NOT_COMPARABLE",
            )


class MixedBuild(unittest.TestCase):
    def test_rebuild_keeps_class_releases_and_refuses_binary_fallback(self):
        import subprocess
        from backportx.verify import Verifier, jdk
        from backportx.history import verify_releases

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = d / "src/main/java"
            src.mkdir(parents=True)
            classes = d / "reference"
            classes.mkdir()
            for level, name, code in [
                (8, "Base", "class Base {}"),
                (17, "New", "record New(Base old) {}"),
            ]:
                f = src / (name + ".java")
                f.write_text(code)
                subprocess.run(
                    [
                        jdk() / "javac",
                        "--release",
                        str(level),
                        "-cp",
                        classes,
                        "-d",
                        classes,
                        f,
                    ],
                    check=True,
                )
            with zipfile.ZipFile(d / "old.jar", "w") as z:
                for f in classes.glob("*.class"):
                    z.write(f, f.name)
            for n in (1, 2):
                out = d / str(n)
                out.mkdir()
                if n == 2:
                    (src / "Base.java").unlink()
                cfg = settings(
                    dict(
                        classpath=["old.jar"],
                        rebuild=dict(module=".", reference="old.jar"),
                    ),
                    d,
                )
                v = Verifier(cfg, out)
                v.lock = v.fingerprint()
                code, missing, _ = v.rebuild(out)
                if n == 1:
                    self.assertEqual((code, missing), (0, []))
                    cfg["rebuild"]["releases"]["Base.class"] = 17
                    self.assertIn(
                        "Base.class",
                        verify_releases(cfg["rebuild"], out / "classes")[1],
                    )
                else:
                    self.assertNotEqual(code, 0)
                    self.assertIn("Base.class", missing)
