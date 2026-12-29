"""Qualify compiler-minimal Java prerequisites independently of the main fix."""

from .acceptance import decide
from .historical_audit import ERRORS
from .migration import withdrawal_matches
from .model import changed, digest, read_sources, require, tokens, txt
from .port import apply_edits
from .precision import suite
from .verify import save, load, sha


def regression_rows(root):
    direct = root / "history/regression"
    supplemental = root / "audit/providers"
    original = suite(direct / "old", "legacy")
    require(
        original and all(row[1] == "PASS" for row in original.values()),
        "provider tests not green",
    )
    require(original == suite(direct / "new", "legacy"), "direct provider regression")
    for path in (
        "reference",
        "repeat",
        "rebuilt/run",
        "rebuilt/repeat",
        "dependencies/run",
        "dependencies/repeat",
        "candidate/run",
        "candidate/repeat",
    ):
        require(
            original == suite(supplemental / path, "focus"),
            "provider replay mismatch: " + path,
        )
    return original


def check(plan, audit, tests, methods, rows):
    gaps = set()
    providers = plan.get("providers", [])
    trials = {t["label"]: t for t in plan.get("trials", [])}
    if (
        not providers
        or plan.get("status") != "FILE_MINIMAL"
        or len({p["path"] for p in providers}) != len(providers)
        or len({p.get("withdrawal") for p in providers}) != len(providers)
        or not all(
            p.get("required") is True
            and p.get("commit")
            and withdrawal_matches(p, trials.get(p.get("withdrawal"), {}))
            for p in providers
        )
    ):
        gaps.add("withdrawal_unverified")
    if (
        not trials.get("providers", {}).get("compiled")
        or not audit.get("dependencies_only")
        or audit.get("environment", {}).get("status") != "REBUILT"
    ):
        gaps.add("independent_build_unverified")
    if audit.get("introduced_files") or plan.get("restored"):
        gaps.add("unverified_file_scope")
    reg = audit.get("regression", {}).get("providers", {})
    if (
        reg.get("status") != "MATCH"
        or reg.get("differences")
        or not rows
        or reg.get("counts") != {"UNCHANGED": len(rows)}
        or tests.get("status") != "MATCH"
        or tests.get("changes")
        or not reg.get("tests")
        or not all(reg["tests"].values())
        or set(tests.get("tests", []))
        != {name for group in reg.get("tests", {}).values() for name in group}
    ):
        gaps.add("provider_regression_unverified")
    if not methods or reg.get("coverage", {}).get("methods") != {
        k: "EXECUTED" for k in methods
    }:
        gaps.add("changed_method_coverage")
    companions = [c for p in providers for c in p.get("companions", [])]
    if companions or plan.get("guard_probe"):
        probe = plan.get("guard_probe", {})
        guard = reg.get("guard_probe", {})
        if (
            len(companions) != 1
            or probe.get("status") != "REQUIRED"
            or probe.get("runs_per_variant", 0) < 2
            or not probe.get("cases")
            or probe["cases"] != companions[0].get("cases")
            or probe.get("member") not in methods
            or probe["member"] != companions[0].get("member")
            or guard.get("member") != probe["member"]
            or guard.get("deltas") != {}
        ):
            gaps.add("companion_unverified")
    return gaps


def qualify(v, report, target, candidate, history):
    plan = history.record
    audit = report["historical_audit"]
    providers = plan["providers"]
    paths = {p["path"] for p in providers}
    root = v.root / "history"
    gaps = set()
    details = {}
    methods = set()
    rows = {}
    try:
        require(
            plan.get("base") == history.base
            and plan.get("target") == history.old
            and digest(load(root / "plan.json")) == digest(plan),
            "history plan drift",
        )
        sources = read_sources(root / "providers/src")
        require(
            sources == {p: candidate.sources[p] for p in paths},
            "independent layer source mismatch",
        )
        require(
            paths <= target.sources.keys()
            and all(target.sources[p] == history.read(history.old, p) for p in paths),
            "not an existing pinned provider",
        )
        inverse = []
        for key in changed(target, candidate):
            m = candidate.members.get(key) or target.members[key]
            if m.path not in paths:
                continue
            require(
                key in candidate.members and m.kind == "method" and m.body,
                "non-method or removed dependency change",
            )
            old = target.members.get(key)
            if old:
                require(
                    old.path == m.path and old.header() == m.header(),
                    "changed provider signature",
                )
            inverse.append(
                (
                    m.path,
                    m.node.start_byte,
                    m.node.end_byte,
                    txt(old.node) if old else "",
                )
            )
            methods.add(key)
        require(
            {candidate.members[k].path for k in methods} == paths,
            "unaccounted provider",
        )
        restored = apply_edits(candidate, inverse)
        require(
            all(
                tuple(tokens(restored.files[p]["root"]))
                == tuple(tokens(target.files[p]["root"]))
                for p in paths
            ),
            "non-method edits remain after restoration",
        )
    except ERRORS as exc:
        gaps.add("provider_scope_unverified")
        details["scope"] = str(exc)[:200]
    try:
        rows = regression_rows(v.root)
    except ERRORS as exc:
        gaps.add("missing_or_changed_instances")
        details["regression"] = str(exc)[:200]
    gaps.update(check(plan, audit, report.get("provider_tests", {}), methods, rows))
    if audit.get("regressions", {}).get("providers") or report.get(
        "provider_tests", {}
    ).get("changes"):
        status = "REGRESSION"
    else:
        status = "REVIEW" if gaps else "LOCAL_MATCH"
    return dict(
        status=status,
        blockers=sorted(gaps),
        details=details,
        methods=sorted(methods),
        candidate=candidate.id,
        artifact=report.get("artifact"),
        plan=digest(plan),
        instances=len(rows),
        inventory=digest(rows) if rows else None,
        qualified=status == "LOCAL_MATCH"
        and audit.get("status") == "MATCH"
        and not audit["blockers"],
    )


def finalize(v, report, target, candidate, history):
    gate = report["historical_acceptance"]
    if not report.get("compiled"):
        return gate
    proof = qualify(v, report, target, candidate, history)
    require(
        v.fingerprint() == v.lock
        and all(sha(p) == h for p, h in v.test_lock.items())
        and sha(v.root / "candidate/overlay.jar") == report["artifact"]
        and sha(v.root / "acceptance/frozen.json") == gate["frozen_sha256"],
        "qualification input drift",
    )
    report["prerequisite"] = proof
    save(v.root / "prerequisite.json", proof)
    if proof["qualified"]:
        gate.update(
            decide(report, gate["comparison"], gate["body_replay"], qualified=True)
        )
        save(v.root / "acceptance/decision.json", gate)
    return gate
