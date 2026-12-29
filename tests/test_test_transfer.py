"""Synthetic fixtures for target-preserving Java diagnostics."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backportx.model import Snapshot, digest
from backportx.repair_evidence import Evidence, transitions, align_regressions
from backportx.precision import next_step
from backportx.semantic_assessment import inventory
from backportx.test_transfer import prune
from backportx.verify import sha


class SliceTest(unittest.TestCase):
    def test_prune_only_javac_rejected_unused_imports(self):
        imports = [
            "import pkg.Dead;",
            "import pkg.Live;",
            "import static pkg.A.used;",
            "import pkg.B.*;",
            "import pkg.Keep;",
            "import static pkg.A.dead;",
        ]
        source = "\n".join(imports + ["class T { Live f; void go() { used(); } }"])
        original = Snapshot({"T.java": source})
        log = "\n".join(f"/x/T.java:{n}: error: unresolved" for n in [1, 2, 3, 4, 6])
        reduced, count = prune(original, [Path("/x/T.java")], log)
        self.assertEqual(count, 2)
        self.assertEqual(
            reduced.sources["T.java"],
            source.replace(imports[0], "").replace(imports[-1], ""),
        )
        self.assertEqual(original.sources["T.java"], source)

    def test_foreign_diagnostic_cannot_delete_import(self):
        snap = Snapshot({"T.java": "import other.F;\nclass T {}"})
        self.assertEqual(
            prune(snap, [Path("/x/T.java")], "/T.java:1: error: missing")[1], 0
        )


class ProbeTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.v = SimpleNamespace(
            root=root,
            libs=[],
            baseline=root / "baseline",
            lock={},
            fingerprint=lambda: {},
        )
        self.classes = root / "classes"
        self.classes.mkdir()
        (self.classes / "T.class").write_bytes(b"frozen")
        lock = root / "acceptance/frozen.json"
        lock.parent.mkdir()
        lock.write_text("{}")
        self.lock = sha(lock)
        jar = root / "candidate/overlay.jar"
        jar.parent.mkdir()
        from zipfile import ZipFile

        with ZipFile(jar, "w") as z:
            z.writestr("Main.class", b"unchanged")
        self.result = dict(accepted=False, status="REVIEW", artifact=sha(jar))
        self.probe = dict(
            mode="NATIVE_SLICE",
            classes="classes",
            inventory={"x": "id"},
            targets={"x": "FAIL"},
            removed=0,
        )
        self.snapshots = [Snapshot({"T.java": "class T {}"})] * 3
        self.data = dict(
            source_ids=[s.id for s in self.snapshots],
            test_digest=digest(inventory(self.classes)),
            probe=self.probe,
            status="INCONCLUSIVE",
            next_step="REVIEW_EVIDENCE",
            signals=[dict(test="x", methods=["ignored"])],
        )
        self.evidence = Evidence(self.v, self.data, self.snapshots, self.lock)

    def test_identity_and_skip_are_blockers(self):
        for rows in [
            {},
            {"x": ("id", "SKIP")},
            {"x": ("other", "PASS")},
            {"x": ("id", "PASS"), "y": ("new", "PASS")},
        ]:
            with self.assertRaises(ValueError):
                transitions(self.probe, rows)

    def test_align_only_stable_exact_identities(self):
        old = {
            "x": ("id", "PASS", None),
            "y": ("other", "PASS", None),
            "z": ("z", "ERROR", {}),
        }
        new = {
            "x": ("id", "FAIL", {}),
            "y": ("other", "ERROR", {}),
            "z": ("z", "ERROR", {}),
        }
        facts = align_regressions(
            self.probe, {"x": ["FAIL", "PASS"]}, old, new, {"y()"}
        )
        self.assertEqual(
            facts, {"x": "SAME_ID_DIFFERENT_OUTCOME", "y": "REMOVED_UPSTREAM"}
        )
        self.assertEqual(
            align_regressions(
                dict(self.probe, inventory={"x": "another"}),
                {"x": ["FAIL", "PASS"]},
                old,
                new,
                set(),
            )["x"],
            "OTHER_LEGACY_REGRESSION",
        )
        with self.assertRaises(ValueError):
            align_regressions(
                self.probe, {}, old, dict(new, x=("drift", "FAIL", {})), set()
            )
        for fact, action in [
            ("SAME_ID_DIFFERENT_OUTCOME", "COMPARE_TEST_EXPECTATIONS"),
            ("REMOVED_UPSTREAM", "REVIEW_REMOVED_TEST"),
        ]:
            self.assertEqual(
                next_step(
                    dict(
                        status="LEGACY_CONFLICT",
                        semantic_replay=dict(legacy_conflicts={fact: 1}),
                    )
                ),
                action,
            )

    def test_stale_sources_rejected(self):
        with self.assertRaises(ValueError):
            Evidence(
                self.v, dict(self.data, source_ids=["stale"]), self.snapshots, self.lock
            )

    def test_class_drift_stops_replay(self):
        (self.classes / "T.class").write_bytes(b"different")
        with self.assertRaises(ValueError):
            self.evidence.check(self.v.root, self.result)

    def test_green_does_not_promote_inconclusive(self):
        with patch(
            "backportx.repair_evidence.repeated",
            return_value={"x": ("id", "PASS", None)},
        ):
            self.evidence.check(self.v.root, self.result)
        self.assertFalse(self.result["accepted"])
        self.assertEqual(
            self.result["semantic_replay"]["transitions"], {"FAIL_TO_PASS": 1}
        )
        self.assertFalse(self.evidence.signals)

    def test_missing_replay_vetoes_green_candidate(self):
        self.result.update(accepted=True, status="FIX_EVIDENCE")
        with patch("backportx.repair_evidence.repeated", return_value={}):
            self.evidence.check(self.v.root, self.result)
        self.assertFalse(self.result["accepted"])
        self.assertEqual(self.result["semantic_replay"]["status"], "UNAVAILABLE")
