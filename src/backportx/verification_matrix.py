"""Language-independent evidence rules for an existing behavior fix.

Adapters supply stable case IDs, test-side assertion sites, provenance checks
and per-test change coverage. No compiler, model or test runner is called here.
"""

from collections import Counter


def evaluate(runs, *, api_breaks, uncovered, audit_blockers):
    before, after, old, new, rollback = (
        runs[k] for k in ("before", "after", "target", "candidate", "rollback")
    )
    blockers = []
    if "reference" not in runs:
        audit_blockers = [*audit_blockers, "NO_HISTORICAL_REFERENCE"]
    elif runs["reference"] != old:
        audit_blockers = [*audit_blockers, "HISTORICAL_RESULTS_DIFFER"]

    def failures(group):
        return {key: result for key, result in group.items() if result != "PASS"}

    for stage, suites in runs.items():
        expected = {"focus", "control"}
        if stage not in ("before", "after"):
            expected.add("legacy")
        if suites.keys() != expected:
            blockers.append(f"{stage}:INCOMPLETE_SUITES")
        for name, group in suites.items():
            original = old if name == "legacy" else before
            if not group or group.keys() != original[name].keys():
                blockers.append(f"{stage}:{name}:TEST_ID_DRIFT")
            if any(v.startswith("NON_PORTABLE:") for v in group.values()):
                blockers.append(f"{stage}:{name}:NON_PORTABLE_ASSERTION")
            if not all(v == "PASS" or v.startswith("ASSERT:") for v in group.values()):
                blockers.append(f"{stage}:{name}:INCOMPLETE_EXECUTION")
            if name == "control" and failures(group):
                blockers.append(f"{stage}:CONTROL_FAILED")

    required = failures(before["focus"])
    baseline = failures(old["focus"])
    fixed = sorted(
        k
        for k in required
        if baseline.get(k) == required[k]
        and required[k].startswith("ASSERT:")
        and new["focus"].get(k) == "PASS"
    )
    regressions = sorted(
        k
        for k, v in old["legacy"].items()
        if v == "PASS" and new["legacy"].get(k) != "PASS"
    )
    if not required or failures(after["focus"]):
        blockers.append("UPSTREAM_FIX_NOT_PROVEN")
    if not baseline or required != baseline:
        blockers.append("TARGET_ASSERTIONS_DO_NOT_MATCH")
    if failures(old["legacy"]):
        blockers.append("LEGACY_BASELINE_FAILED")
    if failures(new["focus"]):
        blockers.append("FOCUS_FAILED")
    if failures(new["legacy"]):
        blockers.append("LEGACY_CONFLICT")
    rollback_ok = rollback == old and not any(
        v.startswith("NON_PORTABLE:") for group in old.values() for v in group.values()
    )
    if not rollback_ok:
        blockers.append("ROLLBACK_MISMATCH")
    if api_breaks:
        blockers.append("API_INCOMPATIBLE")
    if uncovered:
        blockers.append("CHANGE_NOT_EXERCISED")
    if not blockers:
        status = "HISTORICAL_AUDIT_REVIEW" if audit_blockers else "FIX_EVIDENCE"
    elif regressions:
        status = "LEGACY_CONFLICT"
    elif "UPSTREAM_FIX_NOT_PROVEN" in blockers:
        status = "UPSTREAM_UNVERIFIED"
    elif not baseline and blockers == ["TARGET_ASSERTIONS_DO_NOT_MATCH"]:
        status = "TARGETS_ALREADY_PASS"
    elif "FOCUS_FAILED" in blockers:
        status = "FOCUS_FAILED"
    else:
        status = "REVIEW"

    def counts(suites):
        return {
            k: {"counts": dict(Counter(v.split(":")[0] for v in group.values()))}
            for k, group in suites.items()
        }

    return dict(
        status=status,
        accepted=not blockers and not audit_blockers,
        release=False,
        baseline=counts(old),
        **counts(new),
        precision={
            "fixed": fixed,
            "legacy_regressions": regressions,
            "rollback": rollback_ok,
        },
        rollback_failures=failures(rollback["focus"]),
        checks={"focus": {"fixed": fixed}, "legacy": {"regressions": regressions}},
        historical_acceptance={
            "status": "REVIEW" if blockers else "PASS",
            "accepted": not blockers,
            "blockers": blockers,
        },
        historical_audit={
            "status": "REVIEW" if audit_blockers else "MATCH",
            "blockers": audit_blockers,
        },
        api="INCOMPATIBLE" if api_breaks else "OK",
        api_breaks=api_breaks,
        uncovered=uncovered,
        runs=runs,
    )
