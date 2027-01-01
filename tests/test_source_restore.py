import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from backportx import source_restore
from backportx.model import Snapshot, digest
from backportx.native_build import inventory
from backportx.verify import jdk, load, save, sha


class ReleaseRestore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name).resolve()
        self.release = self.d / "release"
        self.module = self.release / "lib"
        self.old = self.d / "original"
        (self.old / "src/main/java/p").mkdir(parents=True)
        (self.old / "src/test/java").mkdir(parents=True)
        src = "package p; public class Value {}"
        (self.old / "src/main/java/p/Value.java").write_text(src)
        self.target = Snapshot({"p/Value.java": src})
        shutil.copytree(self.old, self.module)
        (self.module / "src/main/kotlin").mkdir()
        (self.module / "src/main/kotlin/More.kt").write_text("class More")
        (self.release / "settings.gradle").write_text("include 'lib'")
        self.tools = self.d / "tools"
        self.tool = self.tools / "gradle-8.1/bin/gradle"
        self.tool.parent.mkdir(parents=True)
        self.tool.touch(mode=0o755)
        wrapper = self.release / "gradle/wrapper/gradle-wrapper.properties"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text(
            "distributionUrl=https://services.gradle.org/distributions/gradle-8.1-bin.zip\n"
        )
        (self.d / "cache").mkdir()
        self.jar = self.d / "old.jar"
        with ZipFile(self.jar, "w") as z:
            z.writestr("p/Value.class", b"ref")
            z.writestr("More.class", b"extra")
        self.cfg = dict(
            classpath=[self.jar], sources=[self.old / "src/test/java"], production=[]
        )
        self.out = self.d / "output/initial"
        self.out.mkdir(parents=True)
        self.v = SimpleNamespace(root=self.out, bin=jdk(), cfg=self.cfg)
        self.manifest = self.d / "restore.json"
        self.pin()

    def pin(self):
        save(
            self.manifest,
            dict(
                root="release",
                cache="cache",
                tools="tools",
                source_sha256=digest(inventory(self.release)),
                reference_sha256=sha(self.jar),
            ),
        )

    def prepare(self):
        with patch.object(
            source_restore, "reference_sources", return_value=["More.kt"]
        ):
            source_restore.prepare(self.v, self.target, self.manifest)

    def test_pinned_superset_and_wrapper(self):
        self.prepare()
        result = load(self.out / "source-check.json")
        self.assertEqual(result["missing_source_files"], ["More.kt"])
        self.assertEqual(self.cfg["restored_module"], self.module)
        self.assertEqual(self.cfg["native"]["tool"], self.tool)
        self.assertEqual(self.cfg["classpath"], [self.jar])
        self.assertFalse((self.old / "src/main/kotlin").exists())

    def test_reject_changed_or_added_java_even_if_pinned(self):
        for name in ("Other.java", "Value.java"):
            path = self.module / "src/main/java/p" / name
            path.write_text("class Other {}")
            self.pin()
            with self.assertRaisesRegex(ValueError, "exact Java tree"):
                self.prepare()
            path.unlink()

    def test_reject_checkout_or_reference_drift(self):
        (self.release / "settings.gradle").write_text("different")
        with self.assertRaisesRegex(ValueError, "source drift"):
            self.prepare()
        self.pin()
        with ZipFile(self.jar, "a") as z:
            z.writestr("note", "different")
        with self.assertRaisesRegex(ValueError, "reference drift"):
            self.prepare()

    def test_duplicate_matching_module_rejected(self):
        shutil.copytree(self.module, self.release / "twin")
        self.pin()
        with self.assertRaisesRegex(ValueError, "uniquely match"):
            self.prepare()

    def test_tool_pin_and_maven_discovery(self):
        (self.tools / "gradle-8.1").rename(self.tools / "gradle-8.2")
        with self.assertRaisesRegex(ValueError, "wrapper"):
            self.prepare()
        (self.release / "settings.gradle").unlink()
        (self.release / "pom.xml").touch()
        mvn = self.tools / "apache-maven-3.9.8/bin/mvn"
        mvn.parent.mkdir(parents=True)
        mvn.touch(mode=0o755)
        self.pin()
        self.prepare()
        self.assertEqual(self.cfg["native"]["tool"], mvn)
