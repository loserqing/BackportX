"""Compile small fixtures against installed tools without network access."""

import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from backportx.model import Snapshot
from backportx.port import generate
from backportx.toolchain import (
    call_bindings,
    compare,
    digest,
    japicmp_path,
    read_lock,
    old_classes,
)
from backportx.verify import jdk, command, settings


class ToolchainTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def bind(self, src):
        return call_bindings(
            self.root / "compiler", Snapshot(src), "17", [], command, jdk() / "java"
        )

    def test_complex_argument_and_unicode(self):
        body = "class A { /* 中文🌍 */ int f(int i){return %s;} %s }"
        helper = "private static int pick(long l){return 1;}"
        existing = "private static int pick(int n){return 2;}"
        pre = {"A.java": body % ("0", helper + existing)}
        post = {"A.java": body % ("pick(i+2L)", helper + existing)}
        old = {"A.java": body % ("0", existing)}
        info = self.bind(post)
        self.assertEqual(info["status"], "OK")
        _, _, plan = generate(pre, post, old, bindings=info["calls"])
        self.assertEqual(plan["inferred"], ["A#pick(long)"])
        self.assertEqual(plan["prerequisite_edges"][0]["evidence"], "javac declaration")

    def test_no_launcher_cannot_certify_bindings(self):
        info = call_bindings(
            self.root / "probe",
            Snapshot({"C.java": "class C {}"}),
            "6",
            [],
            lambda *args: (0, ""),
            jdk() / "java",
            self.root / "javac",
        )
        self.assertEqual(info["status"], "COMPILED_WITHOUT_BINDINGS")
        self.assertNotIn("calls", info)

    def test_erased_jvm_descriptor(self):
        info = self.bind(
            {
                "C.java": "class C<T> { static class Inner {} Inner[] m(T x, int... a){return null;} }"
            }
        )
        self.assertIn("(Ljava/lang/Object;[I)[LC$Inner;", info["methods"].values())

    @unittest.skipUnless(os.environ.get("BACKPORTX_TEST_JDK11"), "needs a JDK 11 home")
    def test_release_six_overload_drift(self):
        from backportx.intent import compare_bindings

        compiler = Path(os.environ["BACKPORTX_TEST_JDK11"]) / "bin/javac"

        def check(label, extra):
            s = Snapshot(
                {
                    "C.java": "class C { /* 中文 */ void m(){ pick(null); } void pick(Object x){} "
                    + extra
                    + " }"
                }
            )
            return s, call_bindings(
                self.root / label, s, "6", [], command, jdk() / "java", compiler
            )

        a, old = check("old", "")
        b, new = check("new", "void pick(String x){}")
        self.assertGreater(compare_bindings(a, a, old, old)["checked"], 0)
        self.assertEqual(compare_bindings(a, b, old, new)["status"], "BINDING_DRIFT")
        _, bad = check("invalid", "void f(){ missing(); }")
        self.assertEqual(bad["status"], "UNRESOLVED")
        self.assertNotIn("calls", bad)

    def test_no_partial_bindings(self):
        info = self.bind({"A.java": "class A {void use(){System.gc(); missing();}}"})
        self.assertEqual(info["status"], "UNRESOLVED")
        self.assertNotIn("calls", info)
        self.assertIn("cant.resolve", info["errors"][0])

    def test_no_copy_of_discarded_implementation(self):
        src = "class A {static A make(){return new A(%s);} %s }"
        pre = {"A.java": src % ("", "private A(){save(next());}")}
        post = {"A.java": src % ("next()", "A(int n){save(n);}")}
        old = {"A.java": src % ("", "private A(){original(next());}")}
        for data in (pre, post, old):
            helper = "original" if data is old else "save"
            data["A.java"] = (
                data["A.java"][:-1]
                + "static int next(){return 1;} private static void "
                + helper
                + "(int v){} }"
            )
        _, c, info = generate(pre, post, old, bindings=self.bind(post)["calls"])
        self.assertFalse(info["inferred"])
        self.assertNotIn("save(", c.sources["A.java"])

    def test_lock_is_required_and_checked(self):
        dep = self.root / "lib.jar"
        dep.write_bytes(b"jar")
        lock = self.root / "cp.json"
        data = dict(
            format="backportx-maven-1",
            artifacts=[dict(path="lib.jar", sha256=digest(dep))],
        )
        lock.write_text(json.dumps(data))
        cfg = settings({"classpath_lock": "cp.json", "release": 7}, self.root)
        self.assertEqual(cfg["classpath"], [dep.resolve()])
        dep.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "lock mismatch"):
            read_lock(lock)
        dep.unlink()
        with self.assertRaisesRegex(ValueError, "lock mismatch"):
            read_lock(lock)

    def test_missing_class_not_silently_ignored(self):
        with self.assertRaisesRegex(ValueError, "missing original"):
            old_classes([self.root], ["test.A"])

    def test_multirelease_needs_review(self):
        jar = self.root / "multi.jar"
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr("p/A.class", "")
            z.writestr("META-INF/versions/11/p/A.class", "")
        with self.assertRaisesRegex(ValueError, "multi-release"):
            old_classes([jar], ["p.A"])

    def check_api(self, old_text, new_text, target=None):
        for release, source in ((8, old_text), (11, new_text)):
            path = self.root / str(release)
            path.mkdir()
            file = path / "A.java"
            file.write_text("public class A {" + source + "}")
            subprocess.run(
                [
                    jdk() / "javac",
                    "-proc:none",
                    "--release",
                    str(release),
                    "-d",
                    path,
                    file,
                ],
                check=True,
            )
        jar = self.root / "overlay.jar"
        with zipfile.ZipFile(jar, "w") as z:
            for file in (self.root / "11").glob("*.class"):
                z.write(file, file.name)
        return compare(
            self.root,
            [self.root / "8"],
            ["A"],
            jar,
            japicmp_path(),
            target,
            command,
            jdk() / "java",
        )

    def test_api_break(self):
        result = self.check_api("public int read(){return 1;}", "", 11)
        self.assertEqual(result["api"], "CHANGED")
        self.assertEqual(result["changed"], ["A"])
        self.assertEqual(result["bytecode"], "OK")

    def test_implicit_target(self):
        r = self.check_api("", "")
        self.assertEqual((r["api"], r["bytecode"]), ("OK", "JVM_REVIEW"))

    def test_explicit_target_includes_nested_types(self):
        r = self.check_api("", "static class Inner{}", 8)
        self.assertEqual((r["api"], r["bytecode"]), ("OK", "JVM_INCOMPATIBLE"))
        self.assertEqual(len(r["versions"]), 2)
