"""Separate method witnesses from effects outside the measured assertion set."""

from .acceptance import replay
from .migration import compile_trial
from .model import changed, digest, require, txt
from .port import apply_edits
from .precision import rollback_suite
from .reproducibility import nonportable
from .semantic_assessment import inventory
from .verify import save
from .rollback_dependencies import restore

LIMIT = 4


def swap(dest, source, key):
    a, b = dest.members[key], source.members[key]
    return apply_edits(
        dest, [(a.path, a.node.start_byte, a.node.end_byte, txt(b.node))]
    )


def compare(rows, fixed):
    """A change alone cannot explain a fix if it is necessary only in combination."""
    before, after, only, without = rows
    if not fixed or any(not r or r.keys() != before.keys() for r in rows):
        return "INCONCLUSIVE"
    if any(
        nonportable(r)
        or any(
            v[0] != before[k][0] or v[1] not in ("PASS", "FAIL") for k, v in r.items()
        )
        for r in rows
    ):
        return "INCONCLUSIVE"
    if {k for k, v in before.items() if v[1] == "FAIL"} != set(fixed) or any(
        v[1] != "PASS" for v in after.values()
    ):
        return "INCONCLUSIVE"
    if any(not before[k][2] or not before[k][2].get("site") for k in fixed):
        return "INCONCLUSIVE"
    if only == before and without == after:
        return "INCIDENTAL_TO_OBSERVED_FIX"
    if only == after and without == before:
        return "FIX_WITNESS"
    if any(without[k] == before[k] for k in fixed):
        return "INTERACTING_CHANGE"
    return "INCONCLUSIVE"


def probe(v, root, source):
    trial = compile_trial(v, root, source.id, source.sources)
    require(trial["compiled"], "projection does not compile")
    d = root / source.id
    classes = d / "classes"
    stamp = inventory(classes)
    require(stamp, "empty projection")
    tests = v.baseline / "focus-classes"
    runs = []
    for label in ("first", "repeat"):
        path = d / label
        require(
            replay(v, path, "focus", [classes, *v.libs], tests), "missing focus run"
        )
        runs.append(rollback_suite(path))
    require(stamp == inventory(classes) and runs[0] == runs[1], "unstable projection")
    return runs[0], digest(stamp)


def attribute(v, pre, post, target, candidate, report):
    root = v.root / "attribution"
    root.mkdir()
    precision = report.get("precision", {})
    fixed = precision.get("fixed") or []
    gate = report.get("historical_acceptance", {})
    matched = gate.get("body_replay", {})
    methods = report.get("intent", {}).get("effectiveness", {}).get("methods", {})
    stable = (
        precision.get("rollback") is True
        and precision.get("status") == "TARGET_ASSERTIONS_FIXED"
    )
    members = {}
    delta = changed(pre, post)
    cache = {}

    def run(s):
        if s.id not in cache:
            cache[s.id] = probe(v, root, s)
        return cache[s.id]

    checks = 0
    for k in sorted(delta.keys() | methods.keys()):
        row = members[k] = dict(role="INCONCLUSIVE", change=delta.get(k))
        method = methods.get(k, {})
        verified = matched.get(k, {})
        if (
            stable
            and verified.get("status") == "CONFIRMED"
            and method.get("execution") == "EXECUTED"
            and method.get("status") == "ASSERTION_SENSITIVE"
            and verified.get("matched")
            and set(verified["matched"]) <= set(fixed)
        ):
            row.update(role="FIX_WITNESS", assertions=verified["matched"])
            continue
        if (
            k not in pre.members
            or k not in post.members
            or k not in target.members
            or k not in candidate.members
        ):
            row.update(reason="UNALIGNED_MEMBER")
            continue
        member = pre.members[k]
        if member.kind == "method" and method.get("status") != "EXECUTED_NO_DIFFERENCE":
            row.update(reason=method.get("status", "NO_BODY_WITNESS"))
            continue
        row.update(
            kind=member.kind,
            retained=txt(target.members[k].node) == txt(candidate.members[k].node),
            modifiers_changed=sorted(member.flags ^ post.members[k].flags),
        )
        if not stable or member.kind not in {"field", "method"} or checks >= LIMIT:
            row.update(reason="UNSTABLE_OR_UNSUPPORTED")
            continue
        checks += 1
        try:
            only, without = swap(pre, post, k), swap(post, pre, k)
            if member.kind == "method":
                only, added = restore(v, root, f"only-{checks}", post, only, k)
                without, removed = restore(
                    v, root, f"without-{checks}", pre, without, k
                )
                if added or removed:
                    row["restored_references"] = dict(only=added, without=removed)
            variants = [pre, post, only, without]
            results = [run(s) for s in variants]
            require(
                results[0][0] == rollback_suite(v.baseline),
                "different baseline failure",
            )
            row.update(
                role=compare([x for x, _ in results], fixed),
                sources=[s.id for s in variants],
                classes=[h for _, h in results],
                observations=[digest(x) for x, _ in results],
            )
        except (KeyError, ValueError, OSError) as error:
            row.update(reason=str(error)[:180])
    result = dict(diagnostic_only=True, members=members)
    save(root / "summary.json", result)
    return result
