"""Native builders supply a candidate history, never an acceptance decision."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from backportx import native_build as native
from backportx.verify import jdk


class NativeHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.checkout = self.base / "old project"
        self.module = self.checkout / "component"
        self.source = self.module / "src/main/java/demo"
        self.source.mkdir(parents=True)
        (self.source / "Value.java").write_text("package demo; class Value {}")
        self.old = self.base / "frozen"
        shutil.copytree(self.module, self.old)
        self.cache = self.base / "cache"
        self.cache.mkdir()
        self.out = self.base / "out"
        self.out.mkdir()
        self.config = self.base / "build.json"
        self.binary = bytes.fromhex("cafebabe0000003d")
        self.target = "demo/Value.class"

    def worker(self, name="gradle", **kwargs):
        tool = self.base / name
        tool.touch()
        tool.chmod(0o755)
        opts = dict(
            root=self.checkout.name, module="component", tool=name, cache="cache"
        )
        self.config.write_text(json.dumps({**opts, **kwargs}))
        config = native.configure(self.config, self.out)
        spec = dict(module=self.old, expected={self.target}, releases={self.target: 17})
        return SimpleNamespace(bin=jdk(), cfg={"native": config, "rebuild": spec})

    def test_reactor_offline_commands(self):
        for tool, flag, goal in [
            ("gradle", "--offline", "jar"),
            ("mvn", "-o", "package"),
        ]:
            args, _ = native.command(self.worker(tool).cfg["native"])
            self.assertIn(flag, args)
            self.assertIn(goal, args)
            self.assertIn("clean", args)
            self.assertTrue(any("component" in a for a in args))
            self.assertFalse(any("skip" in a.lower() for a in args))

    def test_refuse_implicit_command_or_escaping_paths(self):
        for kwargs in [
            dict(module=".."),
            dict(artifact="../artifact.jar"),
            dict(command="run"),
            dict(tool="sh"),
        ]:
            with (
                self.subTest(kwargs=kwargs),
                self.assertRaises((ValueError, FileNotFoundError)),
            ):
                self.worker(**kwargs)
        (self.checkout / "linked").symlink_to(self.old)
        with self.assertRaisesRegex(ValueError, "external project link"):
            self.worker()

    def test_refuse_mismatched_source_before_build(self):
        (self.source / "Value.java").write_text("package demo; class Value { int i; }")
        runner = self.worker()
        with (
            patch.object(native.subprocess, "run") as call,
            self.assertRaisesRegex(ValueError, "differs"),
        ):
            native.rebuild(runner, self.out)
        call.assert_not_called()

    def test_refuse_build_input_drift(self):
        runner = self.worker()
        (self.checkout / "settings.gradle").write_text("// different")
        with self.assertRaisesRegex(ValueError, "checkout changed"):
            native.rebuild(runner, self.out)

    def test_refuse_ambiguous_archives(self):
        for name, entry in [
            ("lib.jar", self.target),
            ("sources.jar", "demo/Value.java"),
        ]:
            with ZipFile(self.out / name, "w") as jar:
                jar.writestr(entry, self.binary)
        self.assertEqual(
            native.select_jar(self.out, None, {self.target}).name, "lib.jar"
        )
        shutil.copy(self.out / "lib.jar", self.out / "copy.jar")
        with self.assertRaises(ValueError):
            native.select_jar(self.out, None, {self.target})
        with self.assertRaises(ValueError):
            native.select_jar(self.out, "sources.jar", {self.target})

    def test_reference_cannot_replace_failed_build(self):
        runner = self.worker()
        with (
            patch.object(
                native.subprocess, "run", return_value=SimpleNamespace(returncode=1)
            ),
            self.assertRaisesRegex(ValueError, "native build failed"),
        ):
            native.rebuild(runner, self.out)
        self.assertFalse((self.out / "classes").exists())

    def test_reject_wrong_bytecode_level_in_successful_build(self):
        runner = self.worker("mvn")

        def build(cmd, *, cwd, **kwargs):
            output = cwd / "component/target"
            output.mkdir()
            with ZipFile(output / "component.jar", "w") as jar:
                jar.writestr(self.target, bytes.fromhex("cafebabe00000034"))
            return SimpleNamespace(returncode=0)

        with (
            patch.object(native.subprocess, "run", side_effect=build),
            self.assertRaisesRegex(ValueError, "versions differ"),
        ):
            native.rebuild(runner, self.out)

    def test_reject_active_multi_release_and_invalid_entries(self):
        for n, entry in enumerate(
            ("META-INF/versions/17/demo/Value.class", "../Value.class")
        ):
            with ZipFile(self.out / "sample.jar", "w") as jar:
                jar.writestr(entry, self.binary)
            with self.assertRaises(ValueError):
                native.unpack(self.out / "sample.jar", self.out / str(n), 17)
