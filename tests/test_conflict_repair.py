"""Repository-independent negative controls for conflict feedback."""

import unittest
import signal
import time
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
from backportx.model import Snapshot, parts
from backportx import conflict_contract as c, conflict_repair as repair

BASE = """package example;
class Resource {
    void finish() { perform(); }
    void perform(){}
}
class Consumer extends Resource {
    Resource delegate;
    public Consumer(Resource input){super();}
    public void finish(){delegate.finish();delegate=null;}
}
"""
TARGET = BASE.replace(
    "Resource delegate;", "Resource delegate; private Consumer(int flags){super();}"
)
FIRST = (
    TARGET.replace("perform();", "perform(); complete=true;")
    .replace("void perform()", "private boolean complete; void perform()")
    .replace("delegate.finish();", "super.finish();")
)
KEY = "example.Consumer#finish()"
WRITE = "example.Resource#finish()"
OLD = "example.Consumer#Consumer(Resource)"
NEW = "example.Consumer#Consumer(int)"
PLAN = dict(
    action="revise", routes={OLD: "direct", NEW: "parent"}, commit="normal_return"
)
TASK = dict(overrides={KEY: {}}, candidates={WRITE: {}})


def snap(code):
    return Snapshot({"example/Consumer.java": code})


def logs(initial="absent"):
    lines = []
    for mode in c.MODES:
        fail = mode.endswith("-true")
        mid = initial if fail or initial == "absent" else "true"
        vals = [
            "TRACE",
            "example.Resource",
            mode,
            initial,
            "same" if fail else "normal",
            mid,
            "1",
            "0",
            "normal",
            "absent" if initial == "absent" else "true",
            "2" if fail else "1",
            "0",
        ]
        lines.append("\t".join(vals))
    return "\n".join(lines)


class Contracts(unittest.TestCase):
    def test_trace_identity_and_transition(self):
        old = c.parse(logs())
        candidate = c.parse(logs("false"))
        self.assertFalse(c.compare(old, candidate))
        for field in (*c.OBSERVE, "state", "initial", "final"):
            with self.subTest(field=field):
                broken = deepcopy(candidate)
                broken["rows"]["consume-true"][field] = "changed"
                self.assertEqual(set(c.compare(old, broken)["consume-true"]), {field})

    def test_trace_inventory(self):
        lines = logs().splitlines()
        for rows in (
            lines[1:],
            lines + [lines[0]],
            [],
            [x.replace("rethrow", "other") for x in lines],
        ):
            with self.assertRaises(ValueError):
                c.parse("\n".join(rows))

    def test_agent_requires_matching_jvm_failure_and_unique_premain(self):
        with TemporaryDirectory() as tmp:
            jar = Path(tmp) / "byte-buddy-agent-3.1.jar"
            log = "MockMaker: Could not self-attach"
            for value in ("wrong", "net.bytebuddy.agent.Installer"):
                with ZipFile(jar, "w") as z:
                    z.writestr("META-INF/MANIFEST.MF", "Premain-Class: " + value + "\n")
                self.assertEqual(
                    c.detect(log, [jar]), jar if value != "wrong" else None
                )
            for s, libs in (
                ("MockMaker", [jar]),
                ("Could not self-attach", [jar]),
                (log, []),
                (log, [jar, jar]),
            ):
                self.assertIsNone(c.detect(s, libs))

    def test_suite_cannot_lose_tests(self):
        a = {"one": ("x", "PASS")}
        for b in (
            {},
            {"one": ("y", "PASS")},
            {"one": ("x", "FAIL")},
            {"one": ("x", "SKIP")},
        ):
            with self.assertRaises(ValueError):
                c.same_tests(a, b)
        with self.assertRaises(ValueError):
            c.same_tests({"one": ("x", "ERROR")}, {"one": ("x", "SKIP")})


class Repair(unittest.TestCase):
    def setUp(self):
        self.old, self.base, self.first = map(snap, (BASE, TARGET, FIRST))
        self.message = repair.request(
            TASK, self.old, self.base, {"mismatch": True}, "example.Resource"
        )

    def apply(self, plan, **options):
        result, marker = repair.edit(
            plan,
            self.message,
            self.base,
            self.first,
            dict(owner="example.Resource", details=["complete"]),
            **options,
        )
        return {k: parts(m.body) for k, m in result.members.items() if m.body}, marker

    def test_local_decisions_require_unambiguous_observations(self):
        self.assertEqual(repair.propose(None, self.message, None, {}), PLAN)
        self.message["constructors"][NEW]["historical"] = True
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            repair.propose(None, self.message, None, {})
        msg = dict(
            non_null_conflicts_remaining=0,
            null_observations=dict(
                first=["normal true"] * 2, revision=["null_dereference false"] * 2
            ),
        )
        self.assertEqual(
            repair.propose(None, msg, None, {}, repair.NULL_SYSTEM),
            {"when_absent": "parent", "review": True},
        )
        msg["null_observations"]["first"].pop()
        with self.assertRaisesRegex(ValueError, "not evidenced"):
            repair.propose(None, msg, None, {}, repair.NULL_SYSTEM)

    def test_single_commit_after_success(self):
        bodies, marker = self.apply(PLAN)
        self.assertEqual(bodies[WRITE], "{perform();" + marker + "();}")
        self.assertEqual(
            bodies["example.Resource#" + marker + "()"], "{complete=true;}"
        )
        self.assertIn("delegate.finish();super." + marker + "();", bodies[KEY])
        self.assertTrue(bodies[KEY].endswith("delegate=null;}"))
        self.assertIn("=false;", bodies[OLD])
        self.assertIn("=true;", bodies[NEW])

    def test_absent_route_keeps_old_and_new_non_null_choices(self):
        previous, marker = self.apply(PLAN)
        refined, second = self.apply(PLAN, when_absent="parent")
        self.assertEqual(marker, second)
        self.assertEqual(
            refined[KEY],
            previous[KEY].replace(
                "if(useParentFinish)", "if(useParentFinish||delegate==null)"
            ),
        )
        for key in (OLD, NEW, WRITE):
            self.assertEqual(previous[key], refined[key])
        for choice in ("direct", "skip", "ignore", {}):
            with self.assertRaises(ValueError):
                self.apply(PLAN, when_absent=choice)

    def test_regression_requires_matching_ids_and_new_failure(self):
        before = {"case": ("id", "PASS", None)}
        prior = {"case": ("id", "ERROR", {"type": "java.lang.NullPointerException"})}
        with patch.object(c, "suite", side_effect=[before, prior]):
            self.assertEqual(
                c.regression(Path("a"), Path("b"), ["l"]),
                ["java.lang.NullPointerException"],
            )
        with patch.object(c, "suite", side_effect=[prior, prior]):
            self.assertEqual(c.regression(Path("a"), Path("b"), ["l"]), [])
        with patch.object(
            c, "suite", side_effect=[before, {"case": ("other", "ERROR", None)}]
        ):
            with self.assertRaises(ValueError):
                c.regression(Path("a"), Path("b"), ["l"])

    def test_model_cannot_modify_or_expand_scope(self):
        for p in (
            dict(action="stop"),
            dict(commit="finally"),
            dict(routes={}),
            dict(accepted=True),
            dict(code="unused"),
            dict(routes={OLD: "direct", NEW: "unknown"}),
            dict(routes={OLD: "parent", NEW: "parent"}),
        ):
            with self.subTest(p=p), self.assertRaises(ValueError):
                self.apply({**PLAN, **p})

    def test_ambiguous_constructor_stops(self):
        for code in (
            BASE,
            TARGET.replace("super();", "this(1);"),
            TARGET.replace("super();", "super();perform();"),
            TARGET.replace("delegate.finish();", "super.finish();"),
        ):
            with self.assertRaises(ValueError):
                repair.request(
                    TASK, self.old, snap(code), {"conflict": True}, "example.Resource"
                )

    def test_observation_must_match_a_unique_historical_constructor(self):
        self.assertEqual(self.message["observed_constructor"], OLD)
        self.assertEqual(self.message["first_routes"], {OLD: "parent", NEW: "parent"})
        for delegate in ("int", "example.Unknown"):
            with self.assertRaises(ValueError):
                repair.request(TASK, self.old, self.base, {"conflict": True}, delegate)
        with self.assertRaises(ValueError):
            repair.request(TASK, self.old, self.base, {}, "example.Resource")

    def test_explicit_json_response(self):
        self.assertIn("json", repair.SYSTEM.lower())

    @unittest.skipUnless(hasattr(signal, "setitimer"), "POSIX timer")
    def test_deadline_stops_stalled_call_and_restores_handler(self):
        prior = signal.getsignal(signal.SIGALRM)
        with self.assertRaises(TimeoutError), repair.deadline(0.03):
            time.sleep(1)
        self.assertEqual(signal.getsignal(signal.SIGALRM), prior)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))

    @unittest.skipUnless(hasattr(signal, "setitimer"), "POSIX timer")
    def test_outer_timer_preserved(self):
        with repair.deadline(2):
            with self.assertRaises(ValueError), repair.deadline(3):
                self.fail("unexpected timer override")
            self.assertGreater(signal.getitimer(signal.ITIMER_REAL)[0], 0)

    @unittest.skipUnless(hasattr(signal, "setitimer"), "POSIX timer")
    def test_failed_call_not_repeated(self):
        v = SimpleNamespace(lifecycle_cache={})
        with patch.object(repair, "DeepSeek") as factory:
            client = factory.return_value
            client.request.side_effect = TimeoutError()
            client.calls = 1
            client.receipts = []
            with self.assertRaises(TimeoutError):
                repair.propose(v, self.message, "test", {})
            with self.assertRaises(ValueError):
                repair.propose(v, self.message, "test", {})
            client.request.assert_called_once()
            self.assertEqual(client.max_tokens, 1024)

    @unittest.skipUnless(hasattr(signal, "setitimer"), "POSIX timer")
    def test_feedback_cache_only_for_identical_constraints(self):
        v = SimpleNamespace(lifecycle_cache={})
        with patch.object(repair, "DeepSeek") as factory:
            model = factory.return_value
            model.calls = 1
            model.receipts = []
            model.request.return_value = PLAN
            for m in (
                self.message,
                self.message,
                {**self.message, "differences": {"other": True}},
            ):
                self.assertEqual(repair.propose(v, m, "test", {}), PLAN)
            self.assertEqual(model.request.call_count, 2)

    def test_flow_must_match_legacy_and_new_dispatch(self):
        marker = "record"
        row = dict(owner="example.Resource", method="done")

        def fact(role="METHOD", calls="", sup=0):
            return dict(role=role, calls=calls, super_calls=sup, handlers=0, exits=1)

        task = dict(
            candidates={WRITE: {}},
            overrides={
                KEY: dict(previous=fact(calls="direct"), desired=fact(calls="parent"))
            },
        )
        before = dict(
            outside=[],
            old={},
            upstream={},
            fields={},
            variant={WRITE: fact(calls="persist"), KEY: fact()},
        )
        now = deepcopy(before)
        mark = "example/Resource.record()V"
        now["variant"] = {
            WRITE: fact(calls="persist," + mark),
            KEY: fact(calls="parent,direct," + mark, sup=1),
            "example.Resource#record()": fact("NORMAL_TAIL"),
            "example.Resource#done()": fact("GETTER"),
        }
        before["variant"]["example.Resource#done()"] = fact("GETTER")
        repair.check_flow(row, task, before, now, marker)
        for calls in (
            "parent,direct",
            "parent," + mark + ",direct",
            "parent,direct," + mark + "," + mark,
        ):
            broken = deepcopy(now)
            broken["variant"][KEY]["calls"] = calls
            with self.assertRaises(ValueError):
                repair.check_flow(row, task, before, broken, marker)
