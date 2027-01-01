"""Run against filesystems that reject a second mkdir even with exist_ok."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backportx import witness
from backportx.model import Snapshot


class RollbackDirectories(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.before = Snapshot({"A.java": "class A { int value() { return 1; } }"})
        self.after = Snapshot({"A.java": "class A { int value() { return 2; } }"})
        self.key = next(iter(self.before.members))
        self.verifier = Mock(libs=[])
        self.verifier.suite.return_value = {"status": "COMPLETE"}

    def probe(self, *, stale=False):
        def compile_trial(v, root, label, sources):
            folder = root / label
            folder.mkdir()
            if stale:
                (folder / "repeat").mkdir()
            return {"compiled": True}

        original = Path.mkdir

        def exclusive(path, mode=0o777, parents=False, exist_ok=False):
            return original(path, mode, parents, exist_ok=False)

        with (
            patch.object(Path, "mkdir", exclusive),
            patch("backportx.migration.compile_trial", compile_trial),
            patch(
                "backportx.rollback_dependencies.restore",
                side_effect=lambda v, root, label, snap, projected, key: (
                    projected,
                    [],
                ),
            ),
            patch.object(witness, "suite", return_value={}),
            patch.object(witness, "observe", return_value={"status": "OBSERVED"}),
        ):
            return witness.probe_bodies(
                self.verifier,
                self.root,
                {},
                self.before,
                self.after,
                {"existing": [self.key]},
            )

    def test_compile_owns_folder_and_both_replays_still_run(self):
        self.assertEqual(self.probe()[self.key]["status"], "OBSERVED")
        folder = self.root / "body-0"
        calls = self.verifier.suite.call_args_list
        self.assertEqual([c.args[0] for c in calls], [folder, folder / "repeat"])
        self.assertTrue((folder / "repeat").is_dir())

    def test_stale_repeat_is_not_reused(self):
        with self.assertRaises(FileExistsError):
            self.probe(stale=True)

    def test_failed_replay_is_not_evidence(self):
        self.verifier.suite.return_value = {"status": "TEST_COMPILE_ERROR"}
        self.assertEqual(self.probe()[self.key]["status"], "RESTORE_UNAVAILABLE")
