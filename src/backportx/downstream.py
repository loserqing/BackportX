"""Bounded transfer of a missing producer step on a shared local value."""

from collections import deque

from .graph import same
from .lineage import bound_key
from .model import changed, name, require, txt, walk
from .port import apply_edits
from .projection import children, sig
from .verify import load, save


def paths(snapshot, roots, bindings):
    """Shortest in-snapshot paths, including calls in lambdas, never name matches."""
    require(bindings.get("status") == "OK", "missing compiler bindings")
    found = {k: [k] for k in roots}
    queue = deque(sorted(roots))
    while queue:
        key = queue.popleft()
        member = snapshot.members[key]
        if not member.body or len(found[key]) >= 5:
            continue
        for node in walk(member.body):
            if node.type != "method_invocation":
                continue
            callee = bound_key(bindings["calls"], member, node)
            if callee in snapshot.members and callee not in found:
                found[callee] = [*found[key], callee]
                queue.append(callee)
                require(len(found) <= 128, "downstream scope too wide")
    return found


def extension(old, donor):
    """Only a fluent suffix with literal arguments. Keep all consumers intact."""
    if not old.body or not donor.body:
        return

    def locals_in(member):
        return [
            n
            for n in walk(member.body)
            if n.type == "variable_declarator"
            and n.parent.type == "local_variable_declaration"
        ]

    a, b = locals_in(old), locals_in(donor)
    if len(a) != len(b):
        return
    diffs = [(x, y) for x, y in zip(a, b) if sig(x) != sig(y)]
    if len(diffs) != 1:
        return
    x, y = diffs[0]
    start, end = x.child_by_field_name("value"), y.child_by_field_name("value")
    block = x.parent.parent
    if (
        not start
        or not end
        or start.type != "method_invocation"
        or name(x) != name(y)
        or block.type != "block"
    ):
        return
    uses = set()
    for stmt in children(block):
        if stmt.start_byte < x.end_byte:
            continue
        for n in walk(stmt):
            if n.type != "identifier" or txt(n) != name(x):
                continue
            if n.parent.type in ("assignment_expression", "update_expression"):
                return
            if n.parent.type in ("argument_list", "return_statement") or (
                n.parent.type == "method_invocation"
                and n == n.parent.child_by_field_name("object")
            ):
                uses.add(stmt.start_byte)
    if len(uses) < 2:
        return
    node = end
    for _ in range(4):
        if (
            not node
            or node.type != "method_invocation"
            or any(
                a.type
                not in {"true", "false", "decimal_integer_literal", "string_literal"}
                for a in children(node.child_by_field_name("arguments"))
            )
        ):
            return
        node = node.child_by_field_name("object")
        if node and sig(node) == sig(start):
            return start, end


def project(pre, post, old, candidate, roots, upstream, current):
    require(
        0 < len(roots) <= 8
        and all(same(candidate.members[k], post.members[k]) for k in roots),
        "main change not transferred intact",
    )
    before = paths(post, roots, upstream)
    now = paths(candidate, roots, current)
    hits = []
    for k in sorted((before.keys() & now.keys()) - set(roots)):
        src = post.members[k]
        dst = candidate.members[k]
        if (
            src.kind != "method"
            or before[k] != now[k]
            or not same(src, pre.members.get(k))
            or not same(dst, old.members.get(k))
            or same(src, dst)
        ):
            continue
        pair = extension(dst, src)
        if not pair:
            continue
        x, y = pair
        revised = apply_edits(candidate, [(dst.path, x.start_byte, x.end_byte, txt(y))])
        if same(revised.members[k], src) and changed(candidate, revised) == {
            k: "modified"
        }:
            hits.append((revised, k))
        require(len(hits) <= 1, "ambiguous producer changes")
    require(hits, "no isolated shared producer change")
    revised, key = hits[0]
    return revised, key, now[key]


def bound_sequence(member, bindings):
    # The methods have identical tokens, so pair every call by syntax order.
    values = []
    for n in walk(member.body):
        if n.type in {"method_invocation", "object_creation_expression"}:
            key = f"{member.path}:{n.start_byte}:{n.end_byte}"
            value = bindings["calls"].get(key, {}).get("signature")
            require(value, "unbound downstream call")
            values.append(value)
    return values


def transfer(v, pre, post, old, candidate, roots):
    def read(label):
        path = v.baseline.parent / label / "bindings.json"
        require(path.is_file(), "missing javac results")
        return load(path)

    donor = read("upstream-javac")
    updated, key, path = project(
        pre, post, old, candidate, roots, donor, read("candidate-javac")
    )
    compiled = v.bind("producer-javac", updated)
    m, n = post.members[key], updated.members[key]
    require(
        compiled.get("status") == "OK"
        and bound_sequence(m, donor) == bound_sequence(n, compiled),
        "downstream method bindings changed",
    )
    save(
        v.root / "producer.json",
        dict(member=key, path=path, source=post.id, candidate=updated.id),
    )
    return updated
