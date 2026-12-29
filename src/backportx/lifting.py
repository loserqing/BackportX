"""Recognize a pure extraction of constructor inputs into a static factory."""

from .model import COMMENT, Snapshot, name, parts, txt, walk
from .projection import children, sig, local_names


def factory_arguments(m, cls):
    if not m or "static" not in m.flags or not m.body or not m.key.endswith("()"):
        return None
    stmts = children(m.body)
    if len(stmts) != 1 or stmts[0].type != "return_statement":
        return None
    expr = children(stmts[0])
    if len(expr) != 1 or expr[0].type != "object_creation_expression":
        return None
    new = expr[0]
    if [n.type for n in children(new)] != ["type_identifier", "argument_list"] or txt(
        new.child_by_field_name("type")
    ) != cls:
        return None
    return children(new.child_by_field_name("arguments"))


def project(snapshot, ctor, formals, args):
    body = ctor.body
    nodes = list(walk(body))
    if any(
        n.type
        in {
            "lambda_expression",
            "class_body",
            "explicit_constructor_invocation",
            "method_reference",
            "if_statement",
            "switch_expression",
            "ternary_expression",
            "try_statement",
            "for_statement",
            "while_statement",
            "enhanced_for_statement",
            "do_statement",
            "return_statement",
            "synchronized_statement",
            "throw_statement",
        }
        for n in nodes
    ):
        return None
    if any(
        n.type == "binary_expression"
        and txt(n.child_by_field_name("operator")) in {"&&", "||"}
        for n in nodes
    ):
        return None
    locals_in_scope = local_names([body])
    edits = []
    shape = []
    for i, (param, arg) in enumerate(zip(formals, args)):
        symbol = name(param)
        if not symbol or param.type != "formal_parameter" or not symbol.isidentifier():
            return None
        if arg.type not in {
            "identifier",
            "method_invocation",
            "binary_expression",
            "field_access",
        }:
            return None
        # A name captured from the old constructor would bind differently in a static factory.
        if locals_in_scope & {txt(n) for n in walk(arg) if n.type == "identifier"}:
            return None
        matches = [n for n in nodes if n.type == arg.type and sig(n) == sig(arg)]
        if not matches:
            return None
        for match in matches:
            parent = match.parent
            while parent and parent != body:
                if parent.type in {
                    "assert_statement",
                    "lambda_expression",
                    "class_body",
                }:
                    return None
                parent = parent.parent
        if arg.type == "identifier":
            field = snapshot.members.get(ctor.owner + "#" + txt(arg))
            if (
                not field
                or not {"static", "final"} <= field.flags
                or parts(field.node.child_by_field_name("type"))
                != parts(param.child_by_field_name("type"))
            ):
                return None
            if any(
                n.parent.child_by_field_name("name") == n
                or n.parent.child_by_field_name("field") == n
                for n in matches
            ):
                return None
        elif len(matches) != 1:
            return None
        local = matches[0].parent
        if local.type == "variable_declarator" and name(local) == symbol:
            stmt = local.parent
            if (
                len(matches) != 1
                or stmt.type != "local_variable_declaration"
                or stmt.parent != body
                or len([n for n in children(stmt) if n.type == "variable_declarator"])
                != 1
                or parts(stmt.child_by_field_name("type"))
                != parts(param.child_by_field_name("type"))
                or any(n.type in COMMENT for n in walk(stmt))
                or any(
                    n.type == "identifier"
                    and txt(n) == symbol
                    and n.start_byte < stmt.start_byte
                    for n in nodes
                )
            ):
                return None
            lo, hi = stmt.start_byte, stmt.end_byte
            line = body.text.rfind(b"\n", 0, lo - body.start_byte) + 1
            if not body.text[line : lo - body.start_byte].strip() and body.text[
                hi - body.start_byte :
            ].startswith(b"\n"):
                lo = body.start_byte + line
                hi += 1
            edits.append((lo, hi, b"", i, "local"))
        else:
            if any(n.type == "identifier" and txt(n) == symbol for n in nodes):
                return None
            for n in matches:
                if any(c.type in COMMENT for c in walk(n)):
                    return None
                edits.append(
                    (n.start_byte, n.end_byte, symbol.encode(), i, "expression")
                )
    raw = body.text
    limit = body.end_byte
    for lo, hi, text, index, kind in sorted(edits, reverse=True):
        if hi > limit:
            return None
        raw = raw[: lo - body.start_byte] + text + raw[hi - body.start_byte :]
        limit = lo
        shape.append((index, kind))
    evaluated = [i for i, _ in reversed(shape) if args[i].type != "identifier"]
    if evaluated != sorted(evaluated):
        return None
    return raw.decode(), shape


def constructor_lifts(a, b, t, ops):
    """Return new member -> (old key, expected member). Ambiguity means no match."""
    out = {}
    for key, op in ops.items():
        if op != "removed" or a.members[key].node.type != "constructor_declaration":
            continue
        old = a.members[key]
        dest = t.members.get(key)
        if (
            not dest
            or not key.endswith("()")
            or old.flags != {"private"}
            or dest.header() != old.header()
            or sig(old.node) == sig(dest.node)
        ):
            continue
        cls = name(old.node)

        def ctors(s):
            return [
                m
                for m in s.members.values()
                if m.owner == old.owner and m.node.type == "constructor_declaration"
            ]

        if any(len(ctors(s)) != 1 for s in (a, b, t)):
            continue
        new = ctors(b)[0]
        if ops.get(new.key) != "added" or new.flags - {"private"}:
            continue
        formals = children(new.node.child_by_field_name("parameters"))
        if not 1 <= len(formals) <= 16:
            continue
        factories = [
            k
            for k, v in ops.items()
            if v == "modified"
            and a.members[k].owner == old.owner
            and factory_arguments(a.members[k], cls) == []
        ]
        if len(factories) != 1:
            continue
        factory = factories[0]
        if (
            factory not in t.members
            or sig(t.members[factory].node) != sig(a.members[factory].node)
            or a.members[factory].header() != b.members[factory].header()
        ):
            continue
        args = factory_arguments(b.members[factory], cls)
        if not args or len(args) != len(formals):
            continue
        sites = [
            n
            for n in walk(t.files[dest.path]["root"])
            if n.type == "object_creation_expression"
            and parts(n.child_by_field_name("type")).split(".")[-1] == cls
        ]
        if len(sites) != 1 or any(
            n.type == "method_reference" and "new" in sig(n)
            for n in walk(t.files[dest.path]["root"])
        ):
            continue
        base = project(a, old, formals, args)
        target = project(t, dest, formals, args)
        if not base or not target or base[1] != target[1]:
            continue

        def wrap(body):
            probe = Snapshot(
                {
                    cls + ".java": "class "
                    + cls
                    + " { "
                    + new.header()
                    + " "
                    + body
                    + " }"
                }
            )
            return next(iter(probe.members.values()))

        if sig(wrap(base[0]).node) != sig(new.node):
            continue
        out[new.key] = (key, wrap(target[0]))
    return out
