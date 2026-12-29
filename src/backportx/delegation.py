"""Verify a move of an existing implementation behind a typed overload."""

from .lineage import arguments, formals, key_for, types_at
from .model import name, parts, tokens, txt, walk
from .projection import children, sig


def statement_key(node, literals):
    # Expand only a bare constant in an argument position, never strings or names.
    def emit(n):
        if (
            n.type == "identifier"
            and n.parent.type == "argument_list"
            and txt(n) in literals
        ):
            yield from literals[txt(n)]
        elif not n.child_count:
            yield from tokens(n)
        else:
            for c in n.children:
                yield from emit(c)

    return tuple(emit(node))


def retains(old, up, literals):
    """Keep every old statement in order. Allow extra calls and earlier catch clauses."""
    expected = children(old)
    if not expected:
        return False
    existing = {name(n) for n in walk(old) if n.type == "method_invocation"}
    pos = 0
    for node in children(up):
        item = expected[pos] if pos < len(expected) else None
        if item and statement_key(node, literals) == sig(item):
            pos += 1
            continue
        if item and item.type == node.type == "try_statement":
            left, right = children(item), children(node)
            if (
                len(left) >= 2
                and len(right) > len(left)
                and all(n.type == "catch_clause" for n in left[1:] + right[1:])
                and statement_key(right[0], literals) == sig(left[0])
                and all(
                    statement_key(r, literals) == sig(original)
                    for original, r in zip(left[1:], right[1 - len(left) :])
                )
            ):
                pos += 1
                continue
        if (
            node.type != "expression_statement"
            or not children(node)
            or children(node)[0].type != "method_invocation"
            or name(children(node)[0]) in existing
        ):
            return False
    return pos == len(expected)


def forwarded(before, helper, new_params):
    """Only additional forwarding arguments may differ in the extracted body."""
    left, right = children(before), children(helper)
    if len(left) != len(right):
        return False
    used = set()
    for a, b in zip(left, right):
        if sig(a) == sig(b):
            continue
        if a.type != b.type or a.type != "expression_statement":
            return False
        x, y = children(a)[0], children(b)[0]
        if x.type != y.type or x.type != "method_invocation" or name(x) != name(y):
            return False
        if any(
            n.child_by_field_name("object") or n.child_by_field_name("type_arguments")
            for n in (x, y)
        ):
            return False
        kept = []
        for arg in arguments(y):
            if arg.type == "identifier" and txt(arg) in new_params:
                used.add(txt(arg))
            else:
                kept.append(sig(arg))
        if kept != [sig(arg) for arg in arguments(x)]:
            return False
    return used == new_params


def delegate(before, after, target, pre, post, ops, fields):
    """Require a direct wrapper, a new exact private overload and two structural witnesses."""
    if before.header() != target.header() or before.header() != after.header():
        return None
    if before.node.type != "method_declaration" or "static" not in before.flags:
        return None
    statements = children(after.body)
    if len(statements) != 1 or statements[0].type not in {
        "return_statement",
        "expression_statement",
    }:
        return None
    inner = children(statements[0])
    if len(inner) != 1 or inner[0].type != "method_invocation":
        return None
    call = inner[0]
    if call.child_by_field_name("object") or name(call) != name(before.node):
        return None
    args = arguments(call)
    types = types_at(after, call)
    params = formals(after)
    if not types or len(types) <= len(params) or not params:
        return None
    if [txt(x) for x in args if x.type == "identifier"] != list(params):
        return None
    provider = key_for(after.owner, name(call), types)
    if ops.get(provider) != "added":
        return None
    helper = post.members[provider]
    if (
        helper.flags != {"private", "static"}
        or not helper.body
        or parts(helper.node.child_by_field_name("type"))
        != parts(before.node.child_by_field_name("type"))
    ):
        return None
    if [p for p, arg in zip(formals(helper), args) if arg.type == "identifier"] != list(
        params
    ):
        return None
    if any(
        n.type in {"lambda_expression", "class_body", "class_declaration"}
        for m in (target, before, helper)
        for n in walk(m.body)
    ):
        return None
    if not forwarded(before.body, helper.body, set(formals(helper)) - set(params)):
        return None
    literals = {}
    for key in fields:
        f = post.members[key]
        if (
            f.owner != helper.owner
            or key not in pre.members
            or sig(pre.members[key].node) != sig(f.node)
        ):
            continue
        if any(
            (n.type == "variable_declarator" and name(n) == f.symbol)
            for m in (before, helper)
            for n in walk(m.body)
        ):
            continue
        if f.symbol in params or f.symbol in formals(helper):
            continue
        var = next(n for n in children(f.node) if n.type == "variable_declarator")
        literals[f.symbol] = sig(var.child_by_field_name("value"))
    if retains(target.body, before.body, literals) and retains(
        target.body, helper.body, literals
    ):
        return provider
    return None
