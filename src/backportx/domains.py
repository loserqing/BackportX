"""Project straight-line caller preconditions onto same-name, same-type inputs."""

from .model import COMMENT, name, parts, require, txt, walk
from .projection import children, guard


def parameters(member):
    args = {}
    for p in children(member.node.child_by_field_name("parameters")):
        if p.type == "spread_parameter":
            ident = next(n for n in p.named_children if n.type == "variable_declarator")
            typ = next(
                n
                for n in p.named_children
                if n.type not in COMMENT | {"modifiers", "variable_declarator"}
            )
            args[name(ident)] = parts(typ) + "[]"
        elif p.type == "formal_parameter":
            args[name(p)] = parts(p.child_by_field_name("type")) + parts(
                p.child_by_field_name("dimensions")
            )
    return args


def expand(expr, aliases, inputs):
    data = expr.text
    for n in reversed(list(walk(expr))):
        if n.type != "identifier" or n in (
            n.parent.child_by_field_name("name"),
            n.parent.child_by_field_name("field"),
        ):
            continue
        key = txt(n)
        if key in aliases:
            start = n.start_byte - expr.start_byte
            data = (
                data[:start]
                + aliases[key].encode()
                + data[n.end_byte - expr.start_byte :]
            )
            require(len(data) <= 500, "oversized alias")
        else:
            require(key in inputs, "unbound caller variable")
    return data.decode()


def choices(caller, site, helper, *, evidence=None):
    """Use prefixes only. A later guard can depend on every preceding check."""
    shared = parameters(site)
    inputs = {k for k, t in parameters(caller).items() if shared.get(k) == t}
    require(inputs, "no shared input parameters")
    from .conditions import canonical, exit_kind, inspect

    if evidence is not None:
        rules = [f for f in inspect(caller)["facts"] if f["kind"] == "guard"]
    aliases = {}
    filters = []
    options = []
    for stmt in children(caller.body):
        if any(
            n.type == "method_invocation" and name(n) == name(helper.node)
            for n in walk(stmt)
        ):
            break
        require(
            not any(
                n.type
                in {"assignment_expression", "update_expression", "lambda_expression"}
                for n in walk(stmt)
            ),
            "mutable caller inputs",
        )
        if stmt.type == "local_variable_declaration":
            decls = [n for n in children(stmt) if n.type == "variable_declarator"]
            require(
                len(decls) == 1 and decls[0].child_by_field_name("value"),
                "ambiguous local",
            )
            decl = decls[0]
            aliases[name(decl)] = (
                "(" + expand(decl.child_by_field_name("value"), aliases, inputs) + ")"
            )
        elif stmt.type == "expression_statement":
            call = children(stmt)[0]
            require(
                call.type == "method_invocation"
                and name(call) == "requireNonNull"
                and parts(call.child_by_field_name("object"))
                in {"Objects", "java.util.Objects"},
                "unmodeled statement",
            )
            args = children(call.child_by_field_name("arguments"))
            require(args and txt(args[0]) in inputs, "nonlocal null check")
            filters.append(txt(args[0]) + " != null")
        elif guard(stmt):
            # Link each projected check back to an extracted input rule.
            # No projection of an unrelated field or an unknown fallback.
            if evidence is not None:
                matches = [
                    f
                    for f in rules
                    if f["line"] == stmt.start_point.row + 1
                    and f["value"] == canonical(stmt.child_by_field_name("condition"))
                    and f["terminal"] == exit_kind(stmt)
                    and set(f["inputs"]) <= inputs
                ]
                require(len(matches) == 1, "ambiguous or unbound caller check")
                evidence.append(matches[0])
            condition = stmt.child_by_field_name("condition")
            filters.append("!" + expand(condition, aliases, inputs))
            options.append(" && ".join(filters))
            require(len(options) <= 8, "too many preconditions")
        else:
            raise ValueError("unsupported control flow")
    require(options, "no projectable rejection guard")
    return options
