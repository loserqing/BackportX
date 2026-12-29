"""Source-only obligations for a bounded model edit. No oracle or test inputs."""

from collections import Counter
from .model import tokens, txt, walk, name, require


def obligations(before, target):
    """Keep old-only direct effects and early exits in order, plus cleanup blocks."""

    def effects(m):
        for n in m.body.named_children:
            if n.type == "expression_statement":
                yield n
            elif n.type == "if_statement" and not n.child_by_field_name("alternative"):
                if any(
                    x.type in ("throw_statement", "return_statement") for x in walk(n)
                ):
                    yield n
        for n in walk(m.body):
            if n.type == "finally_clause":
                yield n

    pre = Counter(tuple(tokens(n)) for n in effects(before))
    protected = []
    for n in effects(target):
        item = tuple(tokens(n))
        if pre[item]:
            pre[item] -= 1
        else:
            protected.append(n)
    return sorted(protected, key=lambda n: n.start_byte)


def linked_context(member, a, b, t, ops, bindings):
    from .graph import refs

    deps = []
    for owner, label, snapshot in [
        (member, "upstream", b),
        (t.members[member.key], "legacy", t),
    ]:
        for sym, key in refs(
            snapshot, owner, bindings if label == "upstream" else None
        ):
            if not key or key == member.key or key not in snapshot.members:
                continue
            other = snapshot.members[key]
            if other.kind != "method" or not other.body:
                continue
            if other.owner != member.owner and key not in ops:
                continue
            entry = dict(
                side=label,
                declaration=key,
                change=ops.get(key, "existing"),
                body=txt(other.body)[:650],
            )
            if entry not in deps:
                deps.append(entry)
            if len(deps) >= 6:
                return deps
    return deps


def enforce(before, after, target, actual):
    kept = obligations(before, target)
    if kept:
        blocks = [
            (n.start_byte, tuple(tokens(n)))
            for n in [
                *actual.body.named_children,
                *(x for x in walk(actual.body) if x.type == "finally_clause"),
            ]
        ]
        stream = iter(sorted(blocks))
        for node in kept:
            require(
                any(seq == tuple(tokens(node)) for _, seq in stream),
                "model changed a legacy guard or effect",
            )

    def calls(m):
        return {name(n) for n in walk(m.body) if n.type == "method_invocation"}

    require(
        calls(actual) <= calls(after) | calls(target),
        "model introduced an unrelated call",
    )


def compare_bindings(old, updated, baseline, current):
    """Check overload stability of unchanged call expressions at method scope."""
    from collections import defaultdict

    def index(member, info):
        values = defaultdict(Counter)
        if not member.body:
            return values
        for node in walk(member.body):
            if node.type not in {"method_invocation", "object_creation_expression"}:
                continue
            site = f"{member.path}:{node.start_byte}:{node.end_byte}"
            resolved = info["calls"].get(site, {}).get("signature")
            if resolved:
                values[tuple(tokens(node))][resolved] += 1
        return values

    if old is None or not all(
        x and x.get("status") == "OK" and "calls" in x for x in (baseline, current)
    ):
        return dict(status="UNAVAILABLE", checked=0, changes=[])
    changes = []
    checked = 0
    for key in sorted(old.members.keys() & updated.members.keys()):
        first, last = old.members[key], updated.members[key]
        if first.kind != "method" or first.path != last.path:
            continue
        x, y = index(first, baseline), index(last, current)
        for call in sorted(x.keys() & y.keys()):
            count = min(sum(x[call].values()), sum(y[call].values()))
            checked += count
            if sum((x[call] & y[call]).values()) < count:
                changes.append(
                    dict(caller=key, previous=dict(x[call]), candidate=dict(y[call]))
                )
    return dict(
        status="BINDING_DRIFT" if changes else "STABLE",
        checked=checked,
        changes=changes,
    )


def absent_provider_rename(before, after, target, a, b, t, ops):
    """A migrated helper is irrelevant to a legacy path which calls neither API.
    Always surface this as an explicit, review-only retention decision.
    """
    from .lineage import local_call

    if before.header() != after.header() or before.owner != target.owner:
        return None
    x, y = tuple(tokens(before.body)), tuple(tokens(after.body))
    if len(x) != len(y):
        return None
    delta = {(p, q) for p, q in zip(x, y) if p != q}
    if len(delta) != 1:
        return None
    left, right = delta.pop()
    if not left.isidentifier() or not right.isidentifier() or left in y or right in x:
        return None
    if {left, right} & set(tokens(target.body)):
        return None

    def provider(snapshot, method, symbol, status):
        calls = [
            n
            for n in walk(method.body)
            if n.type == "method_invocation" and name(n) == symbol
        ]
        if not calls or not all(local_call(method, c) for c in calls):
            return None
        keys = [
            k
            for k, m in snapshot.members.items()
            if m.owner == method.owner
            and m.kind == "method"
            and name(m.node) == symbol
            and "abstract" in tokens(m.node)
            and not m.body
        ]
        if len(keys) != 1 or ops.get(keys[0]) != status:
            return None
        return snapshot.members[keys[0]]

    prior = provider(a, before, left, "removed")
    new = provider(b, after, right, "added")
    if not prior or not new or prior.key in t.members or new.key in t.members:
        return None
    if tuple(right if k == left else k for k in tokens(prior.node)) != tuple(
        tokens(new.node)
    ):
        return None
    return dict(
        caller=target.key,
        previous=prior.key,
        replacement=new.key,
        decision="review retained legacy implementation without either helper",
    )
