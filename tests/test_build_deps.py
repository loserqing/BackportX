"""An explicit verified lock can repair compilation, never supply target classes."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from backportx.audit_environment import reconstruct
from backportx.build_deps import configure, providers, select
from backportx.model import Snapshot
from backportx.verify import Verifier, jdk, settings, sha


class DependencyRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.lock = self.root / "build.json"

    def jar(self, name, files):
        path = self.root / (name + ".jar")
        with ZipFile(path, "w") as z:
            for key, content in files.items():
                z.writestr(key, content)
        return path

    def freeze(self, jars):
        self.lock.write_text(
            json.dumps(
                {
                    "format": "backportx-maven-1",
                    "artifacts": [{"path": p.name, "sha256": sha(p)} for p in jars],
                }
            )
        )

    def test_drift_and_target_substitution_rejected(self):
        ref = self.jar("ref", {"a/A.class": b"a"})
        bad = self.jar("bad", {"META-INF/versions/17/a/A.class": b"a"})
        with self.assertRaisesRegex(ValueError, "shadows reference"):
            providers([bad], ref)
        self.freeze([bad])
        bad.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "lock mismatch"):
            configure({"production": []}, self.lock, self.root / "out")

    def test_ambiguous_class_and_split_packages(self):
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            select({"p.A": {"a", "b"}}, {"p.A"}, "")
        index = {"p.A": {"a"}, "p.B": {"b"}}
        self.assertFalse(select(index, set(), "error: package p does not exist"))
        self.assertEqual(select(index, set(), "class file for p.A not found"), {"a"})

    def test_real_rebuild_is_isolated_and_missing_source_still_vetoes(self):
        src = self.root / "src/main/java/a/A.java"
        src.parent.mkdir(parents=True)
        src.write_text("package a; public class A { public b.B value; }")
        dep = self.root / "B.java"
        dep.write_text("package b; public class B {}")
        classes = self.root / "compiled"
        subprocess.run(
            [jdk() / "javac", "--release", "17", "-d", classes, dep, src], check=True
        )
        jar = self.jar("dep", {"b/B.class": (classes / "b/B.class").read_bytes()})
        unused = self.jar("spare", {"note": b"irrelevant"})
        self.freeze([jar, unused])
        tests = self.root / "src/test/java"
        tests.mkdir(parents=True)
        target = Snapshot({"a/A.java": src.read_text()})
        raw = {"a/A.class": (classes / "a/A.class").read_bytes()}
        for case in ("unassisted", "complete", "partial"):
            if case == "partial":
                raw["a/Absent.class"] = raw["a/A.class"]
            ref = self.jar(case, raw)
            out = self.root / case
            out.mkdir()
            cfg = settings(
                {"release": "17", "classpath": [ref.name], "sources": [str(tests)]},
                self.root,
            )
            if case != "unassisted":
                configure(cfg, self.lock, out)
            v = Verifier(cfg, out)
            result = reconstruct(v, target)
            self.assertEqual(v.libs, [ref])
            self.assertEqual(v.cfg["classpath"], [ref])
            if case == "unassisted":
                self.assertIsNone(v.reconstruction)
                continue
            self.assertIn(
                "selected_count",
                result["dependency_recovery"],
                (result, (out / "historical-environment/jdeps.log").read_text()[:400]),
            )
            self.assertEqual(result["dependency_recovery"]["selected_count"], 1)
            self.assertEqual(result["compiled"], 1)
            self.assertEqual(result["status"] == "REBUILT", case == "complete", result)
            self.assertEqual(v.reconstruction is not None, case == "complete")
