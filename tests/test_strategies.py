"""Cross-project fixtures for compiler-bounded composition of historical validations."""

from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
import tempfile

from backportx import strategies as engine
from backportx.model import Snapshot, changed, name, digest
from backportx.verify import command, jdk, save
from backportx.toolchain import call_bindings


def example(old="if (value == null) throw new IllegalStateException();"):
    source = """class Document {
        void check(String value, boolean strict) {
            %s
        }
        boolean invalid(String value) { return value == null || value.isEmpty(); }
        void submit(String value, boolean strict) {
            if (value == null) throw new IllegalArgumentException();
            if (!strict) throw new IllegalArgumentException();
            if (invalid(value)) throw new IllegalArgumentException();
            check(value,strict);
        }
    }"""
    base, draft = (
        Snapshot({"Document.java": source % guard})
        for guard in (old, "if (invalid(value)) throw new IllegalArgumentException();")
    )
    table = {name(m.node): k for k, m in draft.members.items()}
    return base, draft, tuple(table[n] for n in ("check", "invalid", "submit"))


class CompositionTests(TestCase):
    def test_reject_malformed_response(self):
        allowed = {("a", "legacy_only")}
        a = {"domain": "a", "outside": "legacy_only"}
        for invalid in (
            [],
            [a, a],
            [dict(a, source="edit")],
            [dict(a, domain="b")],
            [dict(a, outside=True)],
            [dict(a, domain=[])],
            [a] * 4,
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                engine.decode(dict(action="compose", plans=invalid), allowed)
        self.assertEqual(engine.decode({"action": "stop"}, allowed), [])
        self.assertEqual(
            engine.decode(dict(action="compose", plans=[a]), allowed), list(allowed)
        )

    def test_no_unchecked_fallback(self):
        with self.assertRaises(ValueError):
            engine.compose(*example(), "strict", "add_code")
        for expr in ("strict = true", "new Check()", "other", "strict;"):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                engine.compose(*example(), expr, "upstream_first")

    def test_double_check_rejects_writes_and_returns(self):
        for source in (
            "if (value==null) strict=false;",
            "if (!strict) return;",
            "if (!strict) while (strict) {}",
        ):
            with (
                self.subTest(source=source),
                self.assertRaisesRegex(ValueError, "effectful"),
            ):
                engine.compose(*example(source), "strict", "legacy_first")

    def test_selection_does_not_use_model_ranking(self):
        for results, expected in (
            ([("a", None), ("b", None)], "NO_ACCEPTABLE_PLAN"),
            ([("a", {}), ("b", {})], "AMBIGUOUS"),
            ([("a", None), ("b", {"accepted": True})], "SELECTED"),
        ):
            trace = dict(selected="initial")
            row = {}
            winner = engine.choose(results, trace, row)
            self.assertEqual(row["status"], expected)
            self.assertEqual(trace["selected"], "b" if winner else "initial")

    def test_javac_and_independent_outcomes(self):
        base, draft, keys = example()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def bind(label, src):
                return call_bindings(
                    root / label, src, "17", [], command, jdk() / "java"
                )

            previous = bind("prior", draft)
            (root / "candidate-javac").mkdir()
            save(root / "candidate-javac/bindings.json", previous)
            ctx = SimpleNamespace(
                root=root, legacy_bindings=bind("original", base), bind=bind
            )
            rec = {}
            opts, allowed = engine.menu(ctx, base, draft, keys, rec)
            self.assertEqual(len(allowed), 6)
            self.assertEqual(len(set(allowed.values())), 6)
            probe = """
            class Probe {
              public static void main(String[] args) {
                Document d=new Document();
                try { d.check(null,false); System.out.print("pass "); }
                catch(IllegalArgumentException x) {System.out.print("new ");}
                catch(IllegalStateException x) {System.out.print("old ");}
                try { d.check("",false); System.out.print("pass"); }
                catch(IllegalArgumentException x) {System.out.print("new");}
                catch(IllegalStateException x) {System.out.print("old");}
              }
            }"""
            for kind, expected in (
                ("legacy_only", "old pass"),
                ("legacy_first", "old new"),
                ("upstream_first", "new new"),
            ):
                snapshot, _ = engine.compose(base, draft, keys, opts["option2"], kind)
                self.assertEqual(changed(draft, snapshot), {keys[0]: "modified"})
                self.assertEqual(snapshot.id, allowed["option2", kind])
                src = root / "Document.java"
                src.write_text(snapshot.sources["Document.java"] + probe)
                self.assertEqual(
                    command(
                        root, "compile-" + kind, [jdk() / "javac", "-proc:none", src]
                    )[0],
                    0,
                )
                rc, out = command(
                    root, "run-" + kind, [jdk() / "java", "-cp", root, "Probe"]
                )
                self.assertEqual(rc, 0)
                self.assertEqual(out.strip(), expected)
            ctx.bind = lambda *a: {"status": "UNRESOLVED"}
            with self.assertRaisesRegex(ValueError, "no compiler-approved"):
                engine.menu(ctx, base, draft, keys, {})

    def test_context_is_production_only(self):
        base, draft, keys = example()
        reg = {
            "counts": {"UNCHANGED": 2},
            "guard_probe": {"deltas": {"private-name": []}},
        }
        report = {
            "historical_audit": {"regression": {"providers": reg}},
            "history": {"guard_probe": {"cases": ["do not share"]}},
        }
        frozen = dict(legacy={}, upstream_after={}, untrusted_log="private-name")
        v = SimpleNamespace(condition_plan=frozen, condition_stamp=digest(frozen))
        client = Mock()
        client.request.return_value = {"action": "stop"}
        self.assertEqual(
            engine.propose(
                client,
                report,
                v,
                base,
                draft,
                keys,
                {"x": "strict"},
                {("x", "legacy_first"): "candidate"},
                {},
            ),
            [],
        )
        payload = str(client.request.call_args)
        for term in ("private-name", "do not share", "untrusted_log"):
            self.assertNotIn(term, payload)

    def test_ineligible_no_model_call(self):
        client = Mock()
        trace = {}
        self.assertIsNone(
            engine.search(client, {}, None, None, None, None, None, None, None, trace)
        )
        client.request.assert_not_called()
        self.assertEqual(trace["strategies"]["status"], "NOT_ROUTED")
