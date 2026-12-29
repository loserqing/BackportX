"""Bounded Java method adaptation. Keep expressions inside their original scope."""

from difflib import SequenceMatcher, unified_diff

from .model import COMMENT, Snapshot, name, require, tokens, txt, walk


def normalize_response(raw, target):
    """Some model clients repeat the declaration. Only unwrap an exact Java header."""
    require(isinstance(raw, str) and len(raw.encode()) < 48000, "invalid model value")
    value = raw.strip()
    if value.startswith("{"):
        return value, "body"
    require(target.node.type == "method_declaration", "expected a method body")
    probe = Snapshot({"Response.java": "class Response {\n" + value + "\n}"})
    root = probe.files["Response.java"]["root"]
    require(len(root.named_children) == 1, "extra top-level declaration")
    body = root.named_children[0].child_by_field_name("body")
    require(
        len(body.children) == 3 and len(probe.members) == 1,
        "extra declaration in model response",
    )
    member = next(iter(probe.members.values()))
    require(
        member.body
        and member.node.type == "method_declaration"
        and txt(member.node) == value,
        "expected one method",
    )

    def signature(m):
        return tuple(
            tok for child in m.node.children if child != m.body for tok in tokens(child)
        )

    require(
        signature(member) == signature(target), "model declaration differs from target"
    )
    return txt(member.body), "exact-declaration"


def params(m):
    return [
        name(p)
        for p in m.node.child_by_field_name("parameters").named_children
        if p.type not in COMMENT
    ]


def remap(m, dest):
    """Rename positional parameters only in unambiguous references, never in strings."""
    src, dst = params(m), params(dest)
    if src == dst:
        return txt(m.body)
    if not all(src + dst) or len(src) != len(dst) or m.symbol != dest.symbol:
        return None
    renames = {a: b for a, b in zip(src, dst) if a != b}
    if set(renames.values()) & (set(tokens(m.node)) | set(src)):
        return None
    body = m.body.text
    for n in reversed(list(walk(m.body))):
        if n.type in (
            "lambda_expression",
            "class_body",
            "class_declaration",
            "method_reference",
            "instanceof_expression",
        ):
            return None
        if n.type != "identifier" or txt(n) not in renames:
            continue
        parent = n.parent
        if parent.type in (
            "field_access",
            "method_invocation",
        ) and n != parent.child_by_field_name("object"):
            continue
        if parent.type in (
            "variable_declarator",
            "labeled_statement",
            "break_statement",
            "continue_statement",
            "scoped_identifier",
            "catch_formal_parameter",
            "enhanced_for_statement",
        ):
            return None
        a, b = n.start_byte - m.body.start_byte, n.end_byte - m.body.start_byte
        body = body[:a] + renames[txt(n)].encode() + body[b:]
    return body.decode()


def transplant(before, after, target):
    """Replace unique top-level statements only. Do not move or drop old-only steps."""
    if not (params(before) == params(after) == params(target)):
        return None
    nodes = [list(m.body.named_children) for m in (before, after, target)]
    if any(n.type in COMMENT for row in nodes for n in row):
        return None
    a, b, t = ([tuple(tokens(n)) for n in row] for row in nodes)
    if max(len(a), len(b), len(t)) > 200 or not a or not t:
        return None
    edits = []
    for op, i, j, u, v in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if (
            op != "replace"
            or j - i != 1
            or v - u != 1
            or a.count(a[i]) != 1
            or t.count(a[i]) != 1
        ):
            return None
        index = t.index(a[i])
        if edits and edits[-1][0] >= index:
            return None
        n = nodes[2][index]
        new = nodes[1][u]
        if n.type != new.type or n.type not in {
            "return_statement",
            "expression_statement",
            "throw_statement",
        }:
            return None
        # Require the same surrounding scope for locals. Extra guards can stay in place.
        if any(
            x.type == "local_variable_declaration"
            for x in nodes[2][:index] + nodes[0][:i]
        ):
            return None
        edits.append(
            (
                index,
                n.start_byte - target.body.start_byte,
                n.end_byte - target.body.start_byte,
                new.text,
            )
        )
    if not edits:
        return None
    body = target.body.text
    for _, i, j, value in reversed(edits):
        body = body[:i] + value + body[j:]
    return body.decode()


def conflict(before, after, target, old, up):
    def delta(a, b):
        return "\n".join(
            unified_diff(
                txt(a.body).splitlines(), txt(b.body).splitlines(), n=1, lineterm=""
            )
        )[:2400]

    def local(m):
        return {s[1:] for s in m.calls if s.startswith(".")}

    ref = local(after) | local(target)

    def signatures(s, owner):
        return sorted(
            m.header()[:320]
            for m in s.members.values()
            if m.owner == owner
            and m.kind == "method"
            and m.key != target.key
            and name(m.node) in ref
        )[:24]

    return dict(
        target_signature=target.header(),
        before_body=txt(before.body),
        after_body=txt(after.body),
        target_body=txt(target.body),
        upstream_signature=after.header(),
        previous_signature=before.header(),
        upstream_change=delta(before, after),
        legacy_difference=delta(before, target),
        available_helpers=signatures(old, target.owner),
        upstream_helpers=signatures(up, after.owner),
    )


def referenced_api(before, after, target, old, production):
    """Report only explicitly imported or same-package static calls on a known old class."""
    info = old.files[target.path]
    imports = {
        line[7:-1].split(".")[-1]: line[7:-1]
        for line in info["imports"]
        if not line.startswith("import static ")
    }
    missing = []
    for call in sorted(after.calls - target.calls):
        owner, _, symbol = call.rpartition(".")
        if not owner or "." in owner or not owner.lstrip("$")[:1].isupper():
            continue
        typ = imports.get(
            owner, ((info["package"] + ".") if info["package"] else "") + owner
        )
        path = typ.replace(".", "/") + ".java"
        if path not in production:
            continue
        snap = Snapshot({path: production[path]})
        if typ not in snap.classes:
            continue
        if not any(x.startswith(symbol + "(") for x in snap.classes[typ]["methods"]):
            missing.append(call)
    return dict(
        upstream_only_preexisting=sorted((after.calls & before.calls) - target.calls),
        not_declared_in_old_type=missing,
    )
