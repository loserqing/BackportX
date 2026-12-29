"""Plan a bounded DAG from explicitly supplied Java changes. No repository search."""

from collections import defaultdict

from .lineage import bound_key, key_for, types_at, PRIMITIVES
from .model import COMMENT, changed, name, require, tokens, txt, walk

ROOT = "@patch"


def same(a, b):
    return a is b or (
        a is not None
        and b is not None
        and tuple(tokens(a.node)) == tuple(tokens(b.node))
    )


def arity(node):
    return (
        sum(x.type not in COMMENT | {"receiver_parameter"} for x in node.named_children)
        if node
        else 0
    )


def refs(snapshot, member, bindings=None):
    info = snapshot.files[member.path]
    imports = {
        i.split(".")[-1][:-1]: i[7:-1]
        for i in info["imports"]
        if not i.startswith("import static ")
    }
    for node in walk(member.node):
        if node.type == "object_creation_expression":
            obj = txt(node.child_by_field_name("type")).split("<")[0]
            symbol = obj.split(".")[-1]
        elif node.type in ("method_invocation", "field_access"):
            obj = txt(node.child_by_field_name("object"))
            symbol = name(node) or txt(node.child_by_field_name("field"))
        else:
            continue
        if obj in ("", "this"):
            owner = member.owner
        elif "." in obj:
            owner = obj
        else:
            owner = imports.get(obj, ".".join(filter(None, [info["package"], obj])))
        count = (
            None
            if node.type == "field_access"
            else arity(node.child_by_field_name("arguments"))
        )
        key = bound_key(bindings, member, node) if count is not None else None
        if key and key in snapshot.members:
            resolved = snapshot.members[key]
            yield next(signatures(resolved)), key
        else:
            types = (
                types_at(member, node)
                if count is not None and bindings is None
                else None
            )
            yield (
                (owner, symbol, count),
                key_for(owner, symbol, types)
                if types and set(types) <= PRIMITIVES | {"String"}
                else None,
            )


def signatures(member):
    if member.kind == "method":
        yield (
            member.owner,
            name(member.node),
            arity(member.node.child_by_field_name("parameters")),
        )
    if member.kind == "field":
        for symbol in member.symbol.split(","):
            yield (member.owner, symbol, None)


def plan(before, up, target, catalog, bindings=None):
    require(len(catalog) <= 32, "too many prerequisite changes")
    pairs = {ROOT: (before, up)}
    for label, a, b in catalog:
        require(label and label not in pairs, "ambiguous prerequisite label")
        pairs[label] = (a, b)
    delta = {label: changed(a, b) for label, (a, b) in pairs.items()}
    providers, index = defaultdict(list), defaultdict(set)
    for label, changes in delta.items():
        if label == ROOT:
            continue
        for k, op in changes.items():
            if op != "removed":
                providers[k].append(label)
    for snapshot in [target, *(s for pair in pairs.values() for s in pair)]:
        for m in snapshot.members.values():
            for sig in signatures(m):
                index[sig].add(m.key)

    edges, order, active = [], [], set()

    def visit(label):
        require(label not in active, "cyclic prerequisite at " + label)
        if label in order:
            return
        active.add(label)
        a, b = pairs[label]
        links = defaultdict(dict)

        def sources(k):
            return [
                p
                for p in providers[k]
                if p != label
                and (
                    k.split("#")[0] not in a.classes
                    or same(pairs[p][1].members[k], a.members.get(k))
                )
            ]

        for k, op in delta[label].items():
            if k in a.members and not same(a.members[k], target.members.get(k)):
                options = sources(k)
                require(len(options) <= 1, "ambiguous prerequisite base " + k)
                if options:
                    links[options[0]][k] = "changed member base"
            if op == "removed":
                continue
            for sig, match in refs(
                b, b.members[k], bindings if label == ROOT else None
            ):
                owner, symbol, count = sig
                keys = index.get(sig, set())
                if owner in a.classes:
                    keys = keys & a.members.keys()
                if match in keys:
                    keys = {match}
                missing = {
                    h for h in keys if h not in target.members and h not in delta[label]
                }
                matches = {h: sources(h) for h in missing}
                candidates = {p for options in matches.values() for p in options}
                if not candidates:
                    continue
                # Multiple overloads are admissible only as one indivisible change.
                require(
                    len(candidates) == 1
                    and not keys & target.members.keys()
                    and all(matches.values()),
                    "ambiguous prerequisite overload " + owner + "#" + symbol,
                )
                provider = next(iter(candidates))
                for h in sorted(missing):
                    links[provider][h] = (
                        ("field " if count is None else "call ")
                        + symbol
                        + ("" if count is None else "/" + str(count))
                        + " from "
                        + k
                    )

        for provider in sorted(links):
            pre, post = pairs[provider]
            for h in delta[provider]:
                member = post.members.get(h) or pre.members[h]
                if member.path in a.sources:
                    require(
                        same(post.members.get(h), a.members.get(h)),
                        "unverified prerequisite delta " + h,
                    )
            visit(provider)
            edges.append(
                dict(provider=provider, consumer=label, evidence=links[provider])
            )
        active.remove(label)
        order.append(label)

    visit(ROOT)
    nodes = {
        k: dict(
            before=pairs[k][0].id,
            after=pairs[k][1].id,
            members=sorted(delta[k]),
            files=sorted(pairs[k][0].sources),
        )
        for k in order
    }
    return dict(order=order, nodes=nodes, edges=edges)


def scope(before, after, target, catalog, bindings=None):
    """Limit IDs and generated diffs to files actually selected by the graph."""
    from .model import Snapshot

    main = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    require(
        main and main <= before.keys() & after.keys() & target.keys(),
        "existing matching Java paths required",
    )
    available = main.union(*(a.sources.keys() for _, a, _ in catalog))

    def snapshots(paths):
        return (
            Snapshot({k: src[k] for k in sorted(paths & src.keys())})
            for src in (before, after, target)
        )

    a, b, t = snapshots(available)
    if not catalog:
        return a, b, t, []
    graph = plan(a, b, t, catalog, bindings)
    selected = [pair for pair in catalog if pair[0] in graph["order"][:-1]]
    files = main.union(*(x.sources.keys() for _, x, _ in selected))
    require(files <= target.keys(), "missing prerequisite file in target")
    if files != available:
        a, b, t = snapshots(files)
    return a, b, t, selected
