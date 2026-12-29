"""Read-only comparison of legacy, upstream and control evidence. Never changes the gate."""

import argparse
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


def compare(folder):
    report = read(folder / "report.json")
    base = report.get("baseline", {})
    result = {"verdict": report["status"], "control_comparison": "NOT_COMPARABLE"}
    if (
        base.get("control", {}).get("status") != "COMPLETE"
        or report.get("focus", {}).get("status") != "COMPLETE"
    ):
        return result
    plan = read(folder / "plan.json")
    if report.get("candidate") != plan["candidate"]:
        raise ValueError("mixed candidate records")
    control = read(folder / "baseline/control.json")
    focus = read(folder / "candidate/focus.json")
    left = read(folder / "baseline/control-errors.json")
    right = read(folder / "candidate/focus-errors.json")
    shared = sorted(
        k
        for k in left.keys() & right.keys()
        if left[k] == right[k] and control[k] == focus[k]
    )
    result.update(
        control_comparison="DIAGNOSTIC_ONLY",
        added_members=sorted(k for k, v in plan["operations"].items() if v == "added"),
        upstream_tests_on_old_code=base["focus"]["status"],
        same_failure_signature=shared,
        other_failures=sorted(set(right) - set(shared)),
        added_test_ids={k: focus[k] for k in sorted(set(focus) - set(control))},
        removed_test_ids=sorted(set(control) - set(focus)),
        legacy_regressions=report["checks"]["legacy"].get("regressions"),
        legacy_exceptions=report["checks"]["legacy"].get("exceptions"),
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.run), indent=2))
