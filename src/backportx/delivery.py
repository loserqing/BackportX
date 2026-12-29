"""Select a production compiler separately from the host test runtime."""

from pathlib import Path
import re
import subprocess
from xml.etree import ElementTree as ET

from .toolchain import old_classes, class_release
from .model import TYPES, name, require


def select_release(cfg, snapshot):
    requested = cfg["release"]
    if requested == "auto":
        names = [
            ".".join(filter(None, (file["package"], name(node))))
            for file in snapshot.files.values()
            for node in file["root"].named_children
            if node.type in TYPES
        ]
        require(names, "cannot infer release without a target type")
        classes = old_classes(cfg["classpath"], names)
        versions = {
            class_release(classes[n.replace(".", "/") + ".class"]) for n in names
        }
        require(len(versions) == 1, "mixed original versions require explicit release")
        requested = str(versions.pop())
    require(requested.isdigit() and int(requested) >= 6, "unsupported target version")
    return requested


def compilers(host, cfg):
    yield host / "javac"
    for home in cfg.get("jdk_homes", []):
        yield home / "bin" / "javac"
    # Only local, explicitly supplied Maven toolchain descriptors. Let javac
    # confirm actual capabilities, independent of vendor/version labels.
    if cfg.get("toolchains"):
        for entry in ET.parse(cfg["toolchains"]).findall("./{*}toolchain"):
            if entry.findtext("{*}type", "").strip() != "jdk":
                continue
            home = entry.findtext("{*}configuration/{*}jdkHome", "").strip()
            if home and Path(home).is_absolute():
                yield Path(home) / "bin" / "javac"


def compiler_for(host, cfg, release):
    for path in compilers(host, cfg):
        if not path.is_file():
            continue
        result = subprocess.run(
            [path, "--release", release, "-version"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if result.returncode == 0 and re.search(
            r"javac \d+", result.stdout + result.stderr
        ):
            return path.resolve()
    raise ValueError(
        "no production javac supporting --release "
        + release
        + "; supply jdk_homes or toolchains"
    )


def paired_evidence(before, after, paired, checks):
    """Only compare stable JUnit identities. Never promote a verdict."""
    import json

    def read(folder, name):
        return json.loads((folder / (name + ".json")).read_bytes())

    old = read(before, "focus")
    now = read(after, "focus")
    control = read(paired, "focus")
    ids = [read(folder, "focus-ids") for folder in (before, after, paired)]
    same = (
        all(v and all(v.values()) and len(set(v.values())) == len(v) for v in ids)
        and ids[0] == ids[1] == ids[2]
    )
    x, y = read(before, "focus-errors"), read(paired, "focus-errors")
    changes = {k for k in x if control.get(k) == "PASS"}
    conflicts = set(checks.get("legacy", {}).get("conflicts", {}))
    return dict(
        status="MATCH"
        if same and now == control and old.keys() == control.keys()
        else "DIVERGED",
        identical_test_ids=same,
        opposite_expectation_candidates=sorted(changes & conflicts),
        persisting=sorted(x.keys() & y.keys()),
        same_error_summary=sorted(k for k in x.keys() & y.keys() if x[k] == y[k]),
        introduced=sorted(y.keys() - x.keys()),
        improved=sorted(changes),
    )
