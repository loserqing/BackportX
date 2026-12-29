"""Source projection is additive and does not replace existing consumers."""

from types import SimpleNamespace
from unittest import TestCase

from backportx.api_migration import project
from backportx.model import Snapshot, changed, txt


class ApiProjection(TestCase):
    def setUp(self):
        self.path = "src/main/java/p/Label.java"
        self.old = (
            "package p; class Label { private final int tag=1; int old(){return tag;} }"
        )
        self.up = self.old[:-1] + " public int read(){return tag;} }"
        self.history = SimpleNamespace(
            old="old",
            base="up",
            paths={"old": {self.path}},
            find=lambda owner: self.path,
            read=lambda rev, path: getattr(self, rev),
        )
        self.record = dict(
            owner="p.Label",
            method="read",
            status="SAME_READ",
            details=["tag", "old()I"],
            descriptor="()I",
        )

    def run_plan(self, sources=None):
        return project(
            self.history,
            Snapshot(sources or {self.path: self.old}),
            {"p.Label#read()I": self.record},
        )

    def test_preserve_candidate_and_donor(self):
        variant = self.old.replace("int old", "int existing(){return 2;} int old")
        before, after, chosen = self.run_plan({self.path: variant})
        self.assertEqual(changed(before, after), {"p.Label#read()": "added"})
        self.assertEqual(
            txt(after.members["p.Label#read()"].node), "public int read(){return tag;}"
        )
        self.assertEqual(len(chosen), 1)

    def test_no_override(self):
        with self.assertRaisesRegex(ValueError, "unmatched"):
            self.run_plan({self.path: self.up})

    def test_no_state_guess(self):
        for status in (
            "MISSING_STATE",
            "NO_MATCH",
            "AMBIGUOUS",
            "ENVIRONMENT_DRIFT",
            "FIELD_DRIFT",
        ):
            self.record["status"] = status
            with self.assertRaisesRegex(ValueError, "no supported"):
                self.run_plan()

    def test_initializer_changed(self):
        self.old = self.old.replace("tag=1", "tag=3")
        with self.assertRaisesRegex(ValueError, "field declaration"):
            self.run_plan()

    def test_reject_write_or_synchronization(self):
        for declaration in (
            "public int read(){return ++tag;}",
            "public synchronized int read(){return tag;}",
        ):
            self.up = self.old[:-1] + declaration + "}"
            with self.assertRaisesRegex(ValueError, "unsupported"):
                self.run_plan()
