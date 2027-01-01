"""Historical release evidence. The original strict gate has unconditional veto."""

import copy
import re
from collections import Counter
from xml.etree import ElementTree as ET

from .contracts import SUCCESS
from .effectiveness import direct_failures, is_assertion
from .model import digest, require, Snapshot
from .precision import resolve, suite
from .reproducibility import diagnostic_rows, nonportable
from .verify import save, sha

VERSION = "historical-v1"
LABELS = ("legacy", "control", "focus")


def replay(v, dest, label, libs, classes):
    dest.mkdir(parents=True, exist_ok=True)
    result = v.suite(dest, label, libs, classes)
    return suite(dest, label) if result["status"] == "COMPLETE" else {}


def freeze(v, baseline, contract, target, tools):
    root = v.root / "acceptance"
    root.mkdir()
    inventory = {}
    for label in LABELS:
        if baseline.get(label, {}).get("status") != "COMPLETE":
            inventory[label] = dict(
                status=baseline.get(label, {}).get("status", "MISSING")
            )
            continue
        old = suite(v.baseline, label)
        again = replay(
            v, root / "original", label, v.libs, v.baseline / (label + "-classes")
        )
        if nonportable(old) or nonportable(again):
            # Keep original raw messages in the per-run XML and error files.
            # Never use their display-only projection as proof of equality.
            inventory[label] = dict(status="NON_PORTABLE", rows=diagnostic_rows(old))
        else:
            inventory[label] = dict(
                status="STABLE" if old == again else "UNSTABLE", rows=old
            )
    frozen = dict(
        version=VERSION,
        contract=contract,
        target=target.id,
        plan=v.target_tests,
        environment=digest(v.lock),
        coverage_manifest=sha(tools) if tools and tools.is_file() else None,
        suites=inventory,
    )
    save(root / "frozen.json", frozen)
    return copy.deepcopy(frozen), sha(root / "frozen.json")


def matrix(plan, baseline, current, unstable=()):
    """Compare complete inventories. Never subtract one suite's failure count from another."""
    blockers = set()
    regressions = []
    inherited = []
    pending = []
    summaries = {}
    groups = {}
    for label in LABELS:
        a, b = baseline.get(label, {}), current.get(label, {})
        summaries[label] = dict(
            original=dict(Counter(r[1] for r in a.values())),
            candidate=dict(Counter(r[1] for r in b.values())),
        )
        if label in unstable:
            blockers.add(label + "_unstable")
        if not a or not b:
            blockers.add(label + "_unavailable")
            continue
        if a.keys() != b.keys() or any(a[k][0] != b[k][0] for k in a):
            blockers.add(label + "_identity_drift")
            continue
        if any(x[1] == "SKIP" for x in [*a.values(), *b.values()]):
            blockers.add(label + "_skipped")
        if label not in unstable:
            groups[label] = a, b
        for k in a:
            if (
                label not in unstable
                and a[k][1] == "PASS"
                and b[k][1] in ("ERROR", "FAIL")
            ):
                regressions.append(dict(suite=label, test=k))
            if label == "legacy" and a[k][1] != "PASS":
                blockers.add("legacy_not_green")
            if label == "control" and a[k] != b[k]:
                blockers.add("control_changed")
    if plan.get("status") != "READY" or not plan.get("targets") or plan.get("removed"):
        blockers.add("incomplete_target_plan")
    if "focus" in groups and "control" in groups and plan.get("targets"):
        a, b = groups["focus"]
        pre, post = groups["control"]
        mapped = {k: resolve(plan["methods"], k) for k in a}
        targets = plan["targets"]
        if not targets.keys() <= set(mapped.values()):
            blockers.add("missing_target")
        introduced = {k for k, m in mapped.items() if targets.get(m) == "added"}
        if a.keys() - introduced != pre.keys() or any(
            a[k][0] != pre[k][0] for k in pre.keys() & a.keys()
        ):
            blockers.add("control_focus_inventory_drift")
        for k, m in mapped.items():
            if m in targets:
                if b[k][1] != "PASS" or (k in pre and pre[k][1] != "PASS"):
                    pending.append(k)
                continue
            if m not in plan["unchanged"]:
                blockers.add("unmapped_non_target")
            if a[k] == b[k] == pre.get(k) == post.get(k):
                if a[k][1] == "PASS":
                    continue
                error = a[k][2] or {}
                if (
                    a[k][1] == "FAIL"
                    and m in plan["unchanged"]
                    and is_assertion(error.get("type", ""))
                    and re.fullmatch(
                        "[0-9a-f]{64}", error.get("full_message_sha256", "")
                    )
                ):
                    inherited.append(
                        dict(
                            test=k,
                            type=error["type"],
                            fingerprint=error["full_message_sha256"],
                        )
                    )
                    continue
            blockers.add("unexplained_non_target")
        if pending:
            blockers.add("target_not_green")
        if any(k not in a or k in introduced for k in pre):
            blockers.add("missing_control_case")
    return dict(
        suites=summaries,
        blockers=sorted(blockers),
        regressions=regressions,
        existing_failures=inherited,
        pending=pending,
    )


def assertion_sites(folder, plan, sources):
    """Compare source-relative frames because the enclosing fixtures differ."""
    hits = direct_failures(folder, plan)
    sites = {}
    for xml in (folder / "focus-xml").glob("TEST-*.xml"):
        for case in ET.parse(xml).iter("testcase"):
            key = case.get("classname") + "#" + case.get("name")
            if key not in hits:
                continue
            method = resolve(plan["methods"], key)
            if isinstance(sources, dict):
                start, end = sources[method]
            else:
                node = sources.members[method].node
                start, end = node.start_point.row, node.end_point.row
            caller = (
                method[:-2]
                if method in plan.get("kotlin", [])
                else method.split("(")[0]
            ).replace("#", ".")
            frame = re.search(
                r"\bat " + re.escape(caller) + r"\([^()]*:(\d+)\)",
                case.find("failure").text or "",
            )
            if frame and start < int(frame[1]) <= end + 1:
                sites[key] = int(frame[1]) - 1 - start
    return sites


def fixture_runner(v, port):
    runner = copy.copy(v)
    files = sorted(p for p in (port / "src").rglob("*") if p.suffix in (".java", ".kt"))
    runner.cfg = dict(v.cfg, focus=files)
    return runner


def confirm_bodies(v, root, plan, intent):
    """Repeat previous one-body restorations under the independently migrated fixture."""
    if intent.get("test_migration", {}).get("status") != "TARGETS_AND_LEGACY_PASS":
        return {}
    base = v.root / "intent"
    port = base / "migration"
    runner = fixture_runner(v, port)

    def snapshot(directory):
        from .kotlin import declarations

        ranges = {
            k: r["lines"]
            for k, r in declarations(
                getattr(v, "kotlin_index", {}), directory.rglob("*.kt")
            ).items()
        }
        sources = {
            p.relative_to(directory).as_posix(): p.read_text()
            for p in directory.rglob("*.java")
        }
        if sources:
            ranges.update(
                {
                    k: (m.node.start_point.row, m.node.end_point.row)
                    for k, m in Snapshot(sources).members.items()
                }
            )
        return ranges

    source = snapshot(base / "tests")
    projected = snapshot(port / "src")
    clean = suite(port / "candidate", "focus")
    classes = port / "candidate/focus-classes"
    evidence = {}
    for key, row in intent["effectiveness"]["methods"].items():
        if row["status"] != "ASSERTION_SENSITIVE":
            continue
        check = intent["body_checks"][key]
        stage = check["folder"]
        prior = base / stage
        expected = suite(prior, "focus")
        libs = [prior / "classes", *v.libs]
        runs = [root / stage / x for x in ("first", "repeat")]
        a, b = [replay(runner, d, "focus", libs, classes) for d in runs]
        if (
            not a
            or a != b
            or a.keys() != clean.keys()
            or any(a[k][0] != clean[k][0] for k in a)
        ):
            evidence[key] = dict(status="UNSTABLE")
            continue
        changed = {k for k in a if a[k] != clean[k]}
        wanted = set(row["assertions"])
        sites = [
            assertion_sites(d, plan, src)
            for d, src in (
                (prior, source),
                (prior / "repeat", source),
                (runs[0], projected),
                (runs[1], projected),
            )
        ]
        matches = sorted(
            k
            for k in changed & wanted
            if a[k] == expected.get(k)
            and a[k][1] == "FAIL"
            and k in sites[0]
            and all(s.get(k) == sites[0][k] for s in sites[1:])
        )
        evidence[key] = dict(
            status="CONFIRMED"
            if matches and set(matches) == changed == wanted
            else "DIFFERENT_FAILURE",
            matched=matches,
            changed=sorted(changed),
        )
    return evidence


def decide(report, comparison, confirmed, *, qualified=False):
    gaps = set(comparison["blockers"])
    conflicts = set()
    if comparison["regressions"]:
        conflicts.add("regression")
    strict = report["status"] in SUCCESS and report["accepted"] is True
    if not report.get("compiled"):
        gaps.add("not_compiled")
    compatibility = report.get("compatibility", {})
    if (
        report.get("api") != "OK"
        or compatibility.get("api") != "OK"
        or compatibility.get("bytecode") != "OK"
    ):
        gaps.add("compatibility_unverified")
    overloads = report.get("overloads", {})
    if overloads.get("changes"):
        conflicts.add("binding_drift")
    elif overloads.get("status") != "STABLE":
        gaps.add("bindings_unverified")
    if report.get("semantic_review"):
        gaps.add("semantic_review")
    if "history" in report:
        providers = report["history"].get("providers", [])
        if (
            report["history"].get("status") != "FILE_MINIMAL"
            or not providers
            or not all(x.get("required") for x in providers)
        ):
            gaps.add("provider_necessity")
        tests = report.get("provider_tests", {})
        if tests.get("changes"):
            conflicts.add("provider_regression")
        if tests.get("status") != "MATCH" or any(
            not tests.get(k, {}).get("counts", {}).get("PASS")
            or set(tests[k]["counts"]) != {"PASS"}
            for k in ("baseline", "candidate")
        ):
            gaps.add("provider_baseline")
        if not qualified:
            gaps.add("prerequisite_review")
    contract = report["contract"]
    intent = report.get("intent", {})
    effectiveness = intent.get("effectiveness", {})
    methods = effectiveness.get("methods", {})
    if intent.get("test_migration", {}).get("status") != "TARGETS_AND_LEGACY_PASS":
        gaps.add("historical_fixture_unverified")
    from .mixed import methods_bound, obligations

    if contract["kind"] != "REPAIR" or contract.get("expected"):
        if not methods_bound(contract, report.get("checks", {}).get("mixed")):
            gaps.add("api_contract_review")
    if contract.get("mixed", {}).get("state"):
        gaps.add("state_change_unproven")
    if effectiveness.get("coverage") != "COMPLETE":
        gaps.add("coverage_incomplete")
    unsupported = {}
    for k in obligations(contract):
        row = methods.get(k, {})
        if (
            row.get("execution") != "EXECUTED"
            or row.get("status") != "ASSERTION_SENSITIVE"
        ):
            unsupported[k] = row.get("status", "MISSING_EVIDENCE")
        elif confirmed.get(k, {}).get("status") != "CONFIRMED":
            unsupported[k] = "HISTORICAL_ASSERTION_UNCONFIRMED"
    if unsupported or not contract["existing"]:
        gaps.add("change_not_proven")
    proof = report.get("precision", {})
    if (
        report.get("paired", {}).get("status") != "MATCH"
        or proof.get("status") != "TARGET_ASSERTIONS_FIXED"
        or proof.get("rollback") is not True
        or not proof.get("fixed")
    ):
        gaps.add("full_rollback_unverified")
    elif any(
        not set(record.get("matched", [])).intersection(proof["fixed"])
        for record in confirmed.values()
    ):
        gaps.add("full_assertion_mismatch")
    elif "mixed" in contract and set(proof["fixed"]) != {
        test
        for key in obligations(contract)
        for test in confirmed.get(key, {}).get("matched", [])
    }:
        gaps.add("unattributed_mixed_assertion")
    if set(proof.get("unchanged_failures", [])) != {
        x["test"] for x in comparison["existing_failures"]
    }:
        gaps.add("failure_attribution_mismatch")
    if conflicts:
        status = "REJECTED"
    elif gaps:
        status = "INCOMPLETE"
    elif comparison["existing_failures"]:
        status = "REVIEW_EXISTING_FAILURES"
    elif not strict:
        status = "STRICT_BLOCKED"
    else:
        status = "VERIFIED"
    return dict(
        version=VERSION,
        status=status,
        accepted=strict and status == "VERIFIED",
        original=dict(status=report["status"], accepted=report["accepted"]),
        blockers=sorted(gaps),
        conflicts=sorted(conflicts),
        unsupported=unsupported,
        comparison=comparison,
        body_replay=confirmed,
    )


def evaluate(v, report, lock, tools):
    frozen, stamp = lock
    root = v.root / "acceptance"
    original, current = {}, {}
    unstable = set()
    if report.get("compiled"):
        for label, entry in frozen["suites"].items():
            if not entry.get("rows"):
                continue
            original[label] = entry["rows"]
            if entry["status"] != "STABLE":
                unstable.add(label)
            if report.get(label, {}).get("status") != "COMPLETE":
                continue
            rows = suite(v.root / "candidate", label)
            repeat = replay(
                v,
                root / "candidate",
                label,
                [v.root / "candidate/overlay.jar", *v.libs],
                v.baseline / (label + "-classes"),
            )
            if rows != repeat or nonportable(rows):
                unstable.add(label)
            current[label] = rows
    comparison = matrix(frozen["plan"], original, current, unstable)
    for label, entry in frozen["suites"].items():
        if entry.get("status") == "NON_PORTABLE":
            comparison["blockers"].append(label + "_non_portable")
    confirmed = confirm_bodies(v, root, frozen["plan"], report.get("intent", {}))
    require(
        sha(root / "frozen.json") == stamp
        and frozen["contract"] == report["contract"]
        and frozen["plan"] == v.target_tests
        and digest(v.fingerprint()) == frozen["environment"]
        and (sha(tools) if tools and tools.is_file() else None)
        == frozen["coverage_manifest"]
        and all(sha(p) == h for p, h in v.test_lock.items())
        and (
            not report.get("compiled")
            or sha(v.root / "candidate/overlay.jar") == report["artifact"]
        ),
        "historical acceptance input drift",
    )
    decision = decide(report, comparison, confirmed)
    decision["artifact"] = report.get("artifact")
    decision["candidate"] = report.get("candidate")
    decision["frozen_sha256"] = stamp
    save(root / "decision.json", decision)
    return decision
