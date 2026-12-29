"""Scope edits need positive evidence and must leave the acceptance policy alone."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backportx.model import Snapshot
from backportx.rescope import route, bridge, checks, retry
from backportx.repair_scope import companion, failure_sites
from backportx.verify import save, sha


def decision(**overrides):
    gate = dict(
        status="INCOMPLETE",
        blockers=["target_not_green"],
        conflicts=[],
        unsupported={},
        comparison=dict(pending=["T#case"]),
        frozen_sha256="frozen",
        accepted=False,
    )
    gate.update(overrides)
    return dict(
        status="FOCUS_FAILED",
        accepted=False,
        paired=dict(status="MATCH"),
        contract=dict(kind="REPAIR"),
        precision=dict(pending=["T#case"]),
        candidate="abc",
        historical_acceptance=gate,
    )


class Routing(unittest.TestCase):
    def test_integrated_agent_owns_behavior_not_acceptance(self):
        report = decision()
        with patch("backportx.rescope.regenerate") as rebuild:
            current, trace = retry(
                report,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                agent_owns_behavior=True,
            )
            rebuild.assert_not_called()
        self.assertIs(current, report)
        self.assertFalse(current["accepted"])
        self.assertEqual(trace["selected"], "initial")
        self.assertEqual(trace["delegate"], "semantic")

    def test_reasons(self):
        self.assertEqual(route(decision()), "EXPAND_CHECKS")
        for blocker, action in [
            ("focus_unstable", "REVIEW_CONFLICT"),
            ("legacy_unavailable", "REBUILD_BASELINE"),
            ("legacy_not_green", "REBUILD_BASELINE"),
            ("control_changed", "REVIEW_EVIDENCE"),
            ("focus_identity_drift", "REVIEW_CONFLICT"),
            ("focus_skipped", "REVIEW_CONFLICT"),
        ]:
            self.assertEqual(route(decision(blockers=[blocker])), action)
        self.assertEqual(route(decision(conflicts=["regression"])), "REVIEW_CONFLICT")
        self.assertEqual(
            route(decision(status="REVIEW_EXISTING_FAILURES")),
            "REVIEW_EXISTING_FAILURES",
        )

    def test_no_failing_target_no_expansion(self):
        r = decision(unsupported={"A#go()": "MISSING_EVIDENCE"})
        r["precision"]["pending"] = []
        self.assertEqual(route(r), "REVIEW_COVERAGE")
        r["accepted"] = True
        self.assertEqual(route(r), "ACCEPTED")

    def test_no_revision_without_matched_replay(self):
        r = decision()
        r.pop("paired")
        self.assertEqual(route(r), "REVIEW_EVIDENCE")

    def test_selection_requires_both_gates(self):
        for strict, historical, selection in [
            (True, True, "revision"),
            (True, False, "initial"),
            (False, True, "initial"),
        ]:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "initial"
                (root / "acceptance").mkdir(parents=True)
                (root / "candidate").mkdir()
                save(root / "acceptance/frozen.json", {})
                jar = root / "candidate/overlay.jar"
                jar.write_bytes(b"original")
                v = SimpleNamespace(root=root, bind=lambda *args: {})
                before = decision()
                before["artifact"] = sha(jar)
                after = decision(accepted=historical)
                after.update(accepted=strict, candidate="new")
                a = Snapshot({"C.java": "class C {}"})
                b = Snapshot({"C.java": "class C { int x; }"})
                with patch(
                    "backportx.rescope.regenerate", return_value=(a, b, None)
                ) as build:
                    selected, trace = retry(
                        before, v, None, None, None, a, a, {}, lambda *args: after
                    )
                build.assert_called_once()
                self.assertEqual(trace["selected"], selection)
                self.assertIs(selected, after if selection == "revision" else before)


class Revisions(unittest.TestCase):
    def setUp(self):
        self.src = "package p; class Base { protected int count() {return 2;} }"
        self.old = Snapshot({"Base.java": self.src})
        self.consumer = "package p; class Bag { static class Entry extends Base {} int size(Entry x){return x.count();} }"
        self.providers = [
            dict(
                path="Base.java",
                owner="p.Base",
                visibility="count",
                consumer="Bag.java",
            ),
            dict(path="Bag.java", owner="p.Bag$Entry"),
        ]

    def attempt(self, consumer, extra=""):
        candidate = Snapshot(
            {
                "Base.java": self.src.replace("protected", "public") + extra,
                "Bag.java": consumer,
            }
        )
        return bridge(self.old, candidate, self.providers)

    def test_new_private_forwarder(self):
        path, s = self.attempt(self.consumer)
        self.assertEqual(path, "Base.java")
        self.assertNotIn(path, s.sources)
        self.assertIn("private int backportCount()", s.sources["Bag.java"])
        self.assertIn("x.backportCount()", s.sources["Bag.java"])

    def test_indented_closing_brace_leaves_no_trailing_spaces(self):
        _, s = self.attempt(
            self.consumer.replace("extends Base {}", "extends Base {\n    }")
        )
        self.assertTrue(
            all(line.rstrip() == line for line in s.sources["Bag.java"].splitlines())
        )

    def test_refuse_unrelated_edits_and_ambiguous_calls(self):
        with self.assertRaises(ValueError):
            self.attempt(self.consumer, " class Unrelated {}")
        with self.assertRaises(ValueError):
            self.attempt(self.consumer.replace("x.count()", "x.count()+x.count()"))
        with self.assertRaises(ValueError):
            self.attempt(self.consumer.replace("size(", "backportCount("))

    def test_anchored_guard_keeps_old_return(self):
        def src(body):
            return Snapshot({"C.java": "class C { int get(int x){" + body + "} }"})

        initial = src("x++; return x;")
        upstream = src("x++; if(x==0) return -1; return x;")
        key = "C#get(int)"
        result = checks(initial, upstream, src("x++; return x+2;"), key)
        self.assertIn("return x+2;", result.sources["C.java"])
        self.assertIn("if(x==0)", result.sources["C.java"])
        for unsafe in [upstream, src("x++; x++; return x;"), src("return x;")]:
            with self.assertRaises(ValueError):
                checks(initial, upstream, unsafe, key)

    def test_companion_requires_matching_frame_and_exact_history(self):
        def src(cond, tail=""):
            return Snapshot(
                {
                    "C.java": "class C { C(int x){if("
                    + cond
                    + ") throw new Error();"
                    + tail
                    + "} }"
                }
            )

        a, b = src("x<0"), src("negative(x)")
        sites = {("T#case", "C", "<init>", "C.java", 1)}
        self.assertEqual(len(companion(a, a, b, b, "negative", sites)[0]), 1)
        for c, d, method, frames in [
            (a, b, "other", sites),
            (a, b, "negative", set()),
            (a, b, "negative", {("T#case", "C", "<init>", "C.java", 10)}),
            (src("x==0"), b, "negative", sites),
            (a, src("negative(x)", "x++;"), "negative", sites),
        ]:
            self.assertEqual(companion(c, a, d, d, method, frames), ([], []))

    def test_stable_error_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, first = Path(tmp) / "base", Path(tmp) / "candidate"
            plan = dict(methods={"T#case": ["T#case()"]}, targets=["T#case()"])
            for folder in [base, first, first / "paired"]:
                (folder / "focus-xml").mkdir(parents=True)
                save(folder / "focus.json", {"T#case": "ERROR"})
                save(folder / "focus-ids.json", {"T#case": "id"})
                save(folder / "focus-errors.json", {"T#case": {"type": "Oops"}})
                (folder / "focus-xml/TEST-x.xml").write_text(
                    '<testsuite><testcase classname="T" name="case"><error>at C.f(C.java:2)</error></testcase></testsuite>'
                )
            self.assertEqual(
                failure_sites(base, first, plan), {("T#case", "C", "f", "C.java", 2)}
            )
            save(first / "paired/focus-ids.json", {"T#case": "changed"})
            self.assertFalse(failure_sites(base, first, plan))
