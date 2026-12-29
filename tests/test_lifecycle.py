"""State migration uses production facts and an untrusted, closed proposal schema."""

import unittest
from copy import deepcopy
from backportx.lifecycle import prepare, compose, validate_flow
from backportx.model import Snapshot, parts

OWNER = "demo.Session"
WRITE = OWNER + "#finish()"
READ = OWNER + "#capacity()"
GET = OWNER + "#done()"
SUB = "demo.Child#finish()"
ROW = dict(owner=OWNER, method="done", details=["finished"])
BASE = """package demo;
class Session {
    void persist() {}
    void finish() { persist(); }
    int capacity() { return 8; }
}
class Child extends Session {
    Session inner;
    void finish() { inner.finish(); inner=null; }
}
"""
UP = (
    BASE.replace("persist();", "persist(); finished=true;")
    .replace(
        "void persist()",
        "private boolean finished; boolean done(){return finished;} void persist()",
    )
    .replace("return 8;", "if(!done()){return 10;} return 0;")
    .replace("inner.finish();", "super.finish();")
)


def facts(role="METHOD", sup=0, reader=False):
    return dict(
        role=role, reader=reader, handlers=0, calls="", exits=1, super_calls=sup
    )


def snap(s):
    return Snapshot({"demo/Session.java": s})


class TestLifecycle(unittest.TestCase):
    def setUp(self):
        self.old = snap(BASE)
        self.up = snap(UP)
        self.flow = dict(
            fields=dict(old="ABSENT", upstream="BOOLEAN", variant="ABSENT"),
            old={},
            outside=[],
            variant={WRITE: facts(), READ: facts(), SUB: facts()},
            upstream={
                WRITE: facts("NORMAL_TAIL"),
                READ: facts(reader=True),
                GET: facts("GETTER"),
                SUB: facts(sup=1),
            },
        )
        self.plan = dict(
            action="migrate",
            when="normal_return",
            writer=WRITE,
            overrides={SUB: "delegate"},
            readers={READ: "guard"},
        )

    def build(self, **overrides):
        task = prepare(ROW, self.flow, self.old, self.up)
        return compose({**self.plan, **overrides}, task, ROW, self.old, self.up)

    def test_exact_edits(self):
        s = self.build()
        self.assertEqual(parts(s.members[WRITE].body), "{persist();finished=true;}")
        self.assertEqual(parts(s.members[SUB].body), "{super.finish();inner=null;}")
        self.assertEqual(
            parts(s.members[READ].body), "{if(!(!done())){return0;}return8;}"
        )

    def test_plan_is_not_authority(self):
        for arg in [
            dict(action="stop"),
            dict(when="entry"),
            dict(when="finally"),
            dict(writer=READ),
            dict(code="anything"),
            dict(accepted=True),
            dict(overrides={}),
            dict(overrides={SUB: "keep"}),
            dict(readers={"fake": "guard"}),
            dict(readers={READ: "delete"}),
        ]:
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                self.build(**arg)

    def test_initializer_and_side_effects(self):
        for src in [
            UP.replace("finished;", "finished=true;", 1),
            UP.replace("persist();", ""),
            UP.replace("inner=null;", ""),
            UP.replace("!done()", "!done() && capacity()>0"),
        ]:
            self.up = snap(src)
            with self.assertRaises(ValueError):
                self.build()

    def test_ambiguous_or_incomplete(self):
        for item in [
            {WRITE: facts("UNSUPPORTED_WRITE")},
            {READ: facts("NORMAL_TAIL")},
            {READ: facts("OTHER_READ")},
            {GET: facts("METHOD")},
        ]:
            previous = deepcopy(self.flow)
            self.flow["upstream"].update(item)
            with self.assertRaises(ValueError):
                self.build()
            self.flow = previous

    def test_prior_delegation_is_preserved(self):
        self.old = snap(BASE.replace("inner.finish();", "super.finish();"))
        self.flow["variant"][SUB] = facts(sup=1)
        self.assertEqual(self.build().id, self.build(overrides={SUB: "keep"}).id)
        self.flow["variant"][SUB]["handlers"] = 2
        with self.assertRaises(ValueError):
            self.build()
        self.flow["variant"][SUB]["handlers"] = 0
        s = self.build(overrides={SUB: "keep"})
        self.assertEqual(parts(s.members[SUB].body), parts(self.old.members[SUB].body))

    def test_independent_dispatch_and_missing_readers(self):
        after = deepcopy(self.flow)
        after["fields"]["variant"] = "BOOLEAN"
        after["outside"] = ["demo.External#finish()"]
        after["variant"] = deepcopy(self.flow["upstream"])
        after["variant"][READ]["reader"] = False
        result = validate_flow(self.flow, after, ROW, WRITE)
        self.assertEqual(
            result, dict(outside=after["outside"], unverified_readers=[READ])
        )
        for k in ("super_calls", "exits", "calls", "handlers"):
            broken = deepcopy(after)
            broken["variant"][SUB][k] = 99
            with self.assertRaises(ValueError):
                validate_flow(self.flow, broken, ROW, WRITE)
