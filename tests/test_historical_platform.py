"""Historical build profiles must fail closed on ambiguity and input drift."""

import tempfile
from pathlib import Path
import unittest
from zipfile import ZipFile

from backportx.historical_platform import (
    additional,
    build_api,
    inventory,
    missing_packages,
    platform_jar,
)
from backportx.verify import save, sha


class HistoricalPlatforms(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_target_is_not_the_build_jdk(self):
        self.assertEqual(
            build_api("Build-Jdk: 1.8.0_372\r\nBuild-Jdk-Spec: 1.8\r\n", 6), 8
        )
        self.assertEqual(build_api("Build-Jdk: 8\n\nName: other\nBuild-Jdk: 7", 7), 8)
        for raw in [
            "",
            "Build-Jdk: 17",
            "Build-Jdk: 1.6",
            "Build-Jdk: 1.7\nBuild-Jdk-Spec: 1.8",
        ]:
            with self.assertRaises(ValueError):
                build_api(raw, 6)

    def test_signatures_do_not_leak_other_platforms(self):
        db = self.root / "ct.sym"
        with ZipFile(db, "w") as z:
            z.writestr("876/java/lang/Object.sig", b"object")
            z.writestr("8/java.base/java/lang/String.sig", b"wanted")
            z.writestr("9/java.base/java/lang/String.sig", b"new")
        out = self.root / "boot.jar"
        platform_jar(db, 8, out)
        with ZipFile(out) as z:
            self.assertEqual(
                set(z.namelist()), {"java/lang/String.class", "java/lang/Object.class"}
            )
            self.assertEqual(z.read("java/lang/String.class"), b"wanted")
        with ZipFile(db, "a") as z:
            z.writestr("8/java/lang/String.sig", b"other")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            platform_jar(db, 8, self.root / "bad.jar")

    def test_nested_classes_must_match(self):
        ref = self.root / "module.jar"
        dest = self.root / "out"
        dest.mkdir()
        header = bytes.fromhex("cafebabe00000032")
        with ZipFile(ref, "w") as z:
            z.writestr("A.class", header)
            z.writestr("A$Helper.class", header)
        (dest / "A.class").write_bytes(header)
        for contents in [None, header[:-1] + b"3"]:
            if contents:
                (dest / "A$Helper.class").write_bytes(contents)
            with self.assertRaisesRegex(ValueError, "inventory"):
                inventory(ref, dest)
        (dest / "A$Helper.class").write_bytes(header)
        self.assertEqual(len(inventory(ref, dest)), 2)

    def test_dependencies_need_diagnostics_pom_and_lock(self):
        reference = self.root / "reference.jar"
        lock = self.root / "lock.json"
        with ZipFile(reference, "w") as z:
            z.writestr("App.class", b"a")
            z.writestr(
                "META-INF/maven/a/b/pom.xml",
                """<project xmlns="urn:maven"><dependencies>
            <dependency><groupId>x</groupId><artifactId>lib</artifactId><version>1</version></dependency>
            </dependencies></project>""",
            )
        dep = self.root / "lib.jar"
        with ZipFile(dep, "w") as z:
            z.writestr("foo/pkg/Type.class", b"c")

        def pin(coord):
            save(
                lock,
                dict(
                    format="backportx-maven-1",
                    artifacts=[dict(coordinate=coord, path=dep.name, sha256=sha(dep))],
                ),
            )

        gaps = missing_packages(
            "error: package bar does not exist\n  class file for foo.pkg.Type not found"
        )
        self.assertEqual(gaps, {"foo.pkg", "bar"})
        for coord in ["x:other:jar:1", "x:lib:jar:2"]:
            pin(coord)
            self.assertFalse(additional(reference, gaps, lock, []))
        pin("x:lib:jar:1")
        self.assertEqual(additional(reference, gaps, lock, []), [dep.resolve()])
        self.assertFalse(additional(reference, {"bar"}, lock, []))
        with ZipFile(dep, "a") as z:
            z.writestr("App.class", b"b")
        with self.assertRaisesRegex(ValueError, "lock mismatch"):
            additional(reference, gaps, lock, [])
        pin("x:lib:jar:1")
        with self.assertRaisesRegex(ValueError, "shadows"):
            additional(reference, gaps, lock, [])
