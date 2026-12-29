"""Independent production examples for cross-version lexical constraints."""

import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from backportx.conditions import inspect, index, freeze, assess, check
from backportx.domains import choices
from backportx.model import Snapshot, digest, name
from backportx.verify import save


def unit(src):
    return Snapshot({"Entry.java": "class Entry { " + src + " }"})


def facts(src):
    code = unit(src)
    return next(iter(index(code, code.members).values()))["facts"]


def compare(a, b, t, c):
    before, after, old, candidate = map(unit, (a, b, t, c))
    plan = freeze(before, after, old, {}, {})
    return assess(plan, old, candidate, {}, {})["unmatched"]


class EvidenceTests(unittest.TestCase):
    def test_alias_and_guard(self):
        rows = facts(
            "int f(String[] a){ int n=a.length; if(n<1) throw new IllegalStateException(); return n; }"
        )
        self.assertEqual(rows[0]["inputs"], ["a"])
        self.assertEqual(rows[0]["terminal"], "throw_statement")
        self.assertEqual(rows[1]["exception"], "IllegalStateException")
        self.assertEqual(rows[-1]["when"], ["!( n < 1 )"])

    def test_annotations_and_wrapping(self):
        rows = facts(
            '@Nullable String f(@Size(min=1) String key) throws Problem { try { return read(key); } catch (IllegalArgumentException e) { throw new Problem("bad",e); } }'
        )
        self.assertEqual(
            [r["kind"] for r in rows],
            [
                "method_annotation",
                "annotation",
                "declared",
                "method_invocation",
                "catch",
                "wrap",
            ],
        )
        self.assertEqual(rows[-1]["when"], ["catch IllegalArgumentException"])
        self.assertEqual(rows[1]["inputs"], ["key"])

    def test_rethrow_and_fallback(self):
        rows = facts(
            "String f(String key){ try {return read(key);} catch(Problem e){throw e;} catch(Other ex){return fallback();}}"
        )
        self.assertEqual(
            next(x for x in rows if x["kind"] == "rethrow")["exception"], "Problem"
        )
        self.assertEqual(rows[-1]["category"], "default")

    def test_default_discovery(self):
        for src, out in [
            (
                "String f(String x){if(x!=null)return x;return fallback();}",
                "fallback ( )",
            ),
            ("String f(String x){return x==null?fallback():x;}", "fallback ( )"),
            (
                "String f(String x){if(x.isEmpty())return fallback();return x;}",
                "fallback ( )",
            ),
            ("String f(String x){return load(x,false);}", "load ( x , false )"),
            ("int f(int x){switch(x){case 1:return x;default:return 3;}}", "3"),
            ("String f(int n){if(n==0)return empty();return load(n);}", "empty ( )"),
        ]:
            with self.subTest(src=src):
                self.assertIn(
                    out, [r["value"] for r in facts(src) if r["category"] == "default"]
                )

    def test_named_default(self):
        rows = facts("static final int LIMIT=8; Object f(){return load(LIMIT);}")
        self.assertEqual(rows[-1]["initializer"], "8")
        rows = facts(
            "static final int LIMIT=8; Object f(int LIMIT){return load(LIMIT);}"
        )
        self.assertNotIn("constant_reference", [x["kind"] for x in rows])

    def test_deferred_return_does_not_escape_lambda(self):
        src = "String f(String x){ Runnable r=()->{throw new Problem();}; return x; }"
        rows = facts(src)
        self.assertEqual([r["kind"] for r in rows], ["argument"])

    def test_wrong_owner_stops_assumption(self):
        src = unit("String f(String x){return Objects.requireNonNull(x);}")
        member = next(iter(src.members.values()))
        from backportx.model import walk

        n = next(n for n in walk(member.node) if n.type == "method_invocation")
        key = f"Entry.java:{n.start_byte}:{n.end_byte}"
        for owner, expected in [("java.util.Objects", True), ("custom.Objects", False)]:
            got = inspect(
                member, {"calls": {key: {"signature": owner + "#<T>requireNonNull(T)"}}}
            )
            self.assertEqual(
                any(r["kind"] == "nonnull" for r in got["facts"]), expected
            )

    def test_priority(self):
        a = "void f(Object x, Object y){ Objects.requireNonNull(x); Objects.requireNonNull(y); }"
        b = a[:-1] + " accept(x,y); }"
        c = "void f(Object x, Object y){ Objects.requireNonNull(y); Objects.requireNonNull(x); accept(x,y); }"
        self.assertEqual(compare(a, b, a, b), [])
        self.assertIn(
            "EXCEPTION_ORDER_CHANGED", [r["reason"] for r in compare(a, b, a, c)]
        )

    def test_preserve_local_default(self):
        a = "int f(int n){return n;}"
        b = "int f(int n){return n+1;}"
        t = "int f(int n){if(n==0)return 7;return n;}"
        missed = compare(a, b, t, b)
        self.assertIn(
            ("legacy", "default"),
            [(r["origin"], r["fact"]["category"]) for r in missed],
        )
        self.assertTrue(
            any(r["origin"] == "upstream_delta" for r in compare(a, b, t, t))
        )

    def test_changed_context(self):
        a = "int f(int x){return x;}"
        b = "int f(int x){return x+1;}"
        c = "int f(int x){if(x<0)throw new Error();return x+1;}"
        self.assertEqual(compare(a, b, a, c)[0]["reason"], "CONTEXT_CHANGED")

    def test_early_return_then_throw(self):
        src = unit(
            "int f(int[] x,int[] y){if(x==null)return 0; if(x.length!=y.length)throw new Error();return g(x,y);} int g(int[] x,int[] y){return 1;}"
        )
        f, g = src.members.values()
        record = []
        options = choices(f, g, g, evidence=record)
        self.assertEqual(len(options), 2)
        self.assertTrue(options[1].startswith(options[0] + " && "))
        self.assertEqual(
            [r["terminal"] for r in record], ["return_statement", "throw_statement"]
        )
        self.assertEqual(name(g.node), "g")

    def test_immutable_plan_and_veto_only(self):
        a = unit("String f(){return null;}")
        b = unit('String f(){return "b";}')
        frozen = freeze(a, b, a, {}, {})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            v = SimpleNamespace(
                condition_plan=frozen,
                condition_stamp=digest(frozen),
                baseline=path / "baseline",
                root=path,
                legacy_bindings={},
            )
            save(path / "conditions-frozen.json", frozen)
            for candidate, was, now in (
                (b, True, True),
                (b, False, False),
                (a, True, False),
                (a, False, False),
            ):
                report = {"accepted": was}
                check(v, a, candidate, report)
                self.assertEqual(report["accepted"], now)
            save(path / "conditions-frozen.json", {})
            with self.assertRaisesRegex(ValueError, "drift"):
                check(v, a, b, {"accepted": True})

    def test_positional_similarity_does_not_clear_gate(self):
        a = "Object f(String name){return open(name);}"
        b = "Object f(String name){return load(name);}"
        t = "Object f(String path){return open(path);}"
        c = "Object f(String path){return load(path);}"
        gaps = compare(a, b, t, c)
        self.assertIn("ARGUMENT_POSITION", gaps[0]["similarity"])
        self.assertEqual(gaps[0]["reason"], "UNMATCHED")
        # Movement across argument positions is not a mere rename.
        a = "Object f(String a,String b){return null;}"
        b = "Object f(String a,String b){return load(a);}"
        c = "Object f(String x,String y){return load(y);}"
        self.assertNotIn("ARGUMENT_POSITION", compare(a, b, a, c)[0]["similarity"])

    def test_message_segmentation_stays_reviewable(self):
        a = "void run(){}"
        b = 'void run(){throw new Problem("left "+"right");}'
        c = 'void run(){throw new Problem("left"+" right");}'
        d = 'void run(){throw new Problem("left"+"right");}'
        self.assertEqual(compare(a, b, a, c)[0]["similarity"], ["LITERAL_TEXT"])
        self.assertEqual(compare(a, b, a, d)[0]["similarity"], [])

    def test_exception_alias(self):
        rows = facts(
            'void run(Throwable t){ Problem ex=new Problem("why"); ex.initCause(t); throw ex; }'
        )
        self.assertEqual(rows[-1]["kind"], "throw_local")
        self.assertEqual(rows[-1]["exception"], "Problem")
        self.assertEqual(rows[-1]["cause"], "( t )")
        rows = facts(
            'void run(Problem t){ Problem ex=new Problem("why"); ex=t; throw ex; }'
        )
        self.assertEqual(rows[-1]["kind"], "throw_expression")
