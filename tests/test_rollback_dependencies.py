"""Compiler-backed controls for isolated Java method rollback."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backportx.model import Snapshot, changed
from backportx.rollback_dependencies import restore
from backportx.verify import jdk
from backportx.witness import restore_body


class RollbackDependencies(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        java = jdk()
        cls.v = SimpleNamespace(
            bin=java, compiler=java / "javac", cfg={"release": "17", "classpath": []}
        )

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def project(self, before, after):
        self.old = Snapshot({"X.java": before})
        self.new = Snapshot({"X.java": after})
        key = "X#f()"
        raw = restore_body(self.old, self.new, key)
        result, deps = restore(self.v, self.root, "case", self.old, raw, key)
        self.assertEqual(changed(self.new, result), {key: "modified"})
        return result.sources["X.java"], deps

    def test_nested_type_and_overload_with_utf8_offsets(self):
        code, deps = self.project(
            """import java.util.Map.Entry;
            import static java.lang.Math.max;
            class X { int f(){ /* 输入 */ Entry<?,?> e=null; return max(1,max(3,2)); } }""",
            "class X { int f(){ return 42; } static class Entry {} Entry other; }",
        )
        self.assertEqual(deps, ["java.lang.Math#max:(II)I", "type:java.util.Map$Entry"])
        self.assertIn("java.util.Map.Entry<?,?>", code)
        self.assertIn("java.lang.Math.max(1,java.lang.Math.max(3,2))", code)
        self.assertTrue(code.endswith("static class Entry {} Entry other; }"))
        self.assertNotIn("import", code)
        evidence = json.loads(
            (self.root / "case-dependencies/confirmed.json").read_bytes()
        )
        self.assertEqual(len(evidence["bindings"]), 3)

    def test_wildcard_and_static_constant_preserve_other_imports(self):
        code, deps = self.project(
            "import java.util.*; import static java.lang.Integer.MAX_VALUE; "
            "class X { long f(){ return new Date(0).getTime() + MAX_VALUE; } }",
            "import java.sql.Date; class X { long f(){ return 1; } Date other; }",
        )
        self.assertIn("new java.util.Date(0)", code)
        self.assertIn("java.lang.Integer.MAX_VALUE", code)
        self.assertTrue(code.startswith("import java.sql.Date;"))
        self.assertEqual(len(deps), 2)

    def test_shadowed_local_and_literal_remain_unchanged(self):
        code, deps = self.project(
            'import static java.lang.Math.PI; class X { int f(){ int PI=5; return PI+"PI".length(); } }',
            "class X { int f(){return 0;} }",
        )
        self.assertFalse(deps)
        self.assertIn('return PI+"PI".length()', code)

    def test_overload_drift_is_blocked_even_if_it_compiles(self):
        with self.assertRaisesRegex(ValueError, "rollback binding drift"):
            self.project(
                "import static java.lang.Math.abs; class X { int n(){return 1;} long f(){ return abs(n()); } }",
                "class X { long n(){return 1;} long f(){ return 0; } }",
            )

    def test_missing_source_dependency_does_not_get_invented(self):
        with self.assertRaisesRegex(ValueError, "unresolved rollback dependencies"):
            self.project(
                "import missing.dependency.Gadget; class X { int f(){return Gadget.VALUE;} }",
                "class X { int f(){return 0;} }",
            )

    def test_unused_import_does_not_invoke_compiler(self):
        with patch("backportx.rollback_dependencies.references") as refs:
            code, deps = self.project(
                "import java.util.Set; class X { int f(){return 5;} }",
                "class X { int f(){return 0;} }",
            )
            refs.assert_not_called()
            self.assertEqual(deps, [])
            self.assertIn("return 5", code)
