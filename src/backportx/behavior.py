"""Attribute stable JUnit instance deltas by changing one production layer at a time."""

from collections import Counter
from .model import require
from .precision import resolve, suite
from .acceptance import replay
from .reproducibility import nonportable


def classify(old, rebuilt, deps, full, target=False):
    if len({r[0] for r in (old, rebuilt, deps, full)}) != 1:
        return "IDENTITY_DRIFT"
    if any(r[1] == "SKIP" for r in (old, rebuilt, deps, full)):
        return "SKIPPED"
    if rebuilt != old:
        return "ENVIRONMENT_DRIFT"
    if old == deps == full:
        return "UNCHANGED" if old[1] == "PASS" else "PREEXISTING_FAILURE"
    if old != deps and deps != full:
        return "MASKED_DEPENDENCY_CHANGE" if old == full else "MULTIPLE_LAYERS"
    layer = "DEPENDENCY" if old != deps else "MAIN"
    if old[1] == "PASS":
        return layer + "_REGRESSION"
    if full[1] == "PASS":
        return layer + ("_TARGET_RECOVERY" if target else "_OTHER_RECOVERY")
    return layer + "_FAILURE_CHANGED"


def compare(rows, plan=None):
    original = rows["reference"]
    require(
        original and all(group.keys() == original.keys() for group in rows.values()),
        "test inventory changed",
    )
    changes = {}
    counts = Counter()
    for k in sorted(original):
        seq = [
            rows[s][k] for s in ("reference", "rebuilt", "dependencies", "candidate")
        ]
        target = bool(
            plan and resolve(plan.get("methods", {}), k) in plan.get("targets", {})
        )
        status = classify(*seq, target)
        counts[status] += 1
        if status != "UNCHANGED":
            changes[k] = dict(
                status=status,
                target=target,
                stages=[
                    dict(
                        outcome=r[1],
                        type=(r[2] or {}).get("type"),
                        fingerprint=(r[2] or {}).get("full_message_sha256"),
                    )
                    for r in seq
                ],
            )
    return dict(counts=dict(counts), differences=changes, instances=len(original))


def repeated(v, root, label, libs, classes):
    runs = [replay(v, root / name, label, libs, classes) for name in ("run", "repeat")]
    require(
        runs[0] and runs[0] == runs[1], "incomplete or unstable replay: " + root.name
    )
    return runs[0]


def original_suite(v, root, label, rebuilt, layers, report):
    baseline = report["baseline"].get(label, {})
    if (
        baseline.get("status") != "COMPLETE"
        or report.get(label, {}).get("status") != "COMPLETE"
    ):
        return dict(
            status="UNAVAILABLE",
            baseline=baseline.get("status"),
            candidate=report.get(label, {}).get("status"),
        )
    rows = {}
    for tag, base, other in (
        ("reference", v.baseline, v.baseline.parent / "acceptance/original"),
        ("candidate", v.root / "candidate", v.root / "acceptance/candidate"),
    ):
        rows[tag] = suite(base, label)
        require(not nonportable(rows[tag]), "non-portable primary evidence")
        require(rows[tag] == suite(other, label), "unstable primary evidence")
    classes = v.baseline / (label + "-classes")
    rows["rebuilt"] = repeated(v, root / "rebuilt", label, rebuilt, classes)
    rows["dependencies"] = (
        repeated(v, root / "dependencies", label, layers, classes)
        if layers
        else rows["reference"]
    )
    return dict(
        status="COMPARED", **compare(rows, v.target_tests if label == "focus" else None)
    )


def missing_symbols(log):
    import re

    if not log.is_file():
        return set()
    text = log.read_text(errors="replace")
    missing = set(
        re.findall(r"(?m)^\s*symbol:\s+(?:class|method|variable)\s+([\w$]+)", text)
    )
    missing.update(
        re.findall(r"error: (?:no suitable method found for |method )([\w$]+)", text)
    )
    return missing


def compile_deltas(folder):
    """Compare javac diagnostic symbols. Missing APIs are never behavioral evidence."""
    old, new = (
        missing_symbols(folder / (label + "-compile.log"))
        for label in ("control", "focus")
    )
    return dict(
        shared=sorted(old & new),
        focus_only=sorted(new - old),
        control_only=sorted(old - new),
    )
