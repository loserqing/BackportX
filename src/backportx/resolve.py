"""Small immutable constants required by migrated Java members."""

from .model import require, txt, walk


def literal_dependencies(ops, up, target):
    """Include referenced same-owner private, static, literal constants only."""
    result = set()
    allowed = {
        "string_literal",
        "character_literal",
        "decimal_integer_literal",
        "hex_integer_literal",
        "true",
        "false",
    }
    for k in ops:
        m = up.members.get(k)
        if not m:
            continue
        for n in walk(m.node):
            if n.type != "identifier" or not txt(n).isupper():
                continue
            if n.parent.type == "field_access" and txt(
                n.parent.child_by_field_name("object")
            ) not in ("this", m.owner.split(".")[-1]):
                continue
            key = m.owner + "#" + txt(n)
            field = up.members.get(key)
            if (
                key in ops
                or key in target.members
                or not field
                or field.kind != "field"
            ):
                continue
            if not {"private", "static", "final"} <= field.flags:
                continue
            declarations = [
                c for c in field.node.named_children if c.type == "variable_declarator"
            ]
            if len(declarations) != 1:
                continue
            value = declarations[0].child_by_field_name("value")
            if value and value.type in allowed:
                result.add(key)
    require(len(result) <= 8, "too many dependent fields")
    return sorted(result)
