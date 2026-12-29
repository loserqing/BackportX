"""Isolated dependency and complex value checks using only synthetic fixtures."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from backportx.omission import omit_method
from backportx.contracts import object_result, direct_assertion
from backportx.probes import variant
from backportx.model import Snapshot
from backportx.verify import jdk


class CompiledOmission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.path = Path(tmp.name)
        cls.java = jdk()
        f = cls.path / "Calls.java"
        f.write_text("""
        public class Calls {
            private static final long LIMIT = 1234567891011L;
            private static int hidden(){return 0;}
            public String label(String s){return label(s,1);}
            public String label(String s,int n){return n<1 ? label(s) : s+n;}
            public static void main(String[] args){
                System.out.println(new Calls().label("label"));
            }
        }
        """)
        subprocess.run([cls.java / "javac", "-proc:none", f], check=True)
        cls.raw = (cls.path / "Calls.class").read_bytes()

    def test_linked_overloads(self):
        data = omit_method(
            self.raw, "Calls", "label", "(Ljava/lang/String;I)Ljava/lang/String;"
        )
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "Calls.class").write_bytes(data)
            proc = subprocess.run(
                [self.java / "java", "-cp", tmp, "Calls"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("NoSuchMethodError", proc.stderr)
            self.assertIn("Calls.label(java.lang.String, int)", proc.stderr)
        out = subprocess.check_output(
            [self.java / "java", "-cp", self.path, "Calls"], text=True
        )
        self.assertEqual(out.strip(), "label1")
        self.assertEqual((self.path / "Calls.class").read_bytes(), self.raw)

    def test_invalid_inputs(self):
        for name, sig in [("<init>", "()V"), ("hidden", "()I"), ("label", "()J")]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                omit_method(self.raw, "Calls", name, sig)
        for data, owner in [
            (b"", "Calls"),
            (self.raw[:-2], "Calls"),
            (self.raw + b"x", "Calls"),
            (self.raw, "Other"),
        ]:
            with self.assertRaises(ValueError):
                omit_method(
                    data, owner, "label", "(Ljava/lang/String;)Ljava/lang/String;"
                )


class Values(unittest.TestCase):
    def test_content_not_presence(self):
        code = """  public void check();
         1: invokestatic #1 // Method a/Ledger.rows:()Ljava/util/List;
         4: invokestatic #2 // Method org/junit/Assert.assertNotNull:(Ljava/lang/Object;)V"""
        self.assertFalse(
            direct_assertion(
                code, "Test#check()", "a.Ledger#rows()", "()Ljava/util/List;"
            )
        )
        for desc in [
            "()[I",
            "()[[Ljava/lang/String;",
            "()Ljava/util/Optional;",
            "()Lapp/Outer$Row;",
        ]:
            self.assertTrue(object_result(desc))
        for desc in ["(Ljava/lang/String;)I", "()Ljava/lang/String;", "()V"]:
            self.assertFalse(object_result(desc))

    def test_expression_evaluated_once(self):
        src = "class X { long[][] data(){ return next(); } }"
        m = Snapshot({"X.java": src}).members["X#data()"]
        for control in [True, False]:
            out = variant(m, "()[[J", src, copy_control=control)
            self.assertEqual(out.count("next()"), 1)
            self.assertIn("long[][].class, " + str(not control).lower(), out)
