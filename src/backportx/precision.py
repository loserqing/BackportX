"""Behavioral evidence for changed tests. Never alters the delivery verdict."""

from xml.etree import ElementTree as ET
import json
import re
from collections import defaultdict
from .model import Snapshot, changed, require, digest, walk, txt, name


def helper_key(member):
    """Match unchanged, private, unannotated helpers across generic parameter edits."""
    if (
        member.kind != "method"
        or "private" not in member.flags
        or member.node.type != "method_declaration"
        or "@" in member.header()
        or member.symbol.startswith("test")
        or not member.body
    ):
        return None
    params = member.node.child_by_field_name("parameters")

    def erased(node):
        if (
            node.type == "type_arguments"
            and params.start_byte <= node.start_byte < params.end_byte
        ):
            return
        if not node.child_count:
            yield txt(node)
        for child in node.children:
            yield from erased(child)

    return member.owner, tuple(erased(member.node))


def plan(control, focus):
    """Freeze the set of target tests from sources alone, before observing outcomes."""
    if not control or not focus:
        return dict(status="NO_TEST_PAIR")

    def parse(paths):
        return Snapshot({f"{i}/{f.name}": f.read_text() for i, f in enumerate(paths)})

    try:
        before, after = parse(control), parse(focus)
    except (ValueError, UnicodeError):
        return dict(status="CANNOT_INDEX")
    delta = changed(before, after)
    matched_helpers = {}
    added = defaultdict(list)
    for k, op in delta.items():
        if op == "added" and (identity := helper_key(after.members[k])):
            added[identity].append(k)
    for k, op in delta.items():
        if op == "removed" and (identity := helper_key(before.members[k])):
            matches = added.get(identity, [])
            if len(matches) == 1:
                matched_helpers[k] = matches[0]
    tests = {}
    methods = defaultdict(list)
    for key, m in after.members.items():
        if m.kind != "method" or m.node.type != "method_declaration":
            continue
        method = m.symbol.split("(")[0]
        methods[m.owner + "#" + method].append(key)
        if key in delta and (
            (
                method.startswith("test")
                and m.symbol.endswith("()")
                and "public" in m.flags
                and m.node.child_by_field_name("type") is not None
                and m.node.child_by_field_name("type").type == "void_type"
            )
            or re.search(
                r"@(?:[\w$]+\.)*(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b",
                m.header(),
            )
        ):
            tests[key] = delta[key]

    def expectations(m):
        if not m or not m.body:
            return []
        return [
            txt(n)
            for n in walk(m.body)
            if n.type == "assert_statement"
            or (
                n.type == "method_invocation"
                and name(n).startswith(("assert", "verify", "fail", "expect"))
            )
        ]

    intent = {}
    for key, op in tests.items():
        old = before.members.get(key)
        new = after.members[key]
        intent[key] = dict(
            change=op,
            method_digest=digest(txt(new.node)),
            before=expectations(old),
            after=expectations(new),
            calls_added=sorted(new.calls - (old.calls if old else set())),
        )
    return dict(
        intent=intent,
        status="READY" if tests else "NO_CHANGED_TEST",
        targets=tests,
        methods=dict(methods),
        unchanged=sorted(
            k
            for k in before.members.keys() & after.members.keys()
            if k not in delta and after.members[k].kind == "method"
        ),
        matched_helpers=matched_helpers,
        removed=sorted(
            k
            for k, v in delta.items()
            if v == "removed"
            and before.members[k].kind == "method"
            and k not in matched_helpers
        ),
        sources=[before.id, after.id],
    )


def resolve(methods, case):
    # An inherited alias is valid only for the exact baseline execution.
    exact = methods.get("@" + case)
    if exact:
        return exact[0] if len(exact) == 1 else None
    if methods.get(case.removesuffix("()")) == [case]:
        return case
    stem = case.split("(", 1)[0].split("[", 1)[0]
    options = methods.get(stem, [])
    if len(options) == 1:
        return options[0]
    signature = case.split(")[", 1)[0] + ")" if ")[" in case else case
    return signature if signature in options else None


def suite(folder, label):
    def read(suffix):
        return json.loads((folder / (label + suffix + ".json")).read_bytes())

    rows, ids, errors = read(""), read("-ids"), read("-errors")
    require(
        rows
        and rows.keys() == ids.keys()
        and all(ids.values())
        and len(set(ids.values())) == len(ids),
        "incomplete test identity",
    )
    require(
        set(errors) == {k for k, v in rows.items() if v in ("ERROR", "FAIL")},
        "missing failure details",
    )
    return {k: (ids[k], v, errors.get(k)) for k, v in rows.items()}


def assess(plan, baseline, folder, base, result):
    if plan["status"] != "READY":
        return dict(status=plan["status"])
    if result.get("paired", {}).get("status") != "MATCH":
        return dict(status="NO_PAIRED_REPLAY")
    if any(
        report.get(label, {}).get("status") != "COMPLETE"
        for report in (base, result)
        for label in ("legacy", "control", "focus")
    ):
        return dict(status="INCOMPLETE_SUITES")
    try:
        old, new = [suite(d, "focus") for d in (baseline, folder)]
        pre, post = [suite(d, "control") for d in (baseline, folder)]
        legacy, updated = [suite(d, "legacy") for d in (baseline, folder)]
        paired = suite(folder / "paired", "focus")
        return compare(plan, old, new, pre, post, legacy, updated, paired)
    except (OSError, ValueError, KeyError):
        return dict(status="INCOMPLETE_EVIDENCE")


def compare(plan, old, new, pre, post, legacy, updated, paired):
    def stable(a, b):
        return a.keys() == b.keys() and all(
            a[k][0] == b[k][0] and (a[k][1] == "SKIP") == (b[k][1] == "SKIP") for k in a
        )

    if not all(
        stable(x, y)
        for x, y in ((old, new), (new, paired), (pre, post), (legacy, updated))
    ):
        return dict(status="UNSTABLE_IDS")
    if new != paired:
        return dict(status="UNSTABLE_REPLAY")
    mapping = {k: resolve(plan["methods"], k) for k in old}
    target = {k for k, v in mapping.items() if v in plan["targets"]}
    missing = set(plan["targets"]) - set(mapping.values())

    def newly_broken(a, b):
        return sorted(
            k for k in a if a[k][1] == "PASS" and b[k][1] in ("FAIL", "ERROR")
        )

    conflicts = newly_broken(legacy, updated)
    old_contract = newly_broken(pre, post)
    drift = []
    other = []
    for k, row in new.items():
        if k in target or row[1] not in ("FAIL", "ERROR"):
            continue
        if mapping[k] in plan["unchanged"] and row == old[k] == pre.get(k) == post.get(
            k
        ):
            drift.append(k)
        else:
            other.append(k)
    fixed = sorted(k for k in target if old[k][1] == "FAIL" and new[k][1] == "PASS")
    recovered = sorted(
        k for k in target if old[k][1] == "ERROR" and new[k][1] == "PASS"
    )
    pending = sorted(k for k in target if new[k][1] != "PASS")
    unclear = sorted(
        k
        for k in fixed + recovered
        if (
            plan["targets"][mapping[k]] == "modified"
            and (k not in pre or pre[k][:2] != (old[k][0], "PASS"))
        )
        or (plan["targets"][mapping[k]] == "added" and k in pre)
    )
    if missing or pending or plan["removed"] or unclear:
        status = "INCOMPLETE_TARGET"
    elif not fixed and not recovered:
        status = "NO_TARGET_DELTA"
    elif conflicts or old_contract:
        status = "TARGET_WITH_CONFLICT"
    elif (
        other or any(v[1] in ("FAIL", "ERROR") for v in legacy.values()) or pre != post
    ):
        status = "TARGET_WITH_UNRESOLVED_FAILURE"
    elif recovered:
        status = "TARGET_RUNTIME_RECOVERY"
    else:
        status = "TARGET_ASSERTIONS_FIXED"
    return dict(
        status=status,
        targets=sorted(target),
        missing=sorted(missing),
        pending=pending,
        unclear=unclear,
        fixed=fixed,
        recovered=recovered,
        unchanged_failures=sorted(drift),
        other_failures=sorted(other),
        legacy_regressions=conflicts,
        control_regressions=old_contract,
    )


def rollback_suite(folder):
    # Absolute sites are comparable only on the exact same compiled tests.
    # Projected source comparisons have their own method-relative site check.
    rows = suite(folder, "focus")
    for xml in sorted((folder / "focus-xml").glob("TEST-*.xml")):
        for case in ET.parse(xml).iter("testcase"):
            owner = case.get("classname")
            key = owner + "#" + case.get("name")
            failure = case.find("failure")
            if failure is None or key not in rows or not rows[key][2]:
                continue
            frame = re.search(
                r"(?m)^\s*at (?:[^/\s]+/)?("
                + re.escape(owner)
                + r"\.[^\s(]+\([^()\n]+:\d+\))",
                failure.text or "",
            )
            if frame:
                rows[key][2]["site"] = frame[1]
    return rows


def confirm(verifier, folder, evidence):
    """Remove just the overlay and replay the original test binaries in a fresh JVM."""
    if not evidence.get("fixed") and not evidence.get("recovered"):
        return evidence
    dest = folder / "rollback"
    dest.mkdir()
    result = verifier.suite(
        dest, "focus", verifier.libs, verifier.baseline / "focus-classes"
    )
    reproduced = False
    if result["status"] == "COMPLETE":
        try:
            from .reproducibility import rollback_comparison

            original = [rollback_suite(verifier.baseline)]
            restored = [rollback_suite(dest)]
            if isinstance(getattr(verifier, "observations", None), dict):
                # Use the independently replayed pre-candidate run too. Neither
                # a lucky first failure nor a matching test name is sufficient.
                original.append(rollback_suite(verifier.root / "acceptance/original"))
                repeat = folder / "rollback-repeat"
                repeat.mkdir()
                outcome = verifier.suite(
                    repeat, "focus", verifier.libs, verifier.baseline / "focus-classes"
                )
                restored.append(
                    rollback_suite(repeat) if outcome["status"] == "COMPLETE" else {}
                )
            detail = rollback_comparison(original, restored)
            evidence = dict(evidence, rollback_evidence=detail)
            reproduced = detail["status"] == "EXACT"
        except (OSError, ValueError, KeyError, ET.ParseError):
            pass
    if not reproduced:
        return dict(
            evidence,
            status="ROLLBACK_UNCONFIRMED",
            provisional=evidence["status"],
            rollback=False,
        )
    return dict(evidence, rollback=True)


def next_step(report):
    """Choose the next kind of work separately from acceptance."""
    status = report["status"]
    proof = report.get("precision", {})
    blockers = (report.get("readiness") or {}).get("blockers", [])
    decision = report.get("contract_decision", {})
    if decision.get("action") == "REVIEW_CONTRACT":
        observed = decision["facts"]["expectations"]
        if observed.get("EXCEPTION_EXPECTED_BEFORE_PATCH"):
            return "REVIEW_PRIOR_BEHAVIOR_CHANGE"
        return "REVIEW_CHANGED_EXPECTATION"
    if status == "LEGACY_CONFLICT":
        facts = report.get("semantic_replay", {}).get("legacy_conflicts", {})
        if facts.get("SAME_ID_DIFFERENT_OUTCOME"):
            return "COMPARE_TEST_EXPECTATIONS"
        if facts.get("REMOVED_UPSTREAM"):
            return "REVIEW_REMOVED_TEST"
    if status == "HISTORICAL_REVIEW":
        return "REVIEW_HISTORICAL_EVIDENCE"
    if report.get("accepted"):
        return "REVIEW_CANDIDATE"
    resolved = (report.get("history") or {}).get("status") == "FILE_MINIMAL"
    if resolved and status == "PREREQUISITE_REVIEW":
        return "REVIEW_PREREQUISITES"
    if "MISSING_SIGNATURE_TYPE" in blockers and not resolved:
        return "RESOLVE_PREREQUISITES"
    if (
        "LEGACY_BASELINE_UNAVAILABLE" in blockers
        or status == "LEGACY_BASELINE_UNAVAILABLE"
    ):
        return "REBUILD_BASELINE"
    if status in ("API_REVIEW", "CONTRACT_REVIEW", "SEMANTIC_REVIEW", "BINDING_REVIEW"):
        return "REVIEW_CONTRACT"
    if (
        status == "LEGACY_CONFLICT"
        or proof.get("legacy_regressions")
        or proof.get("control_regressions")
    ):
        return "REVIEW_COMPATIBILITY"
    if proof.get("rollback") and proof["status"] in (
        "TARGET_ASSERTIONS_FIXED",
        "TARGET_RUNTIME_RECOVERY",
    ):
        if proof.get("recovered"):
            return "REVIEW_RUNTIME_CHANGE"
        return "REVIEW_PREEXISTING_FAILURES"
    if status == "NO_DELTA" or "NO_DELTA" in blockers:
        return "REQUIRE_FAILING_TEST"
    if proof.get("status") in (
        "ROLLBACK_UNCONFIRMED",
        "UNSTABLE_IDS",
        "UNSTABLE_REPLAY",
    ) or status in ("FOCUS_UNVERIFIED", "BASELINE_NOT_COMPILABLE", "LEGACY_UNVERIFIED"):
        return "RESTORE_TESTS"
    if status == "FOCUS_FAILED" and proof.get("pending"):
        return "ADAPT_BEHAVIOR"
    if status == "BLOCKED":
        return "REVIEW_MIGRATION_SCOPE"
    if status == "COMPILE_ERROR":
        return "REVIEW_COMPILATION"
    return "REVIEW_EVIDENCE"
