"""Project only javac-selected helper members into copies of existing test classes."""

from collections import defaultdict
import re

from .migration import identifiers
from .model import Snapshot, name, require, tokens, txt, walk
from .port import add_imports, apply_edits, declarations
from .toolchain import call_bindings
from .verify import command, save, sha, typename


def missing(log):
    text = log.read_text(errors="replace")
    names = set(re.findall(r"symbol:\s+method\s+([\w$]+)\(", text))
    names.update(
        re.findall(r"error: (?:no suitable method found for |method )([\w$]+)", text)
    )
    return names


def index(v, root, snap, libs, roots):
    data = call_bindings(
        root, snap, "17", libs, command, v.bin / "java", fixture_roots=roots
    )
    save(root / "bindings.json", data)
    require(data["status"] == "OK", "javac cannot resolve " + root.name)
    result = defaultdict(dict)
    by_file = defaultdict(list)
    for m in snap.members.values():
        by_file[m.path].append(m)
    for site, ref in data["calls"].items():
        path, start, end = site.rsplit(":", 2)
        for m in by_file[path]:
            if m.node.start_byte <= int(start) and int(end) <= m.node.end_byte:
                offset = (int(start) - m.node.start_byte, int(end) - m.node.start_byte)
                result[m.key][offset] = ref
    return result


def allowed(m):
    require("static" in m.flags, "unsupported instance helper: " + m.key)
    if m.kind == "field":
        require(
            "final" in m.flags
            and "," not in m.symbol
            and txt(m.node.child_by_field_name("type"))
            in {
                "int",
                "long",
                "short",
                "boolean",
                "double",
                "float",
                "char",
                "byte",
                "String",
            }
            and not any(
                n.type
                in {
                    "method_invocation",
                    "object_creation_expression",
                    "lambda_expression",
                }
                for n in walk(m.node)
            ),
            "not a simple constant: " + m.key,
        )
    else:
        require(
            m.kind == "method" and m.body and m.node.type == "method_declaration",
            "unsupported declaration",
        )
    for node in m.node.named_children:
        if node.type == "modifiers":
            for a in node.named_children:
                if a.type in ("annotation", "marker_annotation"):
                    require(
                        name(a)
                        in (
                            "SuppressWarnings",
                            "SafeVarargs",
                            "Deprecated",
                            "Override",
                        ),
                        "test or lifecycle annotation: " + m.key,
                    )


def project(old, new, refs, inputs, names):
    roots = {
        r["declaration"]
        for key, edges in refs.items()
        if new.members[key].path in inputs
        for r in edges.values()
        if r["declaration"] in new.members
        and new.members[r["declaration"]].path in old.sources
        and name(new.members[r["declaration"]].node) in names
        and r["declaration"] not in old.members
    }
    require(roots, "no compiler-selected missing helper")
    pending = list(roots)
    selected = set()
    while pending:
        key = pending.pop()
        if key in selected:
            continue
        m = new.members[key]
        if key in old.members:
            require(
                tuple(tokens(m.node)) == tuple(tokens(old.members[key].node)),
                "divergent existing helper: " + key,
            )
            continue
        require(
            m.owner in old.classes and m.path in old.sources,
            "missing historical owner: " + key,
        )
        allowed(m)
        selected.add(key)
        require(len(selected) <= 32, "helper budget exceeded")
        for ref in refs[key].values():
            dep = ref["declaration"]
            if dep:
                require(
                    new.members[dep].path not in inputs,
                    "dependency on test under evaluation",
                )
                pending.append(dep)
    edits = []
    imports = defaultdict(set)
    owners = declarations(old)
    for key in sorted(selected):
        m = new.members[key]
        refs_used = identifiers(m.node)
        for item in new.files[m.path]["imports"]:
            if item.rsplit(".", 1)[-1][:-1] in refs_used:
                imports[m.path].add(item)
        pos = owners[m.owner][2].end_byte - 1
        edits.append((m.path, pos, pos, "\n    " + txt(m.node) + "\n"))
    projected = apply_edits(old, edits + add_imports(old, imports))
    require(
        projected.members.keys() == old.members.keys() | selected,
        "unexpected helper declarations",
    )
    for k, m in projected.members.items():
        donor = new if k in selected else old
        require(txt(m.node) == txt(donor.members[k].node), "fixture member drift")
    return projected, sorted(roots), sorted(selected)


def sources(files, classes, upstream, roots):
    inputs = {typename(f).replace(".", "/") + ".java": f.read_text() for f in files}
    require(len(inputs) == len(files), "duplicate test source")
    old = {}
    extra = {}
    for c in sorted(classes.rglob("*.class")):
        rel = c.relative_to(classes).with_suffix(".java").as_posix()
        if rel in inputs or not (upstream / rel).is_file():
            continue
        matches = [r / rel for r in roots if (r / rel).is_file()]
        if not matches:
            continue
        require(
            len(matches) == 1
            and not matches[0].is_symlink()
            and any(matches[0].resolve().is_relative_to(r.resolve()) for r in roots),
            "ambiguous test helper",
        )
        old[rel] = matches[0].read_text()
        extra[rel] = (upstream / rel).read_text()
    require(0 < len(old) <= 48, "no bounded historical helper set")
    return inputs, Snapshot(old), Snapshot({**inputs, **extra})


def prepare(v, root, files, classes, upstream, libs, names):
    """The upstream compiler supplies symbol identities only, never runtime classes."""
    inputs, old, new = sources(files, classes, upstream, v.cfg["sources"])
    refs = index(v, root / "upstream", new, [*libs, classes], [])
    after, starts, selected = project(old, new, refs, inputs, names)
    paths = {after.members[k].path for k in selected}
    staged = {}
    for path in sorted(paths):
        dest = root / "overlay" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(after.sources[path].encode())
        staged[dest] = sha(dest)
    evidence = dict(
        roots=starts,
        members=selected,
        original=old.id,
        upstream=new.id,
        overlay={str(p.relative_to(root)): h for p, h in staged.items()},
    )
    save(root / "plan.json", evidence)
    return staged, evidence, (inputs, old, after, refs)


def validate(v, root, plan, libs):
    """Reject source-preserving edits that change overload or field resolution."""
    inputs, old, after, expected = plan
    prior = index(v, root / "prior", old, libs, v.cfg["sources"])
    combined = Snapshot({**inputs, **after.sources})
    current = index(v, root / "combined", combined, libs, v.cfg["sources"])
    for key in combined.members:
        wanted = prior if key in old.members else expected
        require(current[key] == wanted[key], "fixture binding drift: " + key)


def locked_files(staged):
    require(all(sha(p) == stamp for p, stamp in staged.items()), "helper overlay drift")
    return sorted(staged)
