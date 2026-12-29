"""Pre-candidate evidence only. An applicability decision never authorizes delivery."""

from .acceptance import LABELS, matrix
from .effectiveness import direct_failures
from .model import changed, require
from .precision import resolve


def assess(frozen, pre, post, target, baseline, repeat):
    plan = frozen.get("plan") or {}
    contract = frozen["contract"]
    require(
        frozen["target"] == target.id and contract["upstream"] == [pre.id, post.id],
        "source drift before applicability assessment",
    )
    suites = frozen["suites"]
    rows = {label: suites.get(label, {}).get("rows", {}) for label in LABELS}
    unstable = {k for k in LABELS if suites.get(k, {}).get("status") != "STABLE"}
    # A failing target is the signal here. Preserve the entire gate result separately.
    raw = matrix(plan, rows, rows, {k for k in unstable if rows[k]})["blockers"]
    blockers = set(raw) - {"target_not_green"}
    blockers.update(k + "_not_stable" for k in unstable)
    if contract["kind"] != "REPAIR" or not changed(pre, post):
        blockers.add("unsupported_change")
    if plan.get("identity_unavailable"):
        blockers.add("identity_unavailable")
    for label, group in rows.items():
        ids = [row[0] for row in group.values()]
        if not all(ids) or len(ids) != len(set(ids)):
            blockers.add(label + "_invalid_ids")
        if label != "focus" and any(r[1] != "PASS" for r in group.values()):
            blockers.add(label + "_not_green")
    mapped = {k: resolve(plan.get("methods", {}), k) for k in rows["focus"]}
    targets = plan.get("targets", {})
    observed = {k: rows["focus"][k][1] for k, m in mapped.items() if m in targets}
    if not observed or not targets.keys() <= set(mapped.values()):
        blockers.add("missing_target")
    for k, m in mapped.items():
        if k not in observed:
            if rows["focus"][k][1] != "PASS":
                blockers.add("unrelated_failure")
            continue
        change = targets[m]
        if (
            (change == "added" and k in rows["control"])
            or (change == "modified" and k not in rows["control"])
            or change not in ("added", "modified")
        ):
            blockers.add("target_control_mismatch")
        if not plan.get("intent", {}).get(m, {}).get("after"):
            blockers.add("no_target_assertion")
    failed = {k for k, v in observed.items() if v == "FAIL"}
    if set(observed.values()) - {"PASS", "FAIL"}:
        blockers.add("target_error_or_skip")
    if failed and not blockers:
        direct = direct_failures(baseline, plan) & direct_failures(repeat, plan)
        if not failed <= direct:
            blockers.add("unconfirmed_assertion_site")
    # Exact whole changed files, including imports and local helpers. Method similarity
    # or passing examples cannot prove that the source patch is already installed.
    present = target.sources == post.sources
    if blockers or (failed and present):
        if failed and present:
            blockers.add("postimage_conflicts_with_test")
        status = "REVIEW"
    elif failed:
        status = "REPRODUCED"
    elif present:
        status = "ALREADY_APPLIED"
    else:
        status = "TARGETS_ALREADY_PASS"
    return dict(
        status=status,
        baseline_gate_blockers=raw,
        suite_status={k: suites.get(k, {}).get("status", "MISSING") for k in LABELS},
        stable_target_pass=bool(observed)
        and not unstable
        and targets.keys() <= set(mapped.values())
        and set(observed.values()) == {"PASS"},
        exact_postimage=present,
        blockers=sorted(blockers),
        executions=observed,
        targets=len(targets),
        inherited=len(plan.get("inherited", {})),
        source_ids=[pre.id, post.id, target.id],
        next_step={
            "REVIEW": "REVIEW_EVIDENCE",
            "REPRODUCED": "ADAPT_BEHAVIOR",
            "ALREADY_APPLIED": "NO_BACKPORT_NEEDED",
            "TARGETS_ALREADY_PASS": "REQUIRE_FAILING_TEST",
        }[status],
    )
