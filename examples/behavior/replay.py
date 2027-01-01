"""Replay approved proposals through the installed CLI with frozen strict expectations."""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "strict"))
import check as strict


def challenge(language, folder):
    """A correct patch must still be held when the proposed oracle is wrong."""
    for index, role in enumerate(("repair", "preserve")):
        proposal = json.loads((HERE / "range.json").read_bytes())
        clause = proposal["clauses"][index]
        assert clause["kind"] == role
        clause["cases"][0]["expect"]["returns"] = -9
        path = folder / f"incorrect-{role}.json"
        strict.save(path, proposal)
        spec = json.loads((HERE / (language + ".json")).read_bytes())
        spec["proposal_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        binding = folder / f"incorrect-{role}-binding.json"
        strict.save(binding, spec)
        output = folder / f"rejected-{role}"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "backportx",
                "verify",
                "--language",
                language,
                "--config",
                folder / "fixed.json",
                "--patch",
                folder / "fixed.patch",
                "--behavior",
                path,
                "--binding",
                binding,
                "--trust-tests",
                "--json",
                "--out",
                output,
            ],
            timeout=300,
            capture_output=True,
            text=True,
            check=False,
        )
        report = json.loads(result.stdout)
        assert result.returncode == 3 and not report["accepted"], report
        assert report["behavior"]["status"] == "HOLD"
        assert json.loads((output / "original/report.json").read_bytes())["accepted"]
        print(language, "incorrect", role, report["verdict"], flush=True)


def run(adapter, root, tools):
    language = adapter.__name__
    folder = root / language
    strict.run(
        language,
        folder,
        adapter,
        tools,
        extra=(
            "--behavior",
            HERE / "range.json",
            "--binding",
            HERE / (language + ".json"),
        ),
    )
    for i in (1, 2):
        data = json.loads((folder / f"fixed-{i}.json").read_bytes())
        assert (
            data["behavior"]["status"] == "VERIFIED" and data["behavior"]["cases"] == 3
        )
        for case in ("conflict", "ineffective", "missing_reference"):
            blocked = json.loads((folder / f"{case}-{i}.json").read_bytes())
            assert blocked["behavior"]["status"] == "NOT_RUN"
        base = folder / f"fixed-{i}"
        plan = base / "initial" if language == "java" else base
        assert all(
            row["formal"] == "UNPROVED"
            for row in json.loads((plan / "behavior/plan.json").read_bytes())[
                "obligations"
            ]
        )
        assert json.loads((base / "original/report.json").read_bytes())["accepted"]

    challenge(language, folder)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("--tools", type=Path, default=strict.home())
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    strict.save(root / "expectations.json", strict.EXPECT)
    for adapter in (strict.python, strict.java):
        run(adapter, root, args.tools.resolve())
