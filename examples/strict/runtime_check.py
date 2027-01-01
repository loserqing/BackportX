"""Verify an upstream exception fix and a green lookalike without waiving assertions."""

import check
import sys
import json
import subprocess
import hashlib
from pathlib import Path
from backportx.port import diff
from backportx.setup_tools import home
from backportx.verify import save, jdk

if not __debug__:
    raise SystemExit("enable assertions")
folder = Path(sys.argv[1]).resolve()
folder.mkdir()
name, old, fix, configs = check.java(folder, home())
cfg = configs["fixed"]
before = old.replace(
    "return end - start;",
    'if (start > end) throw new IllegalArgumentException("reverse");\n        return end - start;',
)
after = old.replace("end - start", fix)
for label, text in [("before", before), ("target", before), ("after", after)]:
    save(folder / (label + ".json"), {name: text})
    cfg[label] = label + ".json"
save(folder / "config.json", cfg)
file = folder / "src/main/java" / name
file.write_text(before)
subprocess.run(
    [jdk() / "javac", "-g", "--release", "17", "-d", folder / "classes", file],
    check=True,
)
subprocess.run(
    [
        jdk() / "jar",
        "--create",
        "--file",
        folder / "old.jar",
        "-C",
        folder / "classes",
        ".",
    ],
    check=True,
)
for label, src in [
    ("honest", after),
    ("lookalike", old.replace("end - start", "start > end ? 0 : end - start")),
]:
    patch = folder / (label + ".patch")
    patch.write_text(diff({name: before}, {name: src}))
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "backportx",
            "verify",
            "--config",
            folder / "config.json",
            "--patch",
            patch,
            "--out",
            folder / label,
            "--trust-tests",
            "--require-patch-sha256",
            hashlib.sha256(patch.read_bytes()).hexdigest(),
            "--json",
        ],
        capture_output=True,
        text=True,
    )
    row = json.loads(run.stdout)
    proof = row["runtime_contract"]
    assert (
        run.returncode == 3
        and row["gate"]["decision"] == "HOLD"
        and row["accepted"] is False
    ), row
    assert row["rollback"] and row["audit"] == "MATCH", row
    assert proof["status"] == ("VERIFIED" if label == "honest" else "INCONCLUSIVE"), row
    print(label, proof["status"], row["gate"]["decision"], flush=True)
