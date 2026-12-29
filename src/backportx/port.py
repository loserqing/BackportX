"""Map changes onto existing Java declarations and generate a bounded diff."""

import re
import subprocess
import tempfile
from collections import defaultdict
from difflib import unified_diff
from pathlib import Path

from .semantics import normalize_response, remap, transplant, conflict, referenced_api
from .projection import small_delta
from .delegation import delegate
from .lifting import constructor_lifts
from .graph import plan, same, scope
from .model import TYPES, Snapshot, changed, name, require, tokens, txt
from .resolve import literal_dependencies
from .lineage import describe, resolve_calls, preserved_calls


def diff(old, new):
    lines = []
    require(old.keys() <= new.keys(), "deleted source not supported")
    for p in sorted(new):
        require(
            re.fullmatch(r"[\w.$/+-]+", p) and ".git" not in Path(p.lower()).parts,
            "unsupported diff path",
        )
        for line in unified_diff(
            old.get(p, "").splitlines(True),
            new[p].splitlines(True),
            "a/" + p if p in old else "/dev/null",
            "b/" + p,
        ):
            lines.append(
                line
                if line.endswith("\n")
                else line + "\n\\ No newline at end of file\n"
            )
    return "".join(lines)


def package_owner(path, src):
    m = re.search(r"^\s*package\s+([\w.]+)\s*;", src, re.MULTILINE)
    return ((m[1] + ".") if m else "") + Path(path).stem


def align(pre, post, target):
    paths = sorted(p for p in pre.keys() | post.keys() if pre.get(p) != post.get(p))
    require(
        paths and all(p in pre and p in post for p in paths),
        "expected changes to existing files",
    )
    left = {}
    right = {}
    moves = {}
    for path in paths:
        p = path
        if p not in target:
            owner = package_owner(p, pre[p])
            matches = [
                s
                for s, src in target.items()
                if Path(s).name == Path(p).name and package_owner(s, src) == owner
            ]
            require(len(matches) <= 1, "ambiguous target file " + p)
            if not matches:
                # A renamed holder is eligible only when all edited method
                # declarations are byte-for-token identical in one old class.
                a, b = Snapshot({p: pre[p]}), Snapshot({p: post[p]})
                modifications = changed(a, b)
                require(
                    modifications
                    and all(
                        op == "modified"
                        and a.members[k].owner == owner
                        and a.members[k].kind == "method"
                        for k, op in modifications.items()
                    ),
                    "missing target file " + p,
                )
                members = [a.members[k] for k in modifications]
                for s, src in target.items():
                    if not all(name(m.node) in src for m in members):
                        continue
                    renamed = package_owner(s, src)
                    if renamed.rpartition(".")[0] != owner.rpartition(".")[0]:
                        continue
                    candidate = Snapshot({s: src})
                    if all(
                        same(m, candidate.members.get(renamed + "#" + m.symbol))
                        for m in members
                    ):
                        matches.append(s)
                require(len(matches) == 1, "missing or ambiguous target file " + p)
                new = Path(matches[0]).stem
                for data in [pre, post]:
                    require(
                        len(
                            re.findall(r"\b" + re.escape(Path(p).stem) + r"\b", data[p])
                        )
                        == 1,
                        "owner references require review",
                    )

                def rename(src):
                    return re.sub(
                        r"\b" + re.escape(Path(p).stem) + r"\b", new, src, count=1
                    )

                pre = {**pre, p: rename(pre[p])}
                post = {**post, p: rename(post[p])}
            p = matches[0]
            moves[path] = p
        require(p not in left, "many-to-one file mapping")
        left[p] = pre[path]
        right[p] = post[path]
    return left, right, moves


def merge_body(base, up, old):
    if old == base:
        return up
    with tempfile.TemporaryDirectory() as folder:
        paths = [Path(folder) / n for n in ("target", "before", "after")]
        for file, body in zip(paths, [old, base, up]):
            file.write_bytes((body + "\n").encode())
        r = subprocess.run(
            ["git", "merge-file", "-p", *paths],
            cwd=folder,
            capture_output=True,
            timeout=15,
        )
        if r.returncode == 0:
            return r.stdout.decode().removesuffix("\n")
        return None


def declarations(s):
    result = {}
    for path, info in s.files.items():

        def visit(node, outer):
            body = node.child_by_field_name("body")
            owner = outer + name(node)
            result[owner] = (path, node, body)
            for n in body.named_children:
                if n.type in TYPES:
                    visit(n, owner + "$")

        for n in info["root"].named_children:
            if n.type in TYPES:
                visit(n, (info["package"] + ".") if info["package"] else "")
    return result


def add_imports(s, more):
    edits = []
    for path, imports in more.items():
        info = s.files[path]
        existing = set(info["imports"])
        extra = set(imports) - existing
        if not extra:
            continue
        for line in sorted(extra):
            require(
                re.fullmatch(r"import (?:static )?[\w$]+(?:\.[\w$]+)+;", line),
                "unsupported import " + line,
            )
            require(
                not any(
                    i.endswith("." + line.split(".")[-1]) and i != line
                    for i in existing | extra
                ),
                "import collision " + line,
            )
        header = [
            n
            for n in info["root"].named_children
            if n.type in ("import_declaration", "package_declaration")
        ]
        pos = header[-1].end_byte if header else 0
        edits.append((path, pos, pos, "\n" + "\n".join(sorted(extra)) + "\n"))
    return edits


def apply_edits(s, edits):
    data = {p: src.encode() for p, src in s.sources.items()}
    ends = {p: len(v) for p, v in data.items()}
    for path, i, j, value in sorted(
        edits, key=lambda x: (x[0], x[1], x[2]), reverse=True
    ):
        require(0 <= i <= j <= ends[path], "overlapping edits")
        data[path] = data[path][:i] + value.encode() + data[path][j:]
        ends[path] = i
    return Snapshot({p: v.decode() for p, v in data.items()})


def body_only(body):
    if isinstance(body, str):
        body = body.strip()
    require(
        isinstance(body, str)
        and body.startswith("{")
        and body.endswith("}")
        and len(body) < 24000,
        "invalid method body",
    )
    probe = Snapshot({"Probe.java": "class Probe { void f() " + body + " }"})
    require(
        set(probe.members) == {"Probe#f()"}
        and txt(probe.members["Probe#f()"].body) == body,
        "edit escaped method",
    )
    return body


def transfer(
    a, b, t, assistant=None, production=None, report_dependencies=None, bindings=None
):
    ops = changed(a, b)
    require(ops, "no executable Java changes")
    old, new, dest = map(declarations, (a, b, t))
    require(old.keys() <= new.keys(), "removed type")
    from .joint import type_family, generalized, anonymous_overrides
    from .intent import enforce, linked_context, obligations

    header_edits, family = type_family(old, new, dest)
    variance_edits, variance = generalized(a, b, t, ops)
    for p in a.sources:
        require(
            a.files[p]["package"] == b.files[p]["package"] == t.files[p]["package"],
            "package drift",
        )
    edits = header_edits + variance_edits
    routes = {k: "generic-variance" for k in variance}
    retained_paths = []
    unresolved = {}
    response_formats = {}
    additions = defaultdict(list)
    notes = []
    gaps = describe(a, b, t, ops, bindings)
    # A projected constructor uses the legacy body. Do not copy helpers referenced only
    # by the discarded upstream implementation.
    lifts = constructor_lifts(a, b, t, ops)
    migrated = {k: v for k, v in ops.items() if k not in lifts}
    inferred, renames, mappings, required = resolve_calls(migrated, b, t, bindings)
    required.extend(family)
    if renames:
        b = apply_edits(b, renames)
        require(
            set(changed(a, b)) <= set(ops) | set(inferred),
            "mapping escaped changed members",
        )
    ops.update({key: "added" for key in inferred})
    migrated.update({key: "added" for key in inferred})
    fields = literal_dependencies(migrated, b, t)
    for dep in fields:
        field = b.members[dep]
        for key in migrated:
            member = b.members.get(key)
            if (
                member
                and member.owner == field.owner
                and field.symbol in tokens(member.node)
            ):
                required.append(
                    dict(consumer=key, provider=dep, evidence="private literal field")
                )
    inferred[:0] = fields
    ops.update({key: "added" for key in fields})
    imports = {
        p: set(b.files[p]["imports"]) - set(a.files[p]["imports"]) for p in b.sources
    }
    mappings.extend(preserved_calls(gaps, lifts, t))
    if report_dependencies:
        report_dependencies(
            dict(
                api_gaps=gaps,
                api_mapping=mappings,
                prerequisite_edges=required,
                inferred=inferred,
            )
        )
    lifted_old = {removed: member for removed, member in lifts.values()}
    for p in b.sources:
        if set(a.files[p]["imports"]) - set(b.files[p]["imports"]):
            notes.append("retained legacy imports in " + p)
    added_types = set(new) - set(old)
    for owner in sorted(added_types):
        outer = owner.rpartition("$")[0]
        if outer in added_types:
            continue
        require(
            outer in dest and owner not in dest,
            "new top-level type or conflict " + owner,
        )
        node = new[owner][1]
        mods = next((n for n in node.named_children if n.type == "modifiers"), None)
        require(mods and "private" in tokens(mods), "non-private nested type " + owner)
        additions[outer].append((node.start_byte, txt(node)))
    # Keep old ordinals, even if upstream inserted a constant in the middle.
    for owner in old:
        order = a.classes[owner]["states"]
        updated = b.classes[owner]["states"]
        if updated == order:
            continue
        require(
            owner in t.classes
            and order
            and order == t.classes[owner]["states"]
            and [x for x in updated if x in order] == order,
            "enum order requires review " + owner,
        )
        additions_to_enum = [
            b.members[owner + "#" + x] for x in updated if x not in order
        ]
        require(
            all(
                not any(c.type == "class_body" for c in m.node.named_children)
                for m in additions_to_enum
            ),
            "enum class bodies require review",
        )
        last = t.members[owner + "#" + order[-1]]
        pos = last.node.end_byte
        edits.append(
            (
                last.path,
                pos,
                pos,
                ", " + ", ".join(txt(m.node) for m in additions_to_enum),
            )
        )
        for m in additions_to_enum:
            routes[m.key] = "append-enum"
        notes.append("preserved existing enum ordinals in " + owner)
    skipped = set()
    for key, op in ops.items():
        if key in variance or routes.get(key) == "append-enum":
            continue
        before = a.members.get(key)
        after = b.members.get(key)
        target = t.members.get(key)
        m = after or before
        if m.owner in added_types:
            routes[key] = "nested-type"
            continue
        require(m.owner in dest, "unmapped owner " + m.owner)
        if op == "added":
            require(
                not target and m.kind in ("field", "method"),
                "unsupported addition " + key,
            )
            if key in lifts:
                notes.append(
                    "preserved legacy constructor body with upstream input extraction "
                    + key
                )
            else:
                additions[m.owner].append((m.node.start_byte, txt(m.node)))
            routes[key] = "parameterized-constructor" if key in lifts else "insert"
            continue
        if (
            op == "removed"
            and target is None
            and not (before.flags & {"public", "protected"})
        ):
            skipped.add(key)
            notes.append("absent internal member " + key)
            continue
        require(target is not None, "missing target member " + key)
        if op == "removed":
            owner_node = dest[m.owner][1]
            private_inner = "$" in m.owner and any(
                n.type == "modifiers" and "private" in tokens(n)
                for n in owner_node.named_children
            )
            require(
                ("private" in target.flags or private_inner)
                and (same(before, target) or key in lifted_old),
                "removal needs review " + key,
            )
            replacement = txt(lifted_old[key].node) if key in lifted_old else ""
            edits.append(
                (target.path, target.node.start_byte, target.node.end_byte, replacement)
            )
            routes[key] = (
                "replace-private-constructor" if replacement else "remove-private"
            )
            continue
        if same(target, after):
            skipped.add(key)
            notes.append("already present " + key)
            continue
        if m.kind == "field":
            require(
                same(before, target) and "private" in target.flags,
                "field needs review " + key,
            )
            edits.append(
                (
                    target.path,
                    target.node.start_byte,
                    target.node.end_byte,
                    txt(after.node),
                )
            )
            routes[key] = "private-field"
            continue
        require(
            m.kind == "method" and before.body and after.body and target.body,
            "unsupported member " + key,
        )
        require(
            before.flags == after.flags
            and txt(before.node.child_by_field_name("type"))
            == txt(after.node.child_by_field_name("type")),
            "signature change needs review " + key,
        )
        if before.header() != after.header():
            notes.append("retained target declaration " + key)
            if txt(before.body) == txt(after.body):
                skipped.add(key)
                continue
        direct = same(before, target) and before.header() == after.header()
        group = (
            anonymous_overrides(before, after, target, a, b, t, ops)
            if not direct
            else None
        )
        if group:
            body, providers = group
            routes[key] = "anonymous-contract"
            required.extend(
                dict(consumer=key, provider=p, evidence="anonymous override")
                for p in providers
            )
        elif direct:
            body = txt(after.body)
        else:
            base, up = remap(before, target), remap(after, target)
            body = None
            if base is not None and up is not None:
                body = merge_body(base, up, txt(target.body))
                if body is not None and (
                    base != txt(before.body) or up != txt(after.body)
                ):
                    routes[key] = "parameter-map"
            if body is None:
                body = transplant(before, after, target)
                if body is not None:
                    routes[key] = "statement-map"
        if body is None:
            body = small_delta(before, after, target)
            if body is not None:
                routes[key] = "guard-projection"
                notes.append(
                    "projected early exits onto target-specific control flow " + key
                )
        if body is None:
            provider = delegate(before, after, target, a, b, ops, fields)
            if provider:
                routes[key] = "overload-delegation"
                body = txt(after.body)
                mappings.append(
                    dict(
                        caller=key,
                        upstream=provider,
                        legacy=target.key,
                        evidence="old statements retained before and after extraction",
                    )
                )
                notes.append("review added calls and exception handling in " + provider)
        if key in getattr(assistant, "reconsider", ()):
            body = None
        if body is None:
            from .intent import absent_provider_rename

            retained = absent_provider_rename(before, after, target, a, b, t, ops)
            if retained:
                retained_paths.append(retained)
                skipped.add(key)
                routes[key] = "retain-independent-legacy-path"
                continue
            unresolved[key] = conflict(before, after, target, t, b)
            unresolved[key]["preserve_in_order"] = [
                txt(n)[:500] for n in obligations(before, target)
            ][:10]
            unresolved[key]["linked_declarations"] = linked_context(
                after, a, b, t, ops, bindings
            )
            continue
        routes.setdefault(key, "exact-body" if direct else "merge-body")
        edits.append(
            (target.path, target.body.start_byte, target.body.end_byte, body_only(body))
        )
    if unresolved:
        require(assistant is not None, "conflicting bodies " + ", ".join(unresolved))
        context = {}
        for key in unresolved:
            unresolved[key]["api_drift"] = referenced_api(
                a.members[key], b.members[key], t.members[key], t, production or {}
            )
            unresolved[key]["dependencies"] = dict(
                api_gaps=[g for g in gaps if g["caller"] == key][:15],
                available_mappings=[g for g in mappings if g["caller"] == key],
                prerequisites=[g for g in required if g["consumer"] == key],
            )
            owner = t.members[key].owner
            ctx = t.classes[owner]
            references = set(tokens(b.members[key].node)) | set(
                tokens(t.members[key].node)
            )
            current = context.setdefault(owner, dict(fields={}, methods=[]))
            current["fields"].update(
                {k: v for k, v in ctx["fields"].items() if k in references}
            )
            current["methods"] = sorted(
                set(current["methods"])
                | {sig for sig in ctx["methods"] if sig.split("(")[0] in references}
            )
        ids = {"m" + str(i): k for i, k in enumerate(sorted(unresolved))}
        response = assistant(
            dict(
                conflicts={i: unresolved[k] for i, k in ids.items()},
                target_types=context,
                upstream_additions={
                    k: txt(b.members[k].node)[:1800] for k in ops if ops[k] == "added"
                },
            )
        )
        require(
            isinstance(response, dict) and response.keys() == ids.keys(),
            "model scope mismatch",
        )
        for label, body in response.items():
            key = ids[label]
            m = t.members[key]
            require(body is not None, "model declined a required method edit")
            body, response_formats[key] = normalize_response(body, m)
            edits.append((m.path, m.body.start_byte, m.body.end_byte, body_only(body)))
            routes[key] = "model-body"
    for owner, entries in additions.items():
        path, _, body = dest[owner]
        require(
            body.type in ("class_body", "interface_body", "enum_body"),
            "unsupported owner body",
        )
        position = body.end_byte - 1
        edits.append(
            (
                path,
                position,
                position,
                "\n    " + "\n\n    ".join(text for _, text in sorted(entries)) + "\n",
            )
        )
    # Infer inherited imports from the actual transplant, excluding retained old headers.
    draft = apply_edits(t, edits)
    for key in ops:
        member = draft.members.get(key)
        if member is None or key in skipped:
            continue
        part = member.body if ops[key] == "modified" and member.body else member.node
        identifiers = set(tokens(part)) & set(tokens(b.members[key].node))
        for line in b.files[member.path]["imports"]:
            if line.rsplit(".", 1)[-1].rstrip(";") in identifiers:
                imports[member.path].add(line)
    from .joint import qualify_added_annotations

    qualifications = qualify_added_annotations(
        t, draft, {k: v for k, v in ops.items() if k not in skipped}, imports
    )
    extra = add_imports(t, imports)
    candidate = apply_edits(t, edits + extra) if extra else draft
    for key, item in unresolved.items():
        enforce(a.members[key], b.members[key], t.members[key], candidate.members[key])
        unavailable = (
            set(item["api_drift"]["not_declared_in_old_type"])
            & candidate.members[key].calls
        )
        require(
            not unavailable,
            "model relied on unconfirmed old API " + ", ".join(sorted(unavailable)),
        )
    ops = {k: v for k, v in ops.items() if k not in skipped}
    require(ops, "no applicable behavior change")
    observed = changed(t, candidate)
    noop = [k for k, v in routes.items() if v == "model-body" and k not in observed]
    require(not noop, "model returned unchanged code " + ", ".join(noop))
    require(observed == ops, "scope mismatch or unchanged operation")
    require(
        candidate.classes.keys() == t.classes.keys() | added_types, "unexpected type"
    )
    for key, op in ops.items():
        if op == "added":
            require(
                same(
                    candidate.members[key],
                    lifts[key][1] if key in lifts else b.members[key],
                ),
                "inexact addition " + key,
            )
        if op == "modified" and t.members[key].kind == "method":
            require(
                candidate.members[key].header() == t.members[key].header(),
                "target header drift " + key,
            )
    if qualifications:
        qualified = apply_edits(draft, qualifications)
        candidate = (
            apply_edits(qualified, add_imports(qualified, imports))
            if extra
            else qualified
        )
        require(changed(t, candidate) == ops, "annotation qualification escaped scope")
        notes.append(
            "fully qualified new annotations that conflict with legacy imports"
        )
    return candidate, dict(
        routes=routes,
        notes=notes,
        operations=ops,
        inferred=inferred,
        api_mapping=mappings,
        prerequisite_edges=required,
        api_gaps=gaps,
        response_formats=response_formats,
        retained_paths=retained_paths,
        generic_family=family,
        variance_pairs=variance,
        api_drift={k: v["api_drift"] for k, v in unresolved.items()},
    )


def generate(
    before,
    after,
    target,
    assistant=None,
    catalog=(),
    production=None,
    report_dependencies=None,
    bindings=None,
):
    left, right, moves = align(before, after, target)
    if catalog:
        require(not moves, "move with prerequisites requires review")
        a, b, t, selected = scope(before, after, target, catalog, bindings)
        graph = plan(a, b, t, selected, bindings)
    else:
        a, b = Snapshot(left), Snapshot(right)
        t = Snapshot({p: target[p] for p in left})
        selected = []
        graph = None
    current = t
    steps = []
    if selected:
        pairs = {label: (pre, post) for label, pre, post in selected}
        for label in graph["order"][:-1]:
            pre, post = pairs[label]
            linked = {
                post.members[h].path
                for e in graph["edges"]
                if e["provider"] == label
                for h in e["evidence"]
            }
            require(
                set(pre.sources) <= set(a.sources) | linked,
                "unreferenced prerequisite file",
            )
            current, info = transfer(pre, post, current)
            steps.append(dict(label=label, **info))
    result, info = transfer(
        a, b, current, assistant, production, report_dependencies, bindings
    )
    require(changed(t, result), "empty composed patch")
    return (
        t,
        result,
        dict(
            **info,
            before=a.id,
            after=b.id,
            target=t.id,
            candidate=result.id,
            moves=moves,
            graph=graph,
            steps=steps,
        ),
    )
