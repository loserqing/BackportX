"""Resolve production dependencies from javac, pinned history and local withdrawal probes."""

import re
from .migration import header
from .model import Snapshot, name, require, txt, walk
from .port import add_imports, apply_edits, declarations
from .precision import suite
from .projection import children, guard, sig
from .verify import save, sha


def failure_sites(baseline, initial, plan):
    """Keep only production frame candidates shared by three identical target errors."""
    from xml.etree import ElementTree as ET
    from .precision import resolve

    folders = (baseline, initial, initial / "paired")
    runs = [suite(f, "focus") for f in folders]
    eligible = {
        key
        for key, row in runs[0].items()
        if row[1] == "ERROR"
        and all(r.get(key) == row for r in runs[1:])
        and resolve(plan["methods"], key) in plan["targets"]
    }
    pattern = re.compile(
        r"(?m)^\s*at ([\w.$]+)\.([\w$]+|<init>)\(([^():]+\.java):(\d+)\)\s*$"
    )
    shared = None
    for folder in folders:
        frames = set()
        for xml in (folder / "focus-xml").glob("TEST-*.xml"):
            for case in ET.parse(xml).iter("testcase"):
                key = case.get("classname") + "#" + case.get("name")
                if key in eligible:
                    for owner, method, file, line in pattern.findall(
                        case.findtext("error", "")
                    ):
                        frames.add((key, owner, method, file, int(line)))
        shared = frames if shared is None else shared & frames
    return shared


def companion(old, before, introduced, post, helper, sites):
    """A single guard change paired with the helper's introduction at an observed frame."""
    if not before or not sites:
        return [], []
    hits = []
    for key in sorted(
        old.members.keys()
        & before.members.keys()
        & introduced.members.keys()
        & post.members.keys()
    ):
        local, prior, new, pinned = (
            s.members[key] for s in (old, before, introduced, post)
        )
        if not (
            local.body
            and new.body
            and local.kind == "method"
            and header(local) == header(new)
            and sig(local.node) == sig(prior.node)
            and sig(new.node) == sig(pinned.node)
        ):
            continue
        a, b = children(local.body), children(new.body)
        changes = [(x, y) for x, y in zip(a, b) if sig(x) != sig(y)]
        if len(a) != len(b) or len(changes) != 1:
            continue
        x, y = changes[0]
        if (
            x.type != "if_statement"
            or not guard(y)
            or not any(
                n.type == "method_invocation"
                and name(n) == helper
                and not n.child_by_field_name("object")
                for n in walk(y.child_by_field_name("condition"))
            )
        ):
            continue
        method = (
            "<init>"
            if local.node.type == "constructor_declaration"
            else name(local.node)
        )
        cases = sorted(
            {
                case
                for case, owner, fn, file, line in sites
                if (owner, fn, file)
                == (local.owner, method, local.path.rsplit("/", 1)[-1])
                and x.start_point.row < line <= x.end_point.row + 1
            }
        )
        if cases:
            hits.append(
                (
                    (local.path, x.start_byte, x.end_byte, txt(y)),
                    dict(member=key, cases=cases),
                )
            )
    require(len(hits) <= 1, "ambiguous companion guard")
    if not hits:
        return [], []
    edit, evidence = hits[0]
    return [edit], [evidence]


def static_provider(history, current, missing, original, sites):
    """Use the exact static declaration from the pinned parent, with introduction evidence."""
    consumer, short, symbol = missing
    hit = history.locate(current, consumer, short)
    require(hit and hit[0] not in current.sources, "missing or ambiguous static owner")
    path, owner = hit
    require(path in history.paths[history.old], "static provider absent on old branch")
    old = Snapshot({path: history.read(history.old, path)})
    post = Snapshot({path: history.read(history.base, path)})
    options = [
        m
        for m in post.members.values()
        if m.owner == owner and m.kind == "method" and name(m.node) == symbol
    ]
    require(len(options) == 1, "ambiguous static method")
    m = options[0]
    require(
        m.body and {"public", "static"} <= m.flags and m.key not in old.members,
        "unsupported static provider",
    )
    rev, before, introduced = history.introduction(path, owner, method=m)
    require(
        sig(introduced.members[m.key].node) == sig(m.node),
        "helper changed since introduction",
    )
    body = declarations(old)[owner][2]
    names = {
        txt(n) for n in walk(m.node) if n.type in ("identifier", "type_identifier")
    }
    imports = [i for i in post.files[path]["imports"] if i.split(".")[-1][:-1] in names]
    edits, companions = companion(old, before, introduced, post, symbol, sites)
    pos = body.end_byte - 1
    addition = "\n" + " " * m.node.start_point.column + txt(m.node) + "\n"
    common = [(path, pos, pos, addition), *add_imports(old, {path: imports})]
    extra = apply_edits(old, common + edits)
    minimal = apply_edits(old, common).sources[path] if edits else None
    original.update(old.sources)
    return (
        extra.sources,
        minimal,
        dict(
            path=path,
            owner=owner,
            consumer=consumer,
            commit=rev,
            static_method=symbol,
            companions=companions,
            member=m.key,
        ),
    )


def guard_effect(baseline, minimal, expanded, cases):
    """A guard may only clear the same stable errors seen at its own frames."""
    require(
        baseline.keys() == minimal.keys() == expanded.keys()
        and all(
            baseline[k][0] == minimal[k][0] == expanded[k][0]
            and "SKIP" not in (baseline[k][1], minimal[k][1], expanded[k][1])
            for k in baseline
        ),
        "guard probe test identity changed",
    )
    delta = {k for k in minimal if minimal[k] != expanded[k]}
    if not delta:
        return "REDUNDANT"
    require(
        delta == set(cases)
        and all(
            baseline[k] == minimal[k]
            and minimal[k][1] == "ERROR"
            and expanded[k][1] == "PASS"
            for k in delta
        ),
        "unexplained companion effects",
    )
    return "REQUIRED"


def repeated_focus(v, root, label):
    """Run the exact frozen bytecode twice. Do not rebuild or filter tests."""
    folder = root / label
    classes = folder / "classes"

    def stamp():
        return {p: sha(p) for p in classes.rglob("*.class")}

    locked = stamp()
    require(locked, "no compiled dependency probe")
    runs = []
    for stage in ("probe", "repeat"):
        sub = folder / stage
        sub.mkdir()
        outcome = v.suite(
            sub, "focus", [classes, *v.libs], v.baseline / "focus-classes"
        )
        require(
            outcome["status"] == "COMPLETE" and locked == stamp(), "invalid guard probe"
        )
        runs.append(suite(sub, "focus"))
    require(runs[0] == runs[1], "unstable guard probe")
    return runs[0]


def missing_methods(trial):
    """One missing method per owner; repeated diagnostics for a call collapse."""
    methods = sorted(set(map(tuple, trial.get("methods", []))))
    require(
        0 < len(methods) <= 4
        and not any(trial.get(k) for k in ("missing", "access", "arity")),
        "unsupported prerequisite diagnostics",
    )
    return methods


def resolve_scope(v, history, updated, trial, sources, original, record, check):
    """No model or proposal input. Resolve only direct static calls on existing types."""
    root = v.root / "history"
    methods = missing_methods(trial)
    sites = failure_sites(v.baseline, v.baseline.parent / "candidate", v.target_tests)
    variants = {}
    for missing in methods:
        extra, minimal, item = static_provider(
            history, updated, missing, original, sites
        )
        path = item["path"]
        require(path not in sources, "multiple methods on one provider need review")
        sources.update(extra)
        record["providers"].append(item)
        if minimal is not None:
            variants[path] = minimal
    require(len(variants) <= 1, "interacting guard changes need review")
    require(
        check("expanded", sources)["compiled"], "expanded projection failed to compile"
    )
    for item in record["providers"]:
        path = item["path"]
        if path not in variants:
            continue
        reduced = {**sources, path: variants[path]}
        require(
            check("helper-only", reduced)["compiled"], "cannot separate companion guard"
        )
        cases = item["companions"][0]["cases"]
        effect = guard_effect(
            suite(v.baseline, "focus"),
            repeated_focus(v, root, "helper-only"),
            repeated_focus(v, root, "expanded"),
            cases,
        )
        record["guard_probe"] = dict(
            status=effect,
            member=item["companions"][0]["member"],
            cases=cases,
            variants=["helper-only", "expanded"],
            runs_per_variant=2,
        )
        if effect == "REDUNDANT":
            sources[path] = variants[path]
            item["companions"] = []
        save(root / "plan.json", record)
