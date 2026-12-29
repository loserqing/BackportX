"""Bounded call-site evidence for Java backports. No checkout or history search."""

from collections import defaultdict
from .model import COMMENT, name, parts, txt, walk, tokens, require

PRIMITIVES = {"int", "long", "short", "byte", "char", "boolean", "float", "double"}


def arguments(node):
    group = node.child_by_field_name("arguments")
    return [n for n in group.named_children if n.type not in COMMENT] if group else []


def formals(member):
    group = member.node.child_by_field_name("parameters")
    if not group:
        return {}
    return {
        name(p): parts(p.child_by_field_name("type"))
        for p in group.named_children
        if p.type == "formal_parameter" and not p.child_by_field_name("dimensions")
    }


def types_at(member, node):
    """Use formal variables and unambiguous literals only. Unknown never means Object."""
    types = formals(member)
    args = arguments(node)
    result = []
    for arg in args:
        if arg.type == "identifier" and txt(arg) in types:
            result.append(types[txt(arg)])
        elif arg.type in {"true", "false"}:
            result.append("boolean")
        elif arg.type == "decimal_integer_literal":
            result.append("long" if txt(arg).lower().endswith("l") else "int")
        elif arg.type == "character_literal":
            result.append("char")
        elif arg.type == "string_literal":
            result.append("String")
        else:
            return None
    return tuple(result)


def key_for(owner, symbol, types):
    return owner + "#" + symbol + "(" + ",".join(types) + ")"


def calls(member):
    if not member.body:
        return

    def visit(n):
        if n.type in {
            "class_body",
            "class_declaration",
            "lambda_expression",
            "interface_declaration",
            "record_declaration",
        }:
            return
        if n.type in {"method_invocation", "object_creation_expression"}:
            yield n
        for c in n.named_children:
            yield from visit(c)

    yield from visit(member.body)


def local_call(member, n):
    return n.type == "method_invocation" and parts(n.child_by_field_name("object")) in (
        "",
        "this",
        member.owner.rsplit(".", 1)[-1].split("$")[-1],
    )


def index_methods(snapshot):
    index = defaultdict(list)
    for m in snapshot.members.values():
        if m.node.type == "method_declaration":
            index[m.owner, name(m.node)].append(m)
    return index


def primitive_expression(m):
    """Compare only a closed expression over primitive arguments, without method calls."""
    params = formals(m)
    if (
        not m.body
        or m.flags != {"static", "private"}
        or not params
        or len(params)
        != len(
            [
                p
                for p in m.node.child_by_field_name("parameters").named_children
                if p.type not in COMMENT
            ]
        )
        or not set(params.values()) <= PRIMITIVES
        or parts(m.node.child_by_field_name("type")) not in PRIMITIVES
        or "@" in m.header()
        or "throws" in m.header()
    ):
        return None
    statements = [x for x in m.body.named_children if x.type not in COMMENT]
    if len(statements) != 1 or statements[0].type != "return_statement":
        return None
    if any(
        n.type
        in {
            "method_invocation",
            "object_creation_expression",
            "field_access",
            "assignment_expression",
            "update_expression",
            "array_access",
            "lambda_expression",
            "instanceof_expression",
            "type_identifier",
        }
        or (n.type == "identifier" and txt(n) not in params)
        for n in walk(m.body)
    ):
        return None
    return parts(m.node.child_by_field_name("type")), list(tokens(m.body))


def alias(helper, old, ops):
    base = primitive_expression(helper)
    if not base:
        return None
    src = formals(helper)
    found = []
    for m in old.members.values():
        if (
            m.owner != helper.owner
            or m.key in ops
            or m.node.type != "method_declaration"
        ):
            continue
        dst = formals(m)
        if sorted(src.values()) != sorted(dst.values()):
            continue
        candidate = primitive_expression(m)
        if not candidate or base[0] != candidate[0]:
            continue
        types = list(src.values())
        if types == list(dst.values()):
            order = list(range(len(types)))
        elif len(set(types)) == len(types):
            order = [types.index(v) for v in dst.values()]
        else:
            continue
        translate = {k: list(src)[i] for k, i in zip(dst, order)}
        if [translate.get(tok, tok) for tok in candidate[1]] == base[1]:
            found.append((m, order))
    require(len(found) <= 1, "ambiguous legacy API " + helper.key)
    return found[0] if found else None


def bound_key(bindings, member, node):
    if bindings is None:
        return None
    site = f"{member.path}:{node.start_byte}:{node.end_byte}"
    return bindings.get(site, {}).get("declaration")


def resolve_calls(ops, up, old, bindings=None):
    """Resolve typed local calls recursively, emitting only minimal name/argument edits."""
    inferred = []
    edges = []
    mappings = []
    edits = []
    active = set()
    idx = index_methods(up)
    legacy = index_methods(old)

    def visit(key):
        require(key not in active, "cyclic inferred prerequisite " + key)
        if key in inferred:
            return
        m = up.members[key]
        active.add(key)
        for n in calls(m):
            if not local_call(m, n):
                continue
            dep = bound_key(bindings, m, n)
            if bindings is not None and (not dep or not dep.startswith(m.owner + "#")):
                continue
            types = (
                types_at(m, n)
                if dep is None
                else tuple(formals(up.members[dep]).values())
            )
            if types is None:
                if key not in ops and not any(
                    x.key in old.members or x.key in ops for x in idx[m.owner, name(n)]
                ):
                    raise ValueError(
                        "unresolved prerequisite call " + key + " -> " + name(n)
                    )
                continue
            dep = dep or key_for(m.owner, name(n), types)
            if dep in ops or dep in old.members:
                if ops.get(dep) == "added" and dep != key:
                    edges.append(
                        dict(consumer=key, provider=dep, evidence="provided by patch")
                    )
                continue
            helper = up.members.get(dep)
            if not helper or "static" not in helper.flags or not helper.body:
                if key not in ops and not any(
                    x.key in old.members or x.key in ops for x in idx[m.owner, name(n)]
                ):
                    raise ValueError(
                        "unresolved prerequisite call " + key + " -> " + name(n)
                    )
                continue
            if not types and "private" not in helper.flags:
                continue
            if helper.flags & {"public", "protected"}:
                # Preserve compatible overload families, never expand to a new public name.
                if (
                    key not in ops
                    or not legacy[m.owner, name(n)]
                    or not all(a.type == "identifier" for a in arguments(n))
                ):
                    continue
            match = alias(helper, old, ops) if types_at(m, n) == types else None
            if match:
                target, order = match
                ident = n.child_by_field_name("name")
                args = arguments(n)
                edits.append(
                    (m.path, ident.start_byte, ident.end_byte, name(target.node))
                )
                for i, j in enumerate(order):
                    if i != j:
                        edits.append(
                            (m.path, args[i].start_byte, args[i].end_byte, txt(args[j]))
                        )
                mappings.append(
                    dict(
                        caller=key,
                        upstream=dep,
                        legacy=target.key,
                        order=order,
                        evidence="same closed primitive expression",
                    )
                )
            else:
                require(len(active) <= 5, "deep inferred prerequisite " + dep)
                visit(dep)
                edges.append(
                    dict(
                        consumer=key,
                        provider=dep,
                        evidence="javac declaration"
                        if bindings is not None
                        else "exact typed call",
                    )
                )
        active.remove(key)
        if key not in ops:
            inferred.append(key)
            require(len(inferred) <= 4, "too many inferred overloads")

    for key, op in ops.items():
        if op != "removed" and up.members[key].owner in old.classes:
            visit(key)
    return inferred, edits, mappings, edges


def describe(before, after, old, ops, bindings=None):
    """Surface version gaps even when no candidate is possible. Alternatives are hints."""
    up_idx = index_methods(after)
    old_idx = index_methods(old)
    rows = []
    for key, op in ops.items():
        if op == "removed":
            continue
        m = after.members[key]
        if m.owner not in old.classes:
            if m.owner in before.classes:
                rows.append(dict(caller=key, kind="missing_owner", required=m.owner))
            continue
        for n in calls(m):
            if n.type == "object_creation_expression":
                owner = parts(n.child_by_field_name("type")).split("<")[0]
                pre = before.members.get(key)
                prev = old.members.get(key)
                if pre and prev:

                    def constructors(member):
                        return [
                            parts(c.child_by_field_name("type")).split("<")[0]
                            for c in calls(member)
                            if c.type == "object_creation_expression"
                            and len(arguments(c)) == len(arguments(n))
                        ]

                    a, t = constructors(pre), constructors(prev)
                    if len(a) == len(t) == 1 and a != t and owner != t[0]:
                        rows.append(
                            dict(
                                caller=key,
                                kind="constructor_drift",
                                base=a[0],
                                legacy=t[0],
                                required=owner,
                                arity=len(arguments(n)),
                            )
                        )
                continue
            if not local_call(m, n):
                continue
            symbol = name(n)
            dep = bound_key(bindings, m, n)
            if bindings is not None:
                if (
                    dep
                    and dep.startswith(m.owner + "#")
                    and dep not in old.members
                    and dep not in ops
                ):
                    options = sorted(x.key for x in old_idx[m.owner, symbol])
                    rows.append(
                        dict(
                            caller=key,
                            kind="signature_drift" if options else "missing_helper",
                            required=dep,
                            alternatives=options,
                            confidence="javac",
                        )
                    )
                continue
            types = types_at(m, n)
            candidates = up_idx[m.owner, symbol]
            matches = (
                [x for x in candidates if x.key == key_for(m.owner, symbol, types)]
                if types is not None
                else []
            )
            if not matches:
                matches = [
                    x
                    for x in candidates
                    if len(
                        [
                            p
                            for p in x.node.child_by_field_name(
                                "parameters"
                            ).named_children
                            if p.type not in COMMENT
                        ]
                    )
                    == len(arguments(n))
                ]
            if len(matches) != 1:
                continue
            dep = matches[0].key
            if dep in old.members or dep in ops:
                continue
            options = sorted(x.key for x in old_idx[m.owner, symbol])
            rows.append(
                dict(
                    caller=key,
                    kind="signature_drift" if options else "missing_helper",
                    required=dep,
                    alternatives=options,
                    confidence="exact"
                    if types is not None and dep == key_for(m.owner, symbol, types)
                    else "arity_only",
                )
            )
    unique = []
    for row in rows:
        if row not in unique:
            unique.append(row)
    return unique


def preserved_calls(gaps, lifts, old):
    """Record how a proven constructor projection retained the old helper calls.

    This is evidence about a specific caller. It cannot authorize global substitution.
    """
    out = []
    for gap in gaps:
        if (
            gap["caller"] not in lifts
            or gap["kind"] != "signature_drift"
            or len(gap["alternatives"]) != 1
        ):
            continue
        source, projected = lifts[gap["caller"]]
        legacy = old.members[gap["alternatives"][0]]

        def count(m):
            return sum(
                local_call(m, c)
                and name(c) == name(legacy.node)
                and len(arguments(c)) == len(formals(legacy))
                for c in calls(m)
            )

        prior = count(old.members[source])
        if prior and prior == count(projected):
            out.append(
                dict(
                    caller=gap["caller"],
                    upstream=gap["required"],
                    legacy=legacy.key,
                    sites=prior,
                    evidence="preserved target calls in verified constructor projection",
                )
            )
    return out
