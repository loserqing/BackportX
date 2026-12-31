"""The optional reduction is a separate claim about a separate patch."""

import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backportx.external import apply_sources
from backportx.minimal import extract, partition, project
from backportx.model import Snapshot, changed
from backportx.port import diff

FIX, EXTRA = "X#f()", "X#g()"


def report():
    return dict(
        status="HISTORICAL_REVIEW",
        accepted=False,
        historical_acceptance=dict(
            blockers=["change_not_proven"],
            original=dict(accepted=True),
            unsupported={EXTRA: "EXECUTED_NO_DIFFERENCE"},
            body_replay={FIX: dict(status="CONFIRMED", matched=["case"])},
        ),
        historical_audit=dict(status="MATCH"),
        precision=dict(
            fixed=["case"], rollback=True, rollback_evidence=dict(status="EXACT")
        ),
        contract=dict(kind="REPAIR", existing=[FIX, EXTRA]),
        attribution=dict(
            members={
                FIX: dict(role="FIX_WITNESS"),
                EXTRA: dict(
                    kind="method",
                    role="INCIDENTAL_TO_OBSERVED_FIX",
                    sources=["s1", "s2", "s3", "s4"],
                    observations=["failed", "passed", "failed", "passed"],
                ),
            }
        ),
    )


def source(value, extra, field=""):
    return Snapshot(
        {
            "X.java": f"class X {{ {field} int f(){{ return {value}; }} int g(){{ return {extra}; }} }}\n"
        }
    )


class Minimal(unittest.TestCase):
    def test_method_reduction_round_trips_without_copying_upstream_context(self):
        base, edited = source(1, 2), source(3, 4)
        new = project(base, edited, *partition(report()))
        self.assertEqual(new.id, source(3, 2).id)
        self.assertEqual(changed(base, new), {FIX: "modified"})
        patch_bytes = diff(base.sources, new.sources).encode()
        self.assertEqual(apply_sources(base.sources, patch_bytes), new.sources)
        self.assertEqual(
            apply_sources(new.sources, patch_bytes, reverse=True), base.sources
        )

    def test_blocks_omitted_state_or_header(self):
        base = source(1, 2)
        edit = source(3, 4)
        for changed_source in [
            source(3, 4, "int count;"),
            Snapshot(
                {"X.java": edit.sources["X.java"].replace("int g", "static int g")}
            ),
            Snapshot({"X.java": "import java.util.List;\n" + edit.sources["X.java"]}),
            Snapshot(
                {"X.java": edit.sources["X.java"].replace("class X", "final class X")}
            ),
        ]:
            with self.assertRaises(ValueError):
                project(base, changed_source, [FIX], [EXTRA])

    def test_must_have_no_other_blockers(self):
        for field, delta in [
            ("historical_acceptance", dict(conflicts=["regression"])),
            ("historical_acceptance", dict(blockers=["state_change_unproven"])),
            ("historical_audit", dict(status="REVIEW")),
            ("precision", dict(fixed=["case", "other"])),
            ("precision", dict(rollback=False)),
            ("contract", dict(kind="MIXED")),
        ]:
            data = report()
            data[field].update(delta)
            with self.assertRaises(ValueError):
                partition(data)

    def test_counterfactuals_must_agree_in_both_directions(self):
        for delta in [
            dict(role="INTERACTING_CHANGE"),
            dict(kind="field"),
            dict(observations=["A", "B", "A", "A"]),
            dict(sources=["s"] * 4),
        ]:
            data = report()
            data["attribution"]["members"][EXTRA].update(delta)
            with self.assertRaises(ValueError):
                partition(data)

    def test_scoped_success_cannot_promote_full_or_parent(self):
        parent = report()
        a, b = source(1, 2), source(3, 4)
        parent["contract"]["upstream"] = [a.id, b.id]
        original = copy.deepcopy(parent)
        sub = SimpleNamespace(patch_sha256="original")
        full = dict(parent, candidate=source(3, 2).id)
        full["historical_acceptance"] = dict(
            full["historical_acceptance"], conflicts=[]
        )
        scoped = dict(
            full,
            contract=dict(existing=[FIX], upstream=[a.id, source(3, 2).id]),
            accepted=True,
            status="FIX_EVIDENCE",
        )
        with (
            TemporaryDirectory() as temp,
            patch("backportx.minimal.attempt", side_effect=[full, scoped]) as runs,
            patch("backportx.minimal.comparable"),
            patch("backportx.minimal.probe", return_value=({"ok": True}, "hash")),
            patch("backportx.minimal.rollback_suite", return_value={"ok": True}),
        ):
            item = extract(
                sub, Path(temp), SimpleNamespace(root=Path(temp)), parent, a, b, a, b
            )
            self.assertEqual(runs.call_count, 2)
            self.assertEqual(item["status"], "SCOPED_EVIDENCE_ONLY")
            self.assertFalse(item["accepted"] or item["release"])
            self.assertEqual(parent, original)

    def test_unrelated_failure_does_not_start_an_attempt(self):
        data = report()
        data["status"] = "LEGACY_CONFLICT"
        with patch("backportx.minimal.attempt") as runs:
            item = extract(None, None, None, data, None, None, None, None)
            self.assertFalse(item["accepted"])
            runs.assert_not_called()
