"""Compatibility entry point for the single-tool installer."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from backportx.setup_tools import JAPICMP, JAPICMP_SHA, install

parser = argparse.ArgumentParser()
parser.add_argument(
    "jar", nargs="?", type=Path, help="local fat JAR, otherwise Maven Central"
)
args = parser.parse_args()
try:
    print(install("japicmp.jar", JAPICMP, JAPICMP_SHA, args.jar))
except (OSError, ValueError) as exc:
    raise SystemExit(str(exc)) from exc
