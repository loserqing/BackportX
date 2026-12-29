"""Generic controls for production tools. No project identifiers or network."""

from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import Mock
from types import SimpleNamespace

from backportx.delivery import select_release, compiler_for, paired_evidence, compilers
from backportx.evidence import coverage, mutations, changed_lines
from backportx.relocation import relocate
from backportx.revision import adapt, diagnostics
from backportx.verify import jdk
from backportx.model import Snapshot


class Tools(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.cfg = dict(release="auto", classpath=[self.d])

    def old(self, name, release):
        (self.d / (name + ".class")).write_bytes(
            bytes.fromhex("cafebabe0000") + (release + 44).to_bytes(2, "big")
        )
        return {name + ".java": f"class {name} {{ class Inner {{}} }}"}

    def test_dollar_is_a_valid_top_level_identifier(self):
        s = Snapshot(self.old("$Named$Type", 7))
        self.assertEqual(select_release(self.cfg, s), "7")

    def test_no_implicit_minimum(self):
        s = Snapshot({**self.old("A", 7), **self.old("B", 8)})
        with self.assertRaisesRegex(ValueError, "mixed"):
            select_release(self.cfg, s)

    def test_explicit_release(self):
        self.assertEqual(select_release(dict(release="8"), None), "8")

    def test_actual_compiler(self):
        self.assertTrue(compiler_for(jdk(), {}, "8").is_file())
        with self.assertRaisesRegex(ValueError, "no production"):
            compiler_for(jdk(), {}, "95")

    def test_explicit_maven_file(self):
        f = self.d / "toolchains.xml"
        f.write_text(
            '<toolchains xmlns="urn:example"><toolchain><type>jdk</type><configuration><jdkHome>/opt/example</jdkHome></configuration></toolchain></toolchains>'
        )
        self.assertEqual(
            list(compilers(self.d, dict(toolchains=f)))[1],
            Path("/opt/example/bin/javac"),
        )

    def pair(self, identity):
        for name in ("old", "current", "paired"):
            p = self.d / name
            p.mkdir()
            data = (
                {"a": "FAIL", "b": "ERROR"}
                if name == "old"
                else {"a": "PASS", "b": "ERROR"}
            )
            (p / "focus.json").write_text(json.dumps(data))
            (p / "focus-ids.json").write_text(
                json.dumps(dict(a=identity if name == "paired" else "1", b="2"))
            )
            (p / "focus-errors.json").write_text(
                json.dumps({k: "error" for k, v in data.items() if v != "PASS"})
            )
        return paired_evidence(
            self.d / "old",
            self.d / "current",
            self.d / "paired",
            {"legacy": {"conflicts": {"a": "bad"}}},
        )

    def test_identical_suite_and_opposite_result(self):
        r = self.pair("1")
        self.assertEqual(r["status"], "MATCH")
        self.assertEqual(r["opposite_expectation_candidates"], ["a"])
        self.assertEqual(r["same_error_summary"], ["b"])

    def test_unstable_identity(self):
        self.assertEqual(self.pair("changed")["status"], "DIVERGED")

    def test_missing_identity(self):
        self.assertEqual(self.pair(None)["status"], "DIVERGED")

    def test_diagnostic_privacy(self):
        r = diagnostics(
            dict(
                errors=[
                    "ERROR\t/private/dir:2\tcompiler.err.cant.resolve.location\tsymbol:   method missing() text",
                    "other",
                ]
            )
        )
        self.assertEqual(
            r, [dict(code="compiler.err.cant.resolve.location", symbol="missing")]
        )

    def test_one_revision(self):
        client = Mock(side_effect=[{"m0": "{return 2;}"}, {"m0": "{return 1;}"}])

        def build(call):
            return (
                None,
                SimpleNamespace(id=call({"conflicts": {"m0": "input"}})["m0"]),
                {},
            )

        binding = Mock(
            side_effect=[
                dict(
                    status="UNRESOLVED", errors=["ERROR\ta\tcompiler.err.bad\tmessage"]
                ),
                dict(status="OK"),
            ]
        )
        result = adapt(build, client, binding, Mock())
        self.assertEqual(result[1].id, "{return 1;}")
        self.assertEqual(client.call_count, 2)
        self.assertEqual(
            client.call_args.args[0]["correction"]["previous"], {"m0": "{return 2;}"}
        )

    def test_block_scope_drift(self):
        n = iter([1, 2])

        def build(call):
            call({"conflicts": {"m0": next(n)}})
            raise ValueError("model relied on unconfirmed old API something")

        client = Mock(return_value={"m0": "{}"})
        with self.assertRaisesRegex(ValueError, "scope changed"):
            adapt(build, client, Mock(), Mock())
        self.assertEqual(client.call_count, 1)

    def test_deterministic_never_contacts_client(self):
        client = Mock()
        self.assertEqual(adapt(lambda _: 7, client, Mock(), Mock()), 7)
        client.assert_not_called()

    def relocation(self, old, extra=False):
        e = {
            "kind": "MOVE_CLASS",
            "from": "A.java",
            "owner": "A",
            "file": "B.java",
            "class": "B.A",
        }
        return relocate(
            {"A.java": "class A {int n(){return 1;}}"},
            {"A.java": "class A {int n(){return 2;}}"},
            {"B.java": "class B {class A {int n(){return " + str(old) + ";}}}"},
            [e] + ([{**e, "class": "C.A"}] if extra else []),
        )

    def test_nested_alignment(self):
        a, b, m = self.relocation(1)
        self.assertEqual(m, {"A.java": "B.java"})
        self.assertEqual(a["B.java"].replace("return 1", "return 2"), b["B.java"])

    def test_conflicting_move(self):
        self.assertFalse(self.relocation(3)[2])

    def test_ambiguous_move(self):
        self.assertFalse(self.relocation(1, True)[2])

    def test_changed_line_only(self):
        lines = {"p/X.java": changed_lines("a\nb\nc", "a\nx\nc")}
        f = self.d / "report.xml"
        f.write_text(
            '<report><package name="p"><sourcefile name="X.java"><line nr="1" ci="8"/><line nr="2" ci="0"/></sourcefile></package></report>'
        )
        self.assertEqual(coverage(f, lines)["files"]["p/X.java"]["missed"], [2])
        f.write_text(
            '<mutations><mutation status="KILLED"><mutatedClass>p.X</mutatedClass><sourceFile>X.java</sourceFile><lineNumber>1</lineNumber></mutation></mutations>'
        )
        self.assertEqual(
            mutations(f, lines), dict(total={"KILLED": 1}, changed_lines={})
        )
