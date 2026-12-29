"""Compare old, upstream-before and upstream-after expectations. No acceptance authority."""

from collections import Counter
import re
from xml.etree import ElementTree as ET

from .conditions import canonical, LITERALS
from .historical_audit import ERRORS
from .effectiveness import is_assertion
from .model import COMMENT, name, require, txt, walk
from .precision import resolve
from .testport import parse
from .verify import command, save


def site(folder, key, *, production=None, xml_root=None):
    """Only a unique frame of the failing test itself can locate the old statement."""
    frames = []
    caller = key.split("(")[0].replace("#", ".")
    directory = xml_root or folder / "candidate/legacy-xml"
    for f in directory.glob("TEST-*.xml"):
        for case in ET.parse(f).iter("testcase"):
            if case.get("classname") + "#" + case.get("name") != key:
                continue
            for failure in [*case.findall("failure"), *case.findall("error")]:
                if production:
                    method = production.key.split("(")[0].replace("#", ".")
                    hits = re.findall(
                        r"\bat " + re.escape(method) + r"\([^()]*:(\d+)\)",
                        failure.text or "",
                    )
                    loc = production.location()
                    require(
                        len(hits) == 1 and loc["start"] <= int(hits[0]) <= loc["end"],
                        "unbound production failure",
                    )
                for line in re.findall(
                    r"\bat " + re.escape(caller) + r"\([^()]*:(\d+)\)",
                    failure.text or "",
                ):
                    frames.append((int(line), failure.get("type", "").split(".")[-1]))
    require(len(frames) == 1, "ambiguous legacy frame")
    return frames[0]


def args(call):
    return [
        n
        for n in call.child_by_field_name("arguments").named_children
        if n.type not in COMMENT
    ]


def direct(node):
    return node.type == "method_invocation" and all(
        x.type in LITERALS for x in args(node)
    )


def checks(member):
    """Restrict matches to top-level direct assertions, with literal invocation arguments."""
    for stmt in member.body.named_children:
        if stmt.type not in {"expression_statement", "local_variable_declaration"}:
            continue
        for node in walk(stmt):
            if node.type != "method_invocation":
                continue
            kind = name(node)
            a = args(node)
            if (
                kind == "assertThrows"
                and len(a) >= 2
                and a[0].type == "class_literal"
                and a[1].type == "lambda_expression"
            ):
                body = a[1].child_by_field_name("body")
                if (
                    body
                    and direct(body)
                    and node.parent.type
                    in ("expression_statement", "variable_declarator")
                ):
                    yield stmt, body, ("throws", txt(a[0]).split(".")[-2])
            elif node.parent == stmt:
                if (
                    kind == "assertEquals"
                    and (len(a) == 2 or len(a) == 3 and a[2].type == "string_literal")
                    and direct(a[1])
                    and a[0].type in LITERALS | {"field_access"}
                ):
                    yield stmt, a[1], ("equals", canonical(a[0]))
                elif (
                    kind in {"assertTrue", "assertFalse"}
                    and len(a) == 1
                    and direct(a[0])
                ):
                    yield stmt, a[0], ("boolean", kind)
                elif direct(node):
                    yield stmt, node, ("returns", None)


def prefix(member, stmt):
    return [
        canonical(n)
        for n in member.body.named_children
        if n.end_byte <= stmt.start_byte and n.type not in COMMENT
    ]


def compare(old, before, targets, line, exception):
    original = [
        (stmt, call, e)
        for stmt, call, e in checks(old)
        if stmt.start_point.row < line <= stmt.end_point.row + 1
    ]
    require(len(original) == 1, "ambiguous statement")
    stmt, call, expected = original[0]

    def matches(member):
        return [(s, e) for s, c, e in checks(member) if canonical(call) == canonical(c)]

    prior = matches(before)
    require(len(prior) == 1, "ambiguous upstream baseline")
    previous, control = prior[0]
    if expected[0] == "returns":
        require(
            control == ("throws", exception)
            and prefix(old, stmt) == prefix(before, previous),
            "different setup",
        )
        hits = [
            (m, s)
            for m in targets
            if m.owner == old.owner
            for s, e in matches(m)
            if e == control and prefix(m, s) == prefix(old, stmt)
        ]
        require(len(hits) == 1, "ambiguous exception expectation")
        member, target = hits[0]
        finding = "EXCEPTION_EXPECTED_BEFORE_PATCH"
    else:
        require(
            is_assertion(exception)
            and expected == control
            and expected[0] in {"equals", "boolean"},
            "uncertain prior expectation",
        )
        changed = [
            (m, s, e) for m in targets if m.key == old.key for s, e in matches(m)
        ]
        require(len(changed) == 1, "ambiguous changed assertion")
        member, target, new = changed[0]
        require(new[0] == expected[0] and new != expected, "no changed expectation")
        finding = "EXPECTED_VALUE_CHANGED_IN_PATCH"
    return dict(
        finding=finding,
        operation=name(call),
        lines=[line, previous.start_point.row + 1, target.start_point.row + 1],
        target=member.key,
    )


def static_ref(v, folder, owner, op, classes, label):
    rc, text = command(
        folder, label, [v.bin / "javap", "-p", "-c", "-classpath", str(classes), owner]
    )
    refs = set(
        re.findall(
            r"\binvokestatic\s+.*// Method (\S+\." + re.escape(op) + r":\S+)", text
        )
    )
    require(not rc and len(refs) == 1, "ambiguous static descriptor")
    return refs.pop()


def observations(context, folder, conflicts, changes):
    if not conflicts:
        return {}
    rows = {k: dict(finding="UNRESOLVED") for k in conflicts}
    if len(rows) > 8:
        return rows
    v = context.v
    try:
        old, prior, after = (
            parse(v.cfg[label]) for label in ("legacy", "control", "focus")
        )
        plan = v.target_tests
        require([prior.id, after.id] == plan["sources"], "test source drift")
        targets = [
            after.members[resolve(plan["methods"], key)]
            for key, (_, status) in changes.items()
            if status == "PASS"
        ]
    except ERRORS:
        return rows
    for i, (key, kind) in enumerate(conflicts.items()):
        if kind not in {"SAME_ID_DIFFERENT_OUTCOME", "REMOVED_UPSTREAM"}:
            continue
        try:
            k = key if key.endswith("()") else key + "()"
            m = old.members[k]
            finding = compare(m, prior.members[k], targets, *site(folder, key))
            if finding["finding"] == "EXPECTED_VALUE_CHANGED_IN_PATCH":
                refs = [
                    static_ref(
                        v,
                        folder,
                        m.owner,
                        finding["operation"],
                        d,
                        f"contract-{i}-{side}",
                    )
                    for side, d in (
                        ("legacy", v.baseline / "legacy-classes"),
                        ("focus", context.classes),
                    )
                ]
                require(refs[0] == refs[1], "descriptor drift")
                finding["static_ref"] = refs[0]
            rows[key] = finding
        except ERRORS:
            continue
    return rows


def decide(report, rows):
    gate = report.get("historical_acceptance", {})
    blockers = set(gate.get("blockers", ()))
    replay = report.get("semantic_replay", {})
    counts = dict(Counter(r["finding"] for r in rows.values()))
    facts = dict(
        expectations=counts,
        target_state=replay.get("status", "UNAVAILABLE"),
        remaining=replay.get("reproduced_pending", 0),
        legacy_regression=bool(rows or report["status"] == "LEGACY_CONFLICT"),
        original_suite_missing=bool(
            blockers
            & {"legacy_unavailable", "focus_unavailable", "control_unavailable"}
        ),
        rollback_missing="full_rollback_unverified" in blockers,
        unexercised=sum(
            x == "NOT_EXERCISED" for x in gate.get("unsupported", {}).values()
        ),
        runtime_only=report["status"] == "RUNTIME_DELTA",
    )
    if report["accepted"]:
        action = "KEEP_VERDICT"
    elif counts.keys() & {
        "EXPECTED_VALUE_CHANGED_IN_PATCH",
        "EXCEPTION_EXPECTED_BEFORE_PATCH",
    }:
        action = "REVIEW_CONTRACT"
    elif facts["original_suite_missing"]:
        action = "RESTORE_TESTS"
    elif facts["target_state"] == "UNAVAILABLE":
        action = "VERIFY_EVIDENCE"
    elif (
        facts["legacy_regression"]
        or facts["remaining"]
        or facts["target_state"] == "TARGETS_PENDING"
    ):
        action = "RETRY_REPAIR"
    else:
        action = "VERIFY_EVIDENCE"
    return dict(action=action, facts=facts, diagnostic_only=True)


def assess(context, folder, report, details):
    rows = observations(
        context, folder, details.get("legacy_sites", {}), details.get("changes", {})
    )
    decision = decide(report, rows)
    report["contract_decision"] = decision
    save(
        folder / "contract-decision.json",
        dict(
            decision,
            sites=rows,
            artifact=report.get("artifact"),
            test_digest=context.lock,
        ),
    )
