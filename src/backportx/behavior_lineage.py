"""Pin and trial one antecedent guard, without importing the rest of its commit."""

import re
from pathlib import Path
from collections import Counter

from .ancestry import History
from .behavior import repeated
from .conditions import canonical
from .contract_decision import site
from .fixture_recovery import independent
from .historical_audit import bytecode, ERRORS
from .migration import compile_trial
from .model import COMMENT, Snapshot, changed, digest, name, require, txt
from .port import apply_edits, diff, generate, merge_body
from .precision import suite
from .proof_completion import aligned
from .verify import load, save


def statements(member):
    return [n for n in member.body.named_children if n.type not in COMMENT]


def guards(member, exception):
    for n in statements(member):
        if n.type != "if_statement" or n.child_by_field_name("alternative"):
            continue
        body = n.child_by_field_name("consequence")
        items = (
            [x for x in body.named_children if x.type not in COMMENT]
            if body.type == "block"
            else [body]
        )
        if len(items) != 1 or items[0].type != "throw_statement":
            continue
        obj = items[0].named_children[0]
        if (
            obj.type == "object_creation_expression"
            and txt(obj.child_by_field_name("type")).split(".")[-1] == exception
        ):
            yield n


def single_insertion(before, after, expected):
    a, b = ([canonical(n) for n in statements(m)] for m in (before, after))
    require(expected not in a and b.count(expected) == 1, "ambiguous guard")
    b.remove(expected)
    require(a == b, "other changes in method")


def project(history, pre, post, old, operation, exception):
    choices = []
    for key, op in changed(pre, post).items():
        m = pre.members.get(key)
        if (
            op != "modified"
            or not m
            or m.kind != "method"
            or name(m.node) != operation
            or key not in old.members
        ):
            continue
        present = {
            canonical(n)
            for other in (old, post)
            for n in statements(other.members[key])
        }
        choices.extend(
            (key, n) for n in guards(m, exception) if canonical(n) not in present
        )
    require(len(choices) == 1, "no unique replaced guard")
    key, node = choices[0]
    path = pre.members[key].path
    lo, hi = node.start_point.row + 1, node.end_point.row + 1
    blame = history.git(
        "blame", "--porcelain", "-L", f"{lo},{hi}", history.base, "--", path
    )
    revs = set(re.findall(r"^([a-f0-9]{40,64}) \d+ \d+(?: \d+)?$", blame, re.M))
    require(len(revs) == 1, "ambiguous guard provenance")
    rev = revs.pop()
    parents = history.git("show", "-s", "--format=%P", rev).split()
    require(len(parents) == 1, "missing or merged parent")
    parent = parents[0]
    history.git("merge-base", "--is-ancestor", history.old, parent)
    history.git("merge-base", "--is-ancestor", rev, history.base)
    left, right = (
        Snapshot({path: history.read(r, path)}).members[key] for r in (parent, rev)
    )
    expected = canonical(node)
    require(left.header() == right.header(), "declaration drift")
    single_insertion(left, right, expected)
    base = old.members[key]
    body = merge_body(txt(left.body), txt(right.body), txt(base.body))
    require(body, "conflicting guard projection")
    mid = apply_edits(
        old, [(base.path, base.body.start_byte, base.body.end_byte, body)]
    )
    require(changed(old, mid) == {key: "modified"}, "scope drift")
    single_insertion(base, mid.members[key], expected)
    return mid, dict(
        member=key,
        parent=parent,
        commit=rev,
        lines=[lo, hi],
        guard_sha256=digest(expected),
        target=history.old,
        upstream_base=history.base,
        source=mid.id,
    )


def trial(v, context, root, label, snap, targets, legacy):
    require(
        compile_trial(v, root, label, snap.sources)["compiled"],
        label + " compile failed",
    )
    folder = root / label
    classes = folder / "classes"
    lock = bytecode(classes)
    libs = [classes, *v.libs]
    old_classes = context.v.baseline / "legacy-classes"
    independent(context.classes, libs)
    independent(old_classes, libs)
    a = repeated(v, folder / "target", "focus", libs, context.classes)
    b = repeated(v, folder / "legacy", "legacy", libs, old_classes)
    require(bytecode(classes) == lock, "compiled layer drift")
    aligned(targets, a)
    aligned(legacy, b)
    return a, b


def migrate(v, context, root, pre, post, old, candidate, history, pins):
    if pins:
        history = History(Path(pins[0]), pins[1], pins[2], pre, old)
    require(
        history and context.legacy.get("status") == "STABLE",
        "pinned history and stable old suite required",
    )
    evidence = load(v.root / "contract-decision.json")
    cases = [
        (k, r)
        for k, r in evidence["sites"].items()
        if r["finding"] == "EXCEPTION_EXPECTED_BEFORE_PATCH"
    ]
    require(len(cases) == 1, "ambiguous antecedent")
    test, record = cases[0]
    _, exception = site(v.root, test)
    mid, proof = project(history, pre, post, old, record["operation"], exception)
    site(v.root, test, production=candidate.members[proof["member"]])
    save(root / "provenance.json", proof)
    (root / "prerequisite.patch").write_text(diff(old.sources, mid.sources))
    legacy = suite(context.v.baseline, "legacy")
    targets = suite(v.root / "semantic-replay/run", "focus")
    require(all(r[1] == "PASS" for r in legacy.values()), "unclean legacy suite")
    a, b = trial(v, context, root, "prerequisite", mid, targets, legacy)
    failed = {k: r[1] for k, r in b.items() if r[1] != "PASS"}
    data = dict(
        proof,
        legacy_regressions=failed,
        target_counts=dict(Counter(r[1] for r in a.values())),
        status="PREREQUISITE_REGRESSION" if failed else "PREREQUISITE_TRIAL",
    )
    original = suite(v.root / "candidate", "legacy")[test]
    data["same_legacy_failure"] = b[test] == original and test in failed
    data["same_exception_type"] = (
        test in failed
        and b[test][1] == original[1] == "ERROR"
        and b[test][2]["type"] == original[2]["type"]
    )
    data["old_suite_count"] = len(b)
    if data["same_exception_type"]:
        site(
            v.root,
            test,
            production=mid.members[proof["member"]],
            xml_root=root / "prerequisite/legacy/run/legacy-xml",
        )
    try:
        _, composed, _ = generate(pre.sources, post.sources, mid.sources)
        (root / "composed.patch").write_text(diff(old.sources, composed.sources))
        full, reg = trial(v, context, root, "composed", composed, targets, legacy)
        data.update(
            composed=composed.id,
            same_candidate=composed.id == candidate.id,
            composed_targets_match=full == targets,
            composed_legacy_match=reg == legacy,
        )
    except ERRORS as exc:
        data["composition_blocker"] = str(exc)[:160]
    return data
