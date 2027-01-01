"""Exercise both installed Verify adapters against the same frozen expectations."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

from backportx.port import diff
from backportx.setup_tools import home, JUNIT_SHA
from backportx.verify import jdk, save

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parent
EXPECT = json.loads((HERE / "expectations.json").read_bytes())


def java(folder, tools):
    junit = tools / "junit.jar"
    assert hashlib.sha256(junit.read_bytes()).hexdigest() == JUNIT_SHA
    src = folder / "src/main/java"
    tests = folder / "src/test/java/example"
    tests.mkdir(parents=True)
    shutil.copytree(EXAMPLES / "target", src)
    for path in [HERE / "FocusTest.java", EXAMPLES / "tests/LegacyTest.java"]:
        shutil.copy(path, tests)
    classes = folder / "classes"
    name = "example/Window.java"
    subprocess.run(
        [jdk() / "javac", "--release", "17", "-proc:none", "-d", classes, src / name],
        check=True,
    )
    jar = folder / "old.jar"
    subprocess.run(
        [jdk() / "jar", "--create", "--file", jar, "-C", classes, "."], check=True
    )
    env = dict(
        release="17",
        sources=["src/test/java"],
        classpath=["old.jar", str(junit)],
        control=[str(EXAMPLES / "control/FocusTest.java")],
        focus=[str(EXAMPLES / "focus/FocusTest.java")],
        legacy=[str(p) for p in sorted(tests.glob("*.java"))],
    )
    result = {}
    for case in EXPECT:
        required = dict(env)
        if case == "conflict":
            required["legacy"] = [
                *env["legacy"],
                str(EXAMPLES / "tests/SignedRangeTest.java"),
            ]
        if case == "missing_reference":
            # Keep the old classes for ordinary tests but remove the reference archive.
            required["classpath"] = ["classes", str(junit)]
        save(folder / (case + "-env.json"), required)
        result[case] = dict(
            before=str(EXAMPLES / "before"),
            after=str(EXAMPLES / "after"),
            target="src/main/java",
            environment=case + "-env.json",
            target_coverage=str(tools / "coverage.json"),
        )
    return name, (src / name).read_text(), "Math.max(0, end - start)", result


def python(folder, tools):
    name = "window.py"
    old = "def length(start, end):\n    return end - start\n"
    fix = "max(0, end - start)"
    tests = dict(
        control="assert length(2, 2) == 0",
        focus="assert length(5, 2) == 0",
        legacy="assert length(2, 5) == 3",
        conflict="assert length(2, 5) == 3\n    assert length(5, 2) == -3",
    )
    for stage in ("before", "after", "target"):
        (folder / stage).mkdir()
        (folder / stage / name).write_text(
            old.replace("end - start", fix) if stage == "after" else old
        )
    for suite, body in tests.items():
        (folder / suite).mkdir()
        (folder / suite / "test_window.py").write_text(
            "from window import length\n\ndef test_range():\n    " + body + "\n"
        )
    ref = folder / "reference"
    shutil.copytree(folder / "target", ref)
    info = ref / "window-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: window\nVersion: 1\n")
    (info / "WHEEL").write_text(
        "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    subprocess.run(
        [sys.executable, "-m", "wheel", "pack", "reference"], cwd=folder, check=True
    )
    wheel = next(folder.glob("*.whl"))
    result = {}
    for case in EXPECT:
        config = {
            k: k for k in ("before", "after", "target", "control", "focus", "legacy")
        }
        if case == "conflict":
            config["legacy"] = "conflict"
        if case != "missing_reference":
            config.update(
                reference=wheel.name,
                reference_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
            )
        result[case] = config
    return name, old, fix, result


def run(language, folder, prepare, tools, *, extra=()):
    folder.mkdir(parents=True)
    name, old, fix, cases = prepare(folder, tools)
    for case, expected in EXPECT.items():
        source = old.replace(
            "end - start", "end - start + 0" if case == "ineffective" else fix
        )
        patch = folder / (case + ".patch")
        patch.write_text(diff({name: old}, {name: source}))
        config = folder / (case + ".json")
        save(config, cases[case])
        attempts = []
        for i in (1, 2):
            out = folder / f"{case}-{i}"
            p = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "backportx",
                    "verify",
                    "--language",
                    language,
                    "--config",
                    config,
                    "--patch",
                    patch,
                    "--out",
                    out,
                    "--trust-tests",
                    *extra,
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=300,
            )
            data = json.loads(p.stdout)
            save(folder / f"{case}-{i}.json", data)
            print(language, case, i, data["verdict"], flush=True)
            assert p.returncode == expected["exit"] and data["accepted"] is (
                p.returncode == 0
            ), data
            assert data["compiled"] is True and data["schema"] == "backportx.verify/v1"
            assert (
                data["patch_sha256"] == hashlib.sha256(patch.read_bytes()).hexdigest()
            )
            for key in ("verdict", "audit", "rollback"):
                if key in expected:
                    assert data[key] == expected[key], data
            if case == "fixed":
                assert (
                    data["target_fixes"]
                    and not data["blockers"]
                    and not data["legacy_regressions"]
                )
            if expected.get("legacy_regression"):
                assert data["legacy_regressions"] and data["target_fixes"]
            if expected.get("audit_required"):
                assert (
                    data["audit"] != "MATCH"
                    and data["blockers"]
                    and data["target_fixes"]
                )
            assert (
                data["observations_sha256"]
                == hashlib.sha256((out / "observations.json").read_bytes()).hexdigest()
            )
            data.pop("report")
            attempts.append(data)
        assert attempts[0] == attempts[1], attempts


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    parser = argparse.ArgumentParser()
    parser.add_argument("--tools", type=Path, default=home())
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = args.out.resolve()
    root.mkdir(parents=True)
    save(root / "expectations.json", EXPECT)
    for adapter in (python, java):
        run(adapter.__name__, root / adapter.__name__, adapter, args.tools.resolve())
