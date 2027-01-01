"""Check binding discovery and review against the existing strict fixtures."""

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from backportx.api_binding import generate
from backportx.port import diff

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "strict"))
import check as strict


class Discovery(unittest.TestCase):
    def prepare(self, adapter):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        name, old, fix, cases = adapter(self.root, strict.home())
        self.language = adapter.__name__
        cfg = cases["fixed"]
        strict.save(self.root / "config.json", cfg)
        self.paths = {
            k: self.root / v
            for k, v in cfg.items()
            if k
            in (
                "before",
                "after",
                "target",
                "focus",
                "control",
                "legacy",
                "environment",
            )
        }
        self.patch = self.root / "change.patch"
        self.patch.write_text(
            diff({name: old}, {name: old.replace("end - start", fix)})
        )
        self.args = SimpleNamespace(
            language=self.language, behavior=HERE / "range.json"
        )

    def cli(self, command, folder, *flags, code=0):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "backportx",
                command,
                "--language",
                self.language,
                "--config",
                self.root / "config.json",
                "--out",
                self.root / folder,
                "--behavior",
                self.args.behavior,
                "--json",
                "--trust-tests",
                *flags,
            ],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def replay(self, adapter):
        self.prepare(adapter)
        review = self.cli("bind", "review")
        self.assertEqual(review["status"], "READY_FOR_REVIEW")
        self.assertEqual(
            json.loads(Path(review["binding"]).read_bytes()),
            json.loads((HERE / f"{self.language}.json").read_bytes()),
        )
        pin = hashlib.sha256(Path(review["evidence"]).read_bytes()).hexdigest()
        self.assertEqual(pin, review["mapping_sha256"])
        flags = ["--patch", self.patch, "--auto-bind", "--require-mapping-sha256"]
        result = self.cli("verify", "accepted", *flags, pin)
        self.assertTrue(result["accepted"] and result["rollback"])
        self.assertEqual(result["audit"], "MATCH")
        self.assertEqual(result["behavior"]["mapping_sha256"], pin)
        self.assertEqual(result["behavior"]["status"], "VERIFIED")
        blocked = self.cli("verify", "refused", *flags, "0" * 64, code=4)
        self.assertFalse(blocked["accepted"])
        self.assertFalse((self.root / "refused/mapping/binding.json").exists())

    def test_java(self):
        self.replay(strict.java)

    def test_python(self):
        self.replay(strict.python)

    def test_java_overload_collision(self):
        self.prepare(strict.java)
        target = self.paths["target"] / "example/Window.java"
        target.write_text(
            target.read_text().replace(
                "class Window {",
                "class Window { public static long length(long l, long r) { return r-l; }",
            )
        )
        with self.assertRaisesRegex(ValueError, "ambiguous Java overload"):
            generate(self.args, self.root, self.paths)

    def test_python_evidence_drift(self):
        self.prepare(strict.python)
        bound = generate(self.args, self.root, self.paths)
        test = self.paths["legacy"] / "test_window.py"
        test.write_text(test.read_text() + "\n# changed\n")
        with self.assertRaisesRegex(ValueError, "source or test drift"):
            bound.check()

    def test_python_ambiguous_inputs(self):
        self.prepare(strict.python)
        source = self.paths["target"] / "window.py"
        original = source.read_text()
        source.write_text(original.replace("(start, end)", "(end, start)"))
        with self.assertRaisesRegex(ValueError, "argument names or order"):
            generate(self.args, self.root, self.paths)
        source.write_text(original)
        for stage in ("before", "after", "target"):
            (self.paths[stage] / "other.py").write_bytes(
                (self.paths[stage] / "window.py").read_bytes()
            )
        with self.assertRaisesRegex(ValueError, "found 2"):
            generate(self.args, self.root, self.paths)

    def test_missing_or_shadowed_witness(self):
        self.prepare(strict.python)
        test = self.paths["focus"] / "test_window.py"
        for text in (
            (self.paths["control"] / test.name).read_text(),
            test.read_text().replace("test_range()", "test_range(length)"),
            test.read_text().replace("test_range()", "helper()"),
        ):
            with self.subTest(text=text):
                test.write_text(text)
                with self.assertRaisesRegex(ValueError, "no statically traceable"):
                    generate(self.args, self.root, self.paths)


if __name__ == "__main__":
    unittest.main()
