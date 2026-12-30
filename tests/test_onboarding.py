"""Exercise the user-facing commands without network or live projects."""

import io
import json
import os
import shlex
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from backportx import onboarding, setup_tools
from backportx.cli import main
from backportx.summary import render
from backportx.toolchain import digest


def invoke(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(map(str, args)))
    return code, out.getvalue(), err.getvalue()


class Onboarding(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve() / "project with spaces"
        self.root = root
        for name, number in (("before", 1), ("after", 2), ("old", 1)):
            for kind in ("main", "test"):
                folder = root / name / "src" / kind / "java" / "example"
                folder.mkdir(parents=True)
                if kind == "main":
                    (folder / "A.java").write_text(
                        "package example; class A { int n(){return %s;} }" % number
                    )
                else:
                    (folder / "ATest.java").write_text(
                        "package example; class ATest {} // %s" % number
                    )
        self.classes = root / "old/target/classes/example"
        self.classes.mkdir(parents=True)
        (self.classes / "A.class").write_bytes(bytes.fromhex("cafebabe00000034"))
        self.jar = root / "junit.jar"
        with ZipFile(self.jar, "w") as jar:
            jar.writestr("org/junit/platform/console/ConsoleLauncher.class", b"fixture")
        self.cfg = root / "input/config.json"
        self.args = [
            "init",
            "--before",
            root / "before",
            "--after",
            root / "after",
            "--target",
            root / "old",
            "--config",
            self.cfg,
            "--out",
            root / "result",
        ]
        for mock in (
            patch.object(onboarding, "jdk", return_value=root),
            patch.object(onboarding, "home", return_value=root),
            patch("backportx.verify.japicmp_path", return_value=self.jar),
            patch.object(onboarding, "JAPICMP_SHA", digest(self.jar)),
            patch.object(onboarding, "JUNIT_SHA", digest(self.jar)),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_relative_config_and_quoted_command(self):
        f = self.root / "deps.txt"
        f.write_text("junit.jar" + os.pathsep + "junit.jar\n")
        code, text, err = invoke(*self.args, "--classpath-file", f)
        self.assertEqual((code, err), (0, ""))
        data = json.loads(self.cfg.read_text())
        self.assertEqual(data["classpath"], ["../old/target/classes", "../junit.jar"])
        self.assertIn("Java 8", text)
        for suite, path in [
            ("focus", "after"),
            ("legacy", "old"),
            ("control", "before"),
        ]:
            self.assertEqual(
                data[suite], [f"../{path}/src/test/java/example/ATest.java"]
            )
        cmd = shlex.split(text.splitlines()[-1])
        self.assertEqual(cmd[cmd.index("--verify") + 1], str(self.cfg))
        self.assertIn("--summary", cmd)
        self.assertFalse((self.root / "result").exists())
        self.assertEqual(invoke("doctor", "--verify", self.cfg)[0], 0)
        self.assertEqual(invoke(*self.args)[0], 4)
        self.assertEqual(json.loads(self.cfg.read_text()), data)

    def test_ambiguous_build_outputs(self):
        extra = self.root / "old/build/classes/java/main"
        extra.mkdir(parents=True)
        (extra / "A.class").touch()
        self.assertIn("--classes", invoke(*self.args)[2])
        self.assertFalse(self.cfg.exists())

    def test_wrong_old_classes(self):
        (self.classes / "A.class").rename(self.classes / "B.class")
        self.assertIn("missing original class", invoke(*self.args)[2])
        self.assertFalse(self.cfg.exists())

    def test_ambiguous_tests_need_explicit_selection(self):
        (self.root / "after/src/test/java/OtherTest.java").touch()
        self.assertIn("2 changed test files", invoke(*self.args)[2])
        self.assertFalse(self.cfg.exists())

    def test_missing_control_not_silently_fabricated(self):
        (self.root / "before/src/test/java/example/ATest.java").unlink()
        self.assertIn("--control", invoke(*self.args)[2])
        opts = [
            *self.args,
            "--focus",
            self.root / "after/src/test/java/example/ATest.java",
            "--legacy",
            self.root / "old/src/test/java/example/ATest.java",
        ]
        self.assertIn("--control", invoke(*opts, "--historical-acceptance")[2])
        self.assertIn("no control", invoke(*opts)[1])
        self.assertEqual(json.loads(self.cfg.read_text())["control"], [])

    def test_missing_coverage_detected_before_creating_config(self):
        self.assertIn("--coverage", invoke(*self.args, "--historical-acceptance")[2])
        self.assertFalse(self.cfg.exists())

    def test_bad_junit_rejected(self):
        self.jar.write_bytes(b"invalid")
        with patch.object(onboarding, "JAPICMP_SHA", digest(self.jar)):
            self.assertIn("unverified JUnit", invoke(*self.args)[2])
        self.assertFalse(self.cfg.exists())

    def test_offline_install_is_idempotent_and_checks_inputs(self):
        source = self.root / "local"
        source.mkdir()
        for name in ["japicmp.jar", "junit.jar"]:
            (source / name).write_bytes(self.jar.read_bytes())
        dest = self.root / "installed"
        with (
            patch.object(setup_tools, "home", return_value=dest),
            patch.object(setup_tools, "urlopen", side_effect=AssertionError),
            patch.object(setup_tools, "JAPICMP_SHA", digest(self.jar)),
            patch.object(setup_tools, "JUNIT_SHA", digest(self.jar)),
        ):
            for _ in range(2):
                self.assertEqual(invoke("setup", "--from-dir", source)[0], 0)
            (source / "junit.jar").write_bytes(b"bad")
            self.assertIn("SHA-256", invoke("setup", "--from-dir", source)[2])
            self.assertEqual((dest / "junit.jar").read_bytes(), self.jar.read_bytes())
            (dest / "japicmp.jar").write_bytes(b"other")
            self.assertIn("overwrite", invoke("setup", "--from-dir", source)[2])

    def test_summary_preserves_port_reports_exit_and_inputs(self):
        src = self.root
        args = [
            "port",
            "--before",
            src / "before/src/main/java",
            "--after",
            src / "after/src/main/java",
            "--target",
            src / "old/src/main/java",
        ]
        a, b = src / "draft", src / "summary"
        code, out, _ = invoke(*args, "--out", a)
        result = json.loads(out)
        self.assertEqual(code, 0)
        self.assertFalse(result["accepted"])
        code2, summary, _ = invoke(*args, "--out", b, "--summary")
        self.assertEqual(code, code2)
        self.assertEqual(json.loads((b / "report.json").read_text()), result)
        self.assertEqual(
            (a / "candidate.patch").read_bytes(), (b / "candidate.patch").read_bytes()
        )
        self.assertIn("Draft only", summary)
        self.assertEqual(invoke("show", b)[1], summary)
        code, _, err = invoke(*args, "--out", b, "--summary")
        self.assertEqual(code, 4)
        self.assertIn("new --out", err)
        self.assertNotIn("candidate.patch", err)
        self.assertIn(
            "trust",
            invoke(*args, "--out", src / "c", "--summary", "--verify", self.cfg)[2],
        )

    def test_partial_evidence_never_promotes(self):
        d = dict(
            status="HISTORICAL_REVIEW",
            accepted=False,
            release=False,
            focus=dict(counts={"PASS": 2}),
            historical_acceptance=dict(
                blockers=["change_not_proven"],
                unsupported={"C#unused()": "NOT_EXERCISED"},
            ),
        )
        text = render(d)
        for expected in [
            "checks: no",
            "2/2",
            "NOT_EXERCISED",
            "C#unused()",
            "change_not_proven",
        ]:
            self.assertIn(expected, text)

    def test_compile_log_hint(self):
        log = self.root / "baseline/focus-compile.log"
        log.parent.mkdir()
        log.write_text(
            "warning: something\nT.java:3: error: package abc does not exist\n"
        )
        text = render(
            dict(
                status="FOCUS_UNVERIFIED",
                baseline=dict(focus=dict(status="TEST_COMPILE_ERROR")),
            ),
            self.root,
        )
        self.assertIn("package abc", text)
        self.assertIn(str(log), text)
