"""Bounded, type-directed prerequisite migration with javac subtraction trials."""

import re

from .model import Snapshot, changed, name, require, tokens, txt, walk
from .port import add_imports, apply_edits, declarations, merge_body
from .semantics import remap
from .verify import save


def header(member):
    """Ignore only warning suppressions and comments when aligning implementations."""

    def signature(node):
        if node == member.body or (
            node.type == "annotation" and name(node) == "SuppressWarnings"
        ):
            return
        if node.type == "modifiers" or node == member.node:
            for child in node.children:
                yield from signature(child)
        else:
            yield from tokens(node)

    return tuple(signature(member.node))


def insert(body, node):
    pos = body.end_byte - 1
    return pos, pos, "\n    " + txt(node) + "\n"


def factory(node):
    # The only admissible conflict is the constructed type in a forwarding factory.
    children = node.named_children
    if len(children) != 1 or children[0].type != "return_statement":
        return None
    expr = children[0].named_children
    if len(expr) != 1 or expr[0].type != "object_creation_expression":
        return None
    args = expr[0].child_by_field_name("arguments")
    if not args or any(c.type != "identifier" for c in args.named_children):
        return None
    return list(tokens(args))


def main_delta(pre, post, target):
    result = {}
    for path, old in target.sources.items():
        text = merge_body(pre.sources[path], post.sources[path], old)
        if text is None:
            a, b, t = [Snapshot({path: s.sources[path]}) for s in (pre, post, target)]
            require(
                a.classes.keys() == b.classes.keys()
                and all(
                    a.classes[k]["header"] == b.classes[k]["header"] for k in a.classes
                )
                and a.files[path]["imports"] == b.files[path]["imports"],
                "unresolved structural merge",
            )
            edits = []
            for k, op in changed(a, b).items():
                require(
                    op != "removed" and b.members[k].kind == "method",
                    "unsupported factory delta",
                )
                m = b.members[k]
                if op == "added":
                    require(k not in t.members, "addition collides with old method")
                    edits.append((path, *insert(declarations(t)[m.owner][2], m.node)))
                    continue
                before, dest = a.members[k], t.members[k]
                require(
                    before.header() == dest.header()
                    and before.flags == m.flags
                    and txt(before.node.child_by_field_name("type"))
                    == txt(m.node.child_by_field_name("type"))
                    and factory(dest.body) is not None
                    and factory(before.body) == factory(dest.body)
                    and factory(m.body) is not None,
                    "conflicting method needs review: " + k,
                )
                body = remap(m, dest)
                require(
                    body
                    and re.sub(r"\bnew\s+[\w$]+\s*\(", "new (", body)
                    == re.sub(r"\bnew\s+[\w$]+\s*\(", "new (", txt(dest.body)),
                    "factory arguments differ",
                )
                edits.append((path, dest.body.start_byte, dest.body.end_byte, body))
            text = apply_edits(t, edits).sources[path]
        result[path] = text
    return Snapshot(result)


def identifiers(node):
    return {txt(c) for c in walk(node) if c.type in ("type_identifier", "identifier")}


def slice_provider(path, owner, pre, post, old, consumers):
    """Project member additions without taking adjacent upstream refactors."""
    if old is None:
        require(
            not pre
            and "$" not in owner
            and len([k for k in post.classes if "$" not in k]) == 1,
            "unsupported new source",
        )
        # Preserve the abstract contract. Omit unreferenced default adapters
        # only in a newly introduced interface, never an existing target type.
        optional = {
            k: m
            for k, m in post.members.items()
            if m.owner == owner
            and m.node.type == "method_declaration"
            and "default" in tokens(m.node)
            and declarations(post)[owner][1].type == "interface_declaration"
        }
        used = {
            n for info in consumers.files.values() for n in identifiers(info["root"])
        }
        for k, m in post.members.items():
            if k not in optional:
                used.update(identifiers(m.node))
        while True:
            selected = [k for k, m in optional.items() if name(m.node) in used]
            if not selected:
                break
            for k in selected:
                used.update(identifiers(optional.pop(k).node))
        edits = []
        for m in optional.values():
            prev = m.node.prev_named_sibling
            start = (
                prev.start_byte
                if prev and prev.type == "block_comment" and txt(prev).startswith("/**")
                else m.node.start_byte
            )
            raw = post.sources[path].encode()
            while start > 0 and raw[start - 1 : start] in (b" ", b"\n", b"\t", b"\r"):
                start -= 1
            edits.append((path, start, m.node.end_byte, ""))
        if edits:
            partial = apply_edits(post, edits)
            used = identifiers(declarations(partial)[owner][1])
            for comment in walk(partial.files[path]["root"]):
                if comment.type == "block_comment":
                    used.update(re.findall(r"\w+", txt(comment)))
            for n in post.files[path]["root"].named_children:
                if n.type == "import_declaration" and txt(n).split(".")[-1][
                    :-1
                ] not in used | {"*"}:
                    end = n.end_byte
                    if raw[end : end + 1] == b"\n":
                        end += 1
                    edits.append((path, n.start_byte, end, ""))
        return apply_edits(post, edits).sources[path], sorted(optional)
    require(
        pre and "$" in owner and owner not in old.classes,
        "expected a missing nested declaration",
    )
    outer, symbol = owner.rsplit("$", 1)
    body = declarations(old)[outer][2]
    node = declarations(post)[owner][1]
    edits = [(path, *insert(body, node))]
    delta = changed(pre, post)
    pool = {
        k: m
        for k, m in post.members.items()
        if m.owner == outer
        and (k in delta or (m.kind == "field" and k not in old.members))
    }
    needed = identifiers(node) | {symbol}
    fields = {
        n for k, m in pool.items() if m.kind == "field" for n in m.symbol.split(",")
    }
    # Grow from type references to constructor state and its changed readers.
    picked = set()
    while True:
        more = set()
        for k, m in pool.items():
            refs = identifiers(m.node)
            if k not in picked and (
                symbol in refs
                or refs & fields & needed
                or (
                    m.kind == "method"
                    and m.node.type == "method_declaration"
                    and name(m.node) in needed
                )
            ):
                more.add(k)
                needed.update(refs)
        if not more:
            break
        picked.update(more)
    for k in sorted(picked):
        m = pool[k]
        if k not in old.members:
            require(
                k not in pre.members or m.kind == "field", "missing older member: " + k
            )
            edits.append((path, *insert(body, m.node)))
        else:
            dest = old.members[k]
            require(
                k in pre.members and dest.kind == "method" and m.body and dest.body,
                "provider conflict: " + k,
            )
            # Never replace an old method with divergent logic. A constructor
            # may already contain a prefix of the new initialization sequence.
            prior = list(tokens(dest.body))
            require(
                prior == list(tokens(pre.members[k].body))
                or (
                    dest.node.type == "constructor_declaration"
                    and prior[:-1] == list(tokens(m.body))[: len(prior) - 1]
                ),
                "provider behavior diverged: " + k,
            )

            require(
                header(dest) == header(pre.members[k]) == header(m),
                "provider signature changed: " + k,
            )
            edits.append((path, dest.body.start_byte, dest.body.end_byte, txt(m.body)))
    imports = [
        i for i in post.files[path]["imports"] if i.split(".")[-1][:-1] in needed
    ]
    edits.extend(add_imports(old, {path: imports}))
    excluded = [k for k in delta if k not in picked and not k.startswith(owner + "#")]
    projected = apply_edits(old, edits)
    # Do not pull in storage for unrelated, unchanged upstream state. Only
    # discard private fields whose sole uses are pure constructor assignments.
    for k in sorted(picked - delta.keys()):
        if k not in projected.members or k in old.members:
            continue
        field = projected.members[k]
        if not (
            field.kind == "field"
            and {"private", "final"} <= field.flags
            and "," not in field.symbol
            and "=" not in tokens(field.node)
        ):
            continue
        discard = [(path, field.node.start_byte, field.node.end_byte, "")]
        for node in walk(projected.files[path]["root"]):
            if (
                node.type != "identifier"
                or txt(node) != field.symbol
                or field.node.start_byte <= node.start_byte < field.node.end_byte
            ):
                continue
            lhs = node.parent
            assign = lhs.parent
            if not (
                lhs.type == "field_access"
                and txt(lhs) == "this." + field.symbol
                and assign.type == "assignment_expression"
                and assign.child_by_field_name("left") == lhs
                and assign.parent.type == "expression_statement"
                and assign.parent.parent.type == "constructor_body"
                and re.fullmatch(
                    r"[A-Z]\w*::\w+", txt(assign.child_by_field_name("right"))
                )
            ):
                break
            statement = assign.parent
            discard.append((path, statement.start_byte, statement.end_byte, ""))
        else:
            raw = projected.sources[path].encode()
            clean = []
            for f, start, end, val in discard:
                while start > 0 and raw[start - 1 : start] in (b" ", b"\t"):
                    start -= 1
                if raw[end : end + 1] == b"\n":
                    end += 1
                clean.append((f, start, end, val))
            projected = apply_edits(projected, clean)
            excluded.append(k)
    unused = []
    refs = identifiers(declarations(projected)[outer][1])
    for n in projected.files[path]["root"].named_children:
        if (
            n.type == "import_declaration"
            and txt(n) in imports
            and txt(n) not in old.files[path]["imports"]
            and txt(n).split(".")[-1][:-1] not in refs
        ):
            unused.append((path, n.start_byte, n.end_byte, ""))
    return apply_edits(projected, unused).sources[path], sorted(excluded)


def compile_trial(v, root, label, sources):
    folder = root / label
    folder.mkdir()
    files = []
    for path, src in sorted(sources.items()):
        p = folder / "src" / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(src.encode())
        files.append(p)
    code = v.compile(folder, "javac", files, folder / "classes", v.cfg["classpath"])
    require(code in (0, 1), "compiler unavailable: " + label)
    log = (folder / "javac.log").read_text()
    arity = []
    access = []
    missing = []
    methods = []
    for block in re.split(r"(?m)^(?=/.*\.java:\d+: error:)", log):
        if "error: wrong number of type arguments" in block:
            lines = block.splitlines()
            if len(lines) > 2 and "^" in lines[2]:
                match = re.search(r"(\w+)\s*$", lines[1][: lines[2].index("^")])
                for p in sources:
                    if match and block.startswith(str(folder / "src" / p) + ":"):
                        arity.append((p, match[1]))
        method = re.search(
            r"symbol:\s+method\s+([\w$]+)\([^\n]*\)\s+location:\s+class\s+([\w$]+)",
            block,
        )
        if method:
            for p in sources:
                if block.startswith(str(folder / "src" / p) + ":"):
                    methods.append((p, method[2], method[1]))
        visibility = re.search(r"error: (\w+)\(\) has protected access in (\w+)", block)
        if visibility:
            for p in sources:
                if block.startswith(str(folder / "src" / p) + ":"):
                    access.append((p, visibility[2], visibility[1]))
        symbol = re.search(r"symbol:\s+class\s+([\w$]+)", block)
        if not symbol:
            continue
        for p in sources:
            if block.startswith(str(folder / "src" / p) + ":"):
                hit = (p, symbol[1])
                if hit not in missing:
                    missing.append(hit)
    return dict(
        label=label,
        compiled=code == 0,
        missing=missing,
        access=access,
        arity=arity,
        **({"methods": methods} if methods else {}),
    )


def withdrawal_matches(item, trial):
    """Check the consumer and missing symbol, not merely javac's exit status."""
    if trial.get("compiled") is not False:
        return False
    symbol = (
        item["owner"].split(".")[-1]
        if "static_method" in item
        else item["owner"].split("$")[-1].split(".")[-1]
    )
    if "static_method" in item:
        detected = (
            item["consumer"],
            symbol,
            item["static_method"],
        ) in trial.get("methods", [])
    elif "visibility" in item:
        detected = (item["consumer"], symbol, item["visibility"]) in trial["access"]
    else:
        detected = (item["consumer"], symbol) in trial["missing"] + trial["arity"]
    return detected


def minimize(record, sources, original, check):
    """Greedy file deletion to a fixed point. Recheck earlier removals after any change."""
    providers = record["providers"]
    attempt = 0
    while providers:
        for item in providers:
            path = item["path"]
            trial = check(
                "without-" + str(attempt),
                {k: s for k, s in sources.items() if k != path},
            )
            attempt += 1
            if trial["compiled"]:
                del sources[path]
                original.pop(path, None)
                providers.remove(item)
                record.setdefault("redundant", []).append(item)
                break
            detected = withdrawal_matches(item, trial)
            require(detected, "dependency necessity unconfirmed: " + path)
            item.update(required=True, withdrawal=trial["label"])
        else:
            return
    raise ValueError("no compiler-confirmed prerequisite")


def checker(v, root, record):
    trials = record["trials"]

    def check(label, files):
        trial = compile_trial(v, root, label, files)
        trials.append(trial)
        save(root / "plan.json", record)
        return trial

    return check


def migrate(history, v, pre, post, target):
    root = v.root / "history"
    root.mkdir()
    record = history.record
    original = dict(target.sources)
    main = main_delta(pre, post, target)
    sources = dict(main.sources)

    check = checker(v, root, record)
    for i in range(9):
        trial = check("step-" + str(i), sources)
        if trial["compiled"]:
            break
        require(i < 8, "provider budget exceeded")
        current = Snapshot(sources)
        for consumer, symbol in trial["missing"]:
            found = history.locate(current, consumer, symbol)
            if not found or found[0] in sources:
                continue
            path, owner = found
            rev, before, after = history.introduction(path, owner)
            old = None
            if path in history.paths[history.old]:
                original[path] = history.read(history.old, path)
                old = Snapshot({path: original[path]})
            text, excluded = slice_provider(path, owner, before, after, old, current)
            sources[path] = text
            record["providers"].append(
                dict(
                    path=path,
                    owner=owner,
                    consumer=consumer,
                    commit=rev,
                    excluded=excluded,
                )
            )
            break
        else:
            require(
                trial["access"],
                "unresolved dependencies, see history/" + trial["label"] + "/javac.log",
            )
            consumer, symbol, method = trial["access"][0]
            match = history.locate(current, consumer, symbol)
            require(match and match[0] not in sources, "ambiguous visibility provider")
            path, owner = match
            rev, text, excluded = history.exposure(path, owner, method)
            original[path] = history.read(history.old, path)
            sources[path] = text
            record["providers"].append(
                dict(
                    path=path,
                    owner=owner,
                    consumer=consumer,
                    commit=rev,
                    excluded=excluded,
                    visibility=method,
                )
            )

    return finish(root, record, sources, original, main, check)


def finish(root, record, sources, original, main, check):
    minimize(record, sources, original, check)
    deps = {k: s for k, s in sources.items() if k not in main.sources}
    require(check("providers", deps)["compiled"], "providers cannot be isolated")
    record["status"] = "FILE_MINIMAL"
    save(root / "plan.json", record)
    return Snapshot(original), Snapshot(sources)
