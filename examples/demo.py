"""Run three trusted, local Window examples through the installed BackportX CLI."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import urllib.request

from backportx.verify import jdk
from backportx.setup_tools import CENTRAL, JUNIT, JUNIT_SHA, home

ROOT = Path(__file__).resolve().parent


def run(name, expected, output, jar, work):
    target = ROOT / ("already" if name == "already" else "target")
    classes = work / "classes"
    subprocess.run([jdk() / "javac", "-proc:none", "-d", classes,
                    target / "example/Window.java"], check=True)
    legacy = ["LegacyTest.java"]
    if name == "conflict":
        legacy.append("SignedRangeTest.java")
    config = work / "environment.json"
    config.write_text(json.dumps({
        "classpath": [str(classes), str(jar)],
        "control": [str(ROOT / "control/FocusTest.java")],
        "focus": [str(ROOT / "focus/FocusTest.java")],
        "legacy": [str(ROOT / "tests" / file) for file in legacy],
    }))
    command = ["backportx", "port", "--before", ROOT / "before",
               "--after", ROOT / "after", "--target", target, "--out", output,
               "--verify", config, "--trust-tests"]
    if name == "already":
        command.append("--assess-only")
    result = subprocess.run(command, cwd=work, stdout=subprocess.PIPE, text=True)
    report = output / "report.json"
    if not report.exists():
        raise SystemExit(result.stdout or f"{name} produced no report")
    data = json.loads(report.read_bytes())
    status = data["status"]
    print(f"{name:10} {status}", flush=True)
    accept = name == "fix"
    if (status != expected or data["accepted"] is not accept or data["release"]
            or result.returncode != (0 if accept else 3)):
        raise SystemExit(f"Unexpected result. Inspect {report}")
    if data["model_calls"] != 0:
        raise SystemExit("Expected a local run")
    if name == "already":
        proof = data["applicability"]
        if not proof["stable_target_pass"] or proof["exact_postimage"] or proof["blockers"]:
            raise SystemExit("Expected a stable, distinct target with passing tests")
        if (output / "candidate.patch").exists():
            raise SystemExit("Unexpected patch during assessment")
        print("           target passes before any edits", flush=True)
        return
    checks = data["checks"]
    fixed = len(checks["focus"]["fixed"])
    lost = len(checks["legacy"]["regressions"])
    if (fixed, lost) != (1, int(name == "conflict")) or data["api"] != "OK":
        raise SystemExit(f"Unexpected test transitions. Inspect {report}")
    if not (output / "candidate.patch").is_file():
        raise SystemExit("Missing candidate patch")
    print(f"           assertions fixed: {fixed}    legacy regressions: {lost}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--junit", type=Path, help="local JUnit Console standalone 1.11.4")
    source.add_argument("--download", action="store_true", help="fetch JUnit from Maven Central")
    parser.add_argument("--out", type=Path, default=Path("out/demo"))
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new --out directory to preserve earlier evidence.")
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        jar = base / "junit.jar"
        if args.download:
            with urllib.request.urlopen(CENTRAL + JUNIT, timeout=90) as response:
                jar.write_bytes(response.read())
        else:
            installed = args.junit or home() / "junit.jar"
            if not installed.is_file():
                parser.error("Run backportx setup --download or pass --junit PATH.")
            jar.write_bytes(installed.read_bytes())
        if hashlib.sha256(jar.read_bytes()).hexdigest() != JUNIT_SHA:
            raise SystemExit("Unexpected JUnit Console SHA-256")
        args.out.mkdir(parents=True)
        print("Window.length(5, 2)    upstream changes -3 to 0", flush=True)
        for name, expected in [("fix", "FIX_EVIDENCE"), ("conflict", "LEGACY_CONFLICT"),
                               ("already", "TARGETS_ALREADY_PASS")]:
            work = base / name
            work.mkdir()
            run(name, expected, args.out.resolve() / name, jar, work)
    print(f"3 outcomes verified    {args.out}/")


if __name__ == "__main__":
    main()
