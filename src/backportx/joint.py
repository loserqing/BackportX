"""Plan atomic source-level generic migrations, leaving compatibility to javac/japicmp."""

from .model import tokens, txt, name, walk, require
from .graph import same


def header(node, omit=()):
    return tuple(
        t
        for child in node.children
        if child != node.child_by_field_name("body") and child.type not in omit
        for t in tokens(child)
    )


def type_family(old, new, dest):
    # Only parameterize a declaration together with its concrete direct children.
    changed = {key for key in old if header(old[key][1]) != header(new[key][1])}
    roots = set()
    children = {}
    edits = []
    for key in sorted(changed):
        reason = "class header drift " + key
        a, b = old[key][1], new[key][1]
        require(
            key in dest
            and a.type == b.type == "class_declaration"
            and header(a) == header(dest[key][1]),
            reason,
        )
        path, t, _ = dest[key]
        param = b.child_by_field_name("type_parameters")
        if param and not a.child_by_field_name("type_parameters"):
            require(
                header(a) == header(b, ("type_parameters",))
                and not t.child_by_field_name("type_parameters"),
                reason,
            )
            # Require a single self-bound parameter, not a change to upper-class identity.
            parts = tuple(tokens(param))
            require(
                len(parts) == 8
                and parts
                == ("<", parts[1], "extends", name(b), "<", parts[1], ">", ">"),
                reason,
            )
            roots.add(key)
            pos = t.child_by_field_name("name").end_byte
            edits.append((path, pos, pos, txt(param)))
        else:
            require(
                not param and header(a, ("superclass",)) == header(b, ("superclass",)),
                reason,
            )
            raw = t.child_by_field_name("superclass")
            parent = b.child_by_field_name("superclass")
            require(raw and parent, reason)
            spec = tuple(tokens(raw))
            require(
                len(spec) == 2 and tuple(tokens(parent)) == (*spec, "<", name(b), ">"),
                reason,
            )
            root = key.rpartition(".")[0]
            children[key] = (root + "." if root else "") + spec[1]
            edits.append((path, raw.end_byte, raw.end_byte, "<" + name(b) + ">"))
    require(
        roots == set(children.values()),
        "class header drift requires complete generic family",
    )
    for key, parent in children.items():
        # An explicit import can shadow a same-package type.
        simple = parent.split(".")[-1]
        for group in (old, new, dest):
            unit = group[key][1].parent
            require(
                unit.type == "program"
                and not any(
                    n.type == "import_declaration" and tuple(tokens(n))[-2] == simple
                    for n in unit.named_children
                ),
                "ambiguous superclass",
            )
    return edits, [
        dict(consumer=k, provider=v, evidence="joint self-type parameterization")
        for k, v in sorted(children.items())
    ]


def generalized(a, b, t, ops):
    # Recognize a change of an invariant parameter to a lower-bounded wildcard.
    # The original type variable, method body, modifiers and all other tokens must match.
    edits = []
    paired = {}
    for key, op in ops.items():
        if op != "added" or key in t.members:
            continue
        new = b.members[key]
        if new.node.type != "method_declaration" or not new.body:
            continue
        params = new.node.child_by_field_name("parameters")
        vars = new.node.child_by_field_name("type_parameters")
        if not vars:
            continue
        formal = {
            txt(n.named_children[0])
            for n in vars.named_children
            if n.type == "type_parameter"
        }
        wild = [n for n in walk(params) if n.type == "wildcard"]
        if len(wild) != 1:
            continue
        bounds = tuple(tokens(wild[0]))
        if len(bounds) != 3 or bounds[:2] != ("?", "super") or bounds[2] not in formal:
            continue
        marker = wild[0]
        start = marker.start_byte - new.node.start_byte
        end = marker.end_byte - new.node.start_byte
        source = new.node.text[:start] + bounds[2].encode() + new.node.text[end:]
        matches = [
            m
            for k, m in a.members.items()
            if ops.get(k) == "removed"
            and m.owner == new.owner
            and m.node.text == source
            and same(m, t.members.get(k))
        ]
        if len(matches) != 1:
            continue
        original = matches[0]
        current = t.members[original.key]
        if current.node.text != source or original.key in paired:
            continue
        off = current.node.start_byte
        edits.append(
            (
                current.path,
                off + start,
                off + start + len(bounds[2].encode()),
                txt(marker),
            )
        )
        paired[key] = original.key
        paired[original.key] = key
    return edits, paired


def anonymous_overrides(before, after, target, a, b, t, ops):
    """Carry new abstract methods to a returned anonymous implementation as a unit."""
    from .model import signature, COMMENT, parts
    from .semantics import params

    if not params(before) == params(after) == params(target):
        return None

    def split(m):
        executable = [n for n in m.body.named_children if n.type not in COMMENT]
        if not executable or executable[-1].type != "return_statement":
            return None
        ret = executable[-1]
        if (
            len(ret.named_children) != 1
            or ret.named_children[0].type != "object_creation_expression"
        ):
            return None
        instance = ret.named_children[0]
        if instance.children[-1].type != "class_body":
            return None
        body = instance.children[-1]
        head = m.body.text[: body.start_byte - m.body.start_byte]
        tail = m.body.text[body.end_byte - m.body.start_byte :]
        methods = {}
        for n in body.named_children:
            if n.type in COMMENT:
                continue
            if n.type != "method_declaration":
                return None
            sig = name(n) + signature(n)
            if sig in methods:
                return None
            methods[sig] = n
        return (head, tail, parts(instance.child_by_field_name("type"))), body, methods

    rows = [split(m) for m in (before, after, target)]
    if not all(rows) or not rows[0][0] == rows[1][0] == rows[2][0]:
        return None
    owner = rows[0][0][-1].partition("<")[0]
    possible = [o for o in a.classes if o.split("$")[-1].split(".")[-1] == owner]
    if len(possible) != 1 or possible[0] not in t.classes:
        return None
    parent = possible[0]
    x, y, z = [row[-1] for row in rows]
    if any(tuple(tokens(x[k])) != tuple(tokens(y[k])) for k in x.keys() & y.keys()):
        return None
    for k in x.keys() - y.keys():
        if (
            k in z
            or ops.get(parent + "#" + k) != "removed"
            or parent + "#" + k in t.members
        ):
            return None
    added = []
    providers = []
    for k, node in y.items():
        if k in x:
            continue
        key = parent + "#" + k
        if k in z or key in t.members or ops.get(key) != "added":
            return None
        if "abstract" not in tokens(b.members[key].node) or "Override" not in tokens(
            node
        ):
            return None
        added.append(txt(node))
        providers.append(key)
    if not added:
        return None
    body = rows[2][1]
    position = body.end_byte - 1 - target.body.start_byte
    content = target.body.text
    return (
        content[:position].decode()
        + "\n"
        + "\n".join(added)
        + "\n"
        + content[position:].decode(),
        providers,
    )


def qualify_added_annotations(snapshot, draft, ops, imports):
    """Keep both identities when a newly added declaration uses a homonymous annotation."""
    edits = []
    for path, requested in imports.items():
        legacy = {
            s.split(".")[-1][:-1]: s
            for s in snapshot.files[path]["imports"]
            if not s.startswith("import static ")
        }
        for line in sorted(requested):
            if not line.startswith("import ") or line.startswith("import static "):
                continue
            full = line[7:-1]
            symbol = full.split(".")[-1]
            if symbol not in legacy or legacy[symbol] == line:
                continue
            nodes = []
            for key, op in ops.items():
                member = draft.members.get(key)
                if not member or member.path != path:
                    continue
                part = member.body if op == "modified" and member.body else member.node
                for node in walk(part):
                    if node.child_count or txt(node) != symbol:
                        continue
                    require(
                        op == "added"
                        and node.parent.type in {"annotation", "marker_annotation"}
                        and node.parent.child_by_field_name("name") == node,
                        "import collision " + line,
                    )
                    nodes.append((path, node.start_byte, node.end_byte, full))
            require(nodes, "import collision " + line)
            edits.extend(nodes)
            requested.remove(line)
    return edits
