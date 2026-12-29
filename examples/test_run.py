"""Exercise the installed CLI using a local JUnit Platform Console standalone jar."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile
from backportx.verify import jdk


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("junit", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        w = Path(tmp)
        subprocess.run(
            [
                jdk() / "javac",
                "-proc:none",
                "-d",
                w / "old",
                root / "target/example/Window.java",
            ],
            check=True,
        )
        cfg = dict(
            classpath=[str(w / "old"), str(args.junit.resolve())],
            focus=[str(root / "tests/FocusTest.java")],
            legacy=[str(root / "tests/LegacyTest.java")],
        )
        (w / "environment.json").write_text(json.dumps(cfg))
        subprocess.run(
            [
                "backportx",
                "port",
                "--before",
                root / "before",
                "--after",
                root / "after",
                "--target",
                root / "target",
                "--out",
                w / "out",
                "--verify",
                w / "environment.json",
                "--trust-tests",
            ],
            check=True,
            cwd=w,
        )
        if json.loads((w / "out/report.json").read_bytes())["status"] != "FIX_EVIDENCE":
            raise SystemExit("Expected regression evidence")


if __name__ == "__main__":
    main()
