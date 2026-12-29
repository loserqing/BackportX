"""Local preflight. Restrict model work to tasks with usable evidence."""

import re
import shutil
from pathlib import Path
from .model import require, walk, txt


def signature_nodes(post, contract, pre):
    from .port import declarations

    for key in contract["expected"]:
        m = post.members[key]
        yield key, m.path, [n for n in m.node.named_children if n != m.body]
    if pre is None:
        return
    before = declarations(pre)
    for key, (path, node, _) in declarations(post).items():

        def bases(node):
            return [
                n
                for n in node.named_children
                if n.type in ("superclass", "super_interfaces", "extends_interfaces")
            ]

        parents = bases(node)
        if not parents:
            continue
        old = {txt(c) for c in bases(before[key][1])} if key in before else set()
        yield key, path, [n for n in parents if txt(n) not in old]


def missing_api_types(post, contract, compiler, pre=None):
    """Match javac diagnostics to new API signatures and changed inheritance clauses."""
    missing = []
    signatures = list(signature_nodes(post, contract, pre))
    for row in compiler.get("errors", []):
        fields = row.split("\t", 3)
        if len(fields) != 4 or not fields[2].startswith("compiler.err.cant.resolve"):
            continue
        loc = re.search(r"\[(.+)\]:(\d+)$", fields[1])
        symbol = re.search(r"symbol:\s+(?:class|interface)\s+([\w$]+)", fields[3])
        if not loc or not symbol:
            continue
        for k, path, nodes in signatures:
            if not loc[1].endswith("/" + path):
                continue
            for c in nodes:
                if any(
                    n.type == "type_identifier"
                    and txt(n) == symbol[1]
                    and n.start_point.row + 1 == int(loc[2])
                    for n in walk(c)
                ):
                    hit = dict(declaration=k, missing=symbol[1])
                    if hit not in missing:
                        missing.append(hit)
    return missing


def assess(post, contract, compiler, base, prerequisites, pre=None):
    from .verify import preflight

    gap = missing_api_types(post, contract, compiler, pre)
    blockers = []
    if gap and not prerequisites:
        blockers.append("MISSING_SIGNATURE_TYPE")
    state = preflight(base)
    if state and (state != "NO_DELTA" or contract["kind"] == "REPAIR"):
        blockers.append(state)
    return dict(
        blockers=blockers,
        missing_api_types=gap,
        upstream_on_target=compiler["status"],
        suites={
            k: v["status"]
            for k, v in base.items()
            if k in ("legacy", "focus", "control")
        },
        model_eligible=not blockers,
    )


def method_sources(text, roots):
    """javac cannot see JUnit Jupiter external method sources named by literals."""
    from .model import Snapshot, parts

    if "MethodSource" not in text:
        return set()
    unit = Snapshot({"Fixture.java": text}).files["Fixture.java"]
    fq = "org.junit.jupiter.params.provider.MethodSource"
    allowed = {fq}
    if set(unit["imports"]) & {
        "import " + fq + ";",
        "import org.junit.jupiter.params.provider.*;",
    }:
        allowed.add("MethodSource")
    found = set()
    for node in walk(unit["root"]):
        if (
            node.type != "annotation"
            or txt(node.child_by_field_name("name")) not in allowed
        ):
            continue
        args = node.child_by_field_name("arguments")
        for value in args.named_children:
            if value.type == "element_value_pair":
                if parts(value.child_by_field_name("key")) != "value":
                    continue
                value = value.child_by_field_name("value")
            entries = (
                value.named_children
                if value.type == "element_value_array_initializer"
                else [value]
            )
            for entry in entries:
                if entry.type != "string_literal":
                    continue
                match = re.fullmatch(
                    r'"([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)#[A-Za-z_$][\w$]*(?:\([^"]*\))?"',
                    txt(entry),
                )
                if not match:
                    continue
                owner = match[1].split("$", 1)[0]
                rel = Path(owner.replace(".", "/") + ".java")
                paths = {
                    r / rel
                    for r in roots
                    if (r / rel).is_file() and (r / rel).resolve() == r / rel
                }
                if len(paths) == 1:
                    path = paths.pop()
                    unit_src = Snapshot({rel.as_posix(): path.read_text()})
                    if owner in unit_src.classes:
                        found.add(path)
    return found


def restore(folder, roots, files, names):
    """Restore explicit file fixtures using only the supplied historical test roots."""
    extra = set()
    staged = []
    roots = [p.resolve() for p in roots if p.is_dir()]
    for f, cls in zip(files, names):
        text = f.read_text()
        extra.update(method_sources(text, roots))
        prefix = Path(*cls.split(".")[:-1])
        for literal in re.findall(r'"([\w$./-]+)\.class"', text):
            rel = Path(literal + ".java")
            if rel.is_absolute():
                continue
            matches = set()
            for root in roots:
                for location in [root / prefix / rel, root / rel]:
                    path = location.resolve()
                    if (
                        path.is_relative_to(root)
                        and path.is_file()
                        and not location.is_symlink()
                        and path.stem != f.stem
                    ):
                        matches.add(path)
            if len(matches) == 1:
                extra.update(matches)
        if len(roots) == 1 and re.search(r'"src/test/java(?:/[^"]*)?"', text):
            tree = roots[0]
            dest = folder / "src/test/java"
            if not dest.exists():
                require(
                    not dest.resolve().is_relative_to(tree)
                    and not any(p.is_symlink() for p in tree.rglob("*")),
                    "unsafe fixture directory",
                )
                shutil.copytree(tree, dest)
                staged.append("src/test/java")
    return sorted(extra - set(files)), staged
