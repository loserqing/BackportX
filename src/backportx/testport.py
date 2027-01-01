"""Project frozen JUnit deltas onto historical test fixtures, outside the strict gate."""

import copy
import re

from .migration import identifiers
from .model import Snapshot, digest, require, tokens, txt, walk
from .port import add_imports, apply_edits, declarations, diff, package_owner
from .precision import resolve, suite
from .verify import save, sha

TEST = (
    r"@(?:[\w$]+\.)*(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b"
)


def parse(files):
    return Snapshot({f"{i}/{p.name}": p.read_text() for i, p in enumerate(files)})


def stage_helpers(history, v, root, sources, log):
    """Use javac's missing class names and package/import scope, never a production tree."""
    if not history or not log.is_file():
        return []
    symbols = set(re.findall(r"symbol:\s+class\s+([\w$]+)", log.read_text()))
    # A missing static receiver such as Helper.make() is reported as a variable.
    # Only consider an identifier in receiver position, not arbitrary values.
    variables = set(re.findall(r"symbol:\s+variable\s+([A-Z][\w$]*)", log.read_text()))
    options = set()
    for info in sources.files.values():
        receivers = {
            txt(obj)
            for node in walk(info["root"])
            if node.type == "method_invocation"
            and (obj := node.child_by_field_name("object"))
            and obj.type == "identifier"
        }
        for sym in (symbols & identifiers(info["root"])) | (variables & receivers):
            imports = [
                i[7:-1]
                for i in info["imports"]
                if not i.startswith("import static ") and i.endswith("." + sym + ";")
            ]
            if len(imports) > 1:
                continue
            owner = (
                imports[0]
                if imports
                else ".".join(filter(None, [info["package"], sym]))
            )
            if re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", owner):
                options.add(owner)
    staged = []
    for owner in sorted(options):
        rel = owner.replace(".", "/") + ".java"
        if any(
            r + rel in history.paths[rev]
            for r in history.roots
            for rev in (history.base, history.old)
        ):
            continue
        paths = [
            r[: -len("main/java/")] + "test/java/" + rel
            for r in history.roots
            if r.endswith("src/main/java/")
        ]
        hits = [
            p
            for p in paths
            if p in history.paths[history.base] and p not in history.paths[history.old]
        ]
        if len(hits) != 1 or any((r / rel).exists() for r in [root, *v.cfg["sources"]]):
            continue
        helper = history.read(history.base, hits[0])
        unit = Snapshot({rel: helper})
        if set(unit.classes) != {owner} or any(
            re.search(TEST, m.header()) for m in unit.members.values()
        ):
            continue
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(helper.encode())
        staged.append(hits[0])
    if staged and root not in v.cfg["sources"]:
        v.cfg["sources"].append(root)
    return staged


def compile_helpers(v, history, root, snap, libs):
    """Let javac drive transitive fixture discovery, bounded to trusted test roots."""
    directory = root / "helpers"
    staged = stage_helpers(
        history, v, directory, snap, v.baseline / "focus-compile.log"
    )
    if not history:
        return staged
    for i in range(6):
        probe = root / ("probe-" + str(i))
        probe.mkdir()
        if (
            v.compile(probe, "javac", v.cfg["focus"], probe / "classes", libs, True)
            == 0
        ):
            break
        units = {
            **snap.sources,
            **{
                "helpers/" + str(p.relative_to(directory)): p.read_text()
                for p in directory.rglob("*.java")
            },
        }
        found = stage_helpers(
            history, v, directory, Snapshot(units), probe / "javac.log"
        )
        if not found:
            break
        staged.extend(found)
    return staged


def project(plan, old, control, new):
    """Start with the old fixture. Add tests verbatim and follow local helper references."""
    targets = set(plan["targets"])
    edits = []
    moved = []
    imports = {}
    originals = declarations(old)
    nested = declarations(new)
    for owner in sorted({new.members[k].owner for k in targets}):
        require(owner in originals, "missing historical fixture " + owner)
        path, _, body = originals[owner]
        chosen = [
            new.members[k] for k in sorted(targets) if new.members[k].owner == owner
        ]
        refs = set()
        additions = []
        for m in chosen:
            require(
                digest(txt(m.node)) == plan["intent"][m.key]["method_digest"],
                "target changed",
            )
            if m.key in old.members:
                dest = old.members[m.key]
                require(
                    m.key in control.members
                    and tuple(tokens(dest.node))
                    == tuple(tokens(control.members[m.key].node)),
                    "divergent historical test: " + m.key,
                )
                edits.append(
                    (path, dest.node.start_byte, dest.node.end_byte, txt(m.node))
                )
            else:
                additions.append(m.node)
            refs.update(identifiers(m.node))
        pool = {}
        for k, (p, node, _) in nested.items():
            if k.rpartition("$")[0] == owner and k not in originals:
                pool[k] = (k.rsplit("$", 1)[1], node)
        for k, m in new.members.items():
            if (
                m.owner != owner
                or k in targets
                or k in old.members
                or m.kind not in ("method", "field")
            ):
                continue
            if re.search(TEST, m.header()) or m.node.type == "constructor_declaration":
                continue
            pool[k] = (m.symbol.split("(")[0], m.node)
        while True:
            more = [k for k, (symbol, _) in pool.items() if symbol in refs]
            if not more:
                break
            for k in more:
                _, node = pool.pop(k)
                require(
                    not re.search(
                        r"@(Before|After|Rule|ClassRule|Test)\w*\b", txt(node)
                    ),
                    "lifecycle or test helper requires review",
                )
                moved.append(k)
                refs.update(identifiers(node))
                additions.append(node)
        if additions:
            pos = body.end_byte - 1
            content = []
            for node in sorted(additions, key=lambda n: n.start_byte):
                content.append(" " * node.start_point.column + txt(node))
            edits.append((path, pos, pos, "\n" + "\n\n".join(content) + "\n"))
        imports.setdefault(path, set()).update(
            i
            for i in new.files[chosen[0].path]["imports"]
            if i.split(".")[-1][:-1] in refs
        )
    result = apply_edits(old, edits + add_imports(old, imports))
    for k in targets:
        require(
            digest(txt(result.members[k].node)) == plan["intent"][k]["method_digest"],
            "test projection drift",
        )
    for k in old.members.keys() - targets:
        require(
            txt(result.members[k].node) == txt(old.members[k].node),
            "changed historical fixture",
        )
    return result, sorted(moved)


def write_sources(root, snapshot):
    files = []
    for path, text in snapshot.sources.items():
        f = root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(text.encode())
        files.append(f)
    return files


def run_pair(verifier, root, snap, libs, history, kotlin_sources=None):
    v = copy.copy(verifier)
    v.cfg = dict(
        verifier.cfg,
        focus=write_sources(root / "src", snap),
        sources=list(verifier.cfg["sources"]),
    )
    if kotlin_sources:
        from . import kotlin

        records = kotlin.index(v, v.cfg["focus"], root / "kotlin")
        v.kotlin_index.update(records)
        actual = kotlin.declarations(records, v.cfg["focus"])
        for key in set(v.target_tests["targets"]).intersection(
            v.target_tests.get("kotlin", [])
        ):
            require(
                key in actual
                and actual[key]["digest"]
                == v.target_tests["intent"][key]["method_digest"],
                "migrated Kotlin target changed",
            )
    helpers = {} if kotlin_sources else compile_helpers(v, history, root, snap, libs)
    locked = {p: sha(p) for p in root.rglob("*") if p.suffix in (".java", ".kt")}
    save(
        root / "inputs.json",
        dict(
            snapshot=snap.id,
            files={str(p.relative_to(root)): h for p, h in locked.items()},
        ),
    )
    data = dict(helpers=helpers, source=snap.id)
    binaries = None
    for label, cp in (("candidate", libs), ("original", v.libs), ("repeat", libs)):
        dest = root / label
        dest.mkdir()
        data[label] = v.suite(
            dest,
            "focus",
            cp,
            None if label == "candidate" else root / "candidate/focus-classes",
        )
        require(
            all(sha(p) == h for p, h in locked.items()), "test migration source drift"
        )
        if data[label]["status"] != "COMPLETE":
            return dict(data, status="INCOMPLETE")
        inventory = {
            str(p.relative_to(root)): sha(p)
            for p in (root / "candidate/focus-classes").rglob("*.class")
        }
        require(
            inventory and (binaries is None or binaries == inventory),
            "migrated test binaries changed",
        )
        binaries = inventory
    final, prior, repeat = [
        suite(root / x, "focus") for x in ("candidate", "original", "repeat")
    ]
    if (
        final != repeat
        or final.keys() != prior.keys()
        or any(final[k][0] != prior[k][0] for k in final)
    ):
        return dict(data, status="UNSTABLE_REPLAY")
    data["outcomes"] = {k: prior[k][1] + " -> " + row[1] for k, row in final.items()}
    return dict(data, status="COMPLETE")


def validate(plan, old, final, prior):
    if plan.get("removed"):
        return "REMOVED_METHODS"
    mapped = {k: resolve(plan["methods"], k) for k in final}
    targets = set(plan["targets"])
    added = {k for k, m in mapped.items() if plan["targets"].get(m) == "added"}
    if not targets <= set(mapped.values()) or any(
        final[k][1] != "PASS" for k, m in mapped.items() if m in targets
    ):
        return "TARGET_INCOMPLETE"
    if final.keys() - added != old.keys():
        return "INVENTORY_DRIFT"
    for k in old:
        if old[k][0] != final[k][0]:
            return "INVENTORY_DRIFT"
        if mapped[k] not in targets and not old[k] == final[k] == prior[k]:
            return "LEGACY_DRIFT"
    if any(row[1] != "PASS" for row in old.values()):
        return "LEGACY_UNVERIFIED"
    return "TARGETS_AND_LEGACY_PASS"


def migrate_tests(v, history, root, libs):
    from .witness import isolate

    plan = v.target_tests
    root.mkdir()
    if any(
        p.suffix == ".kt"
        for group in ("legacy", "control", "focus")
        for p in v.cfg[group]
    ):
        from . import kotlin

        def java(group):
            return [p for p in v.cfg[group] if p.suffix == ".java"]

        kt = kotlin.project(v, plan)
        java_keys = set(plan["targets"]) - set(plan.get("kotlin", []))
        sources = {}
        moved = []
        if java_keys:
            mixed = dict(plan, targets={k: plan["targets"][k] for k in java_keys})
            projected, moved = project(
                mixed,
                parse(java("legacy")),
                parse(java("control")),
                parse(java("focus")),
            )
            sources.update(projected.sources)
        else:
            sources.update(
                {f"{i}/{p.name}": p.read_text() for i, p in enumerate(java("legacy"))}
            )
        sources.update(kt)
        projected = kotlin.TestSources(sources)
        return validate_projection(v, root, projected, libs, history, moved, kt)
    control, new = parse(v.cfg["control"]), parse(v.cfg["focus"])
    if not v.cfg["legacy"] or not (v.baseline / "legacy.json").exists():
        # A projected pre-change control never becomes an old regression suite.
        keys = {k: op for k, op in plan["targets"].items() if op == "modified"}
        if not keys:
            return dict(status="NO_LEGACY")
        subset = dict(
            targets=keys,
            intent={
                k: dict(method_digest=digest(txt(control.members[k].node)))
                for k in keys
            },
        )
        snap = isolate(subset, v.cfg["control"])
        data = run_pair(v, root, snap, libs, history)
        if data["status"] == "COMPLETE":
            final = suite(root / "candidate", "focus")
            prior = suite(root / "original", "focus")
            exact = {resolve(plan["methods"], k) for k in final} == set(keys)
            data["status"] = (
                "CONTROL_ONLY"
                if exact
                and final == prior
                and all(x[1] == "PASS" for x in final.values())
                else "CONTROL_REVIEW"
            )
        return data
    old = parse(v.cfg["legacy"])
    projected, moved = project(plan, old, control, new)
    return validate_projection(v, root, projected, libs, history, moved)


def validate_projection(v, root, projected, libs, history, moved, kt=None):
    plan = v.target_tests
    data = run_pair(v, root, projected, libs, history, kt)
    data["declarations"] = moved
    if data["status"] == "COMPLETE":
        data["status"] = validate(
            plan,
            suite(v.baseline, "legacy"),
            suite(root / "candidate", "focus"),
            suite(root / "original", "focus"),
        )
    return data


def export_patch(v, root):
    """One patch relative to a single original test source root, including new helpers."""
    require(
        not any(p.suffix == ".kt" for p in v.cfg["legacy"]),
        "mixed fixture export requires review",
    )
    original = {}
    projected = {}
    roots = set()
    for i, p in enumerate(v.cfg["legacy"]):
        source = p.read_bytes().decode()
        rel = package_owner(p.name, source).replace(".", "/") + ".java"
        matches = [d for d in v.cfg["sources"] if (d / rel).resolve() == p.resolve()]
        require(
            len(matches) == 1 and rel not in original and source == p.read_text(),
            "ambiguous test root or normalized input",
        )
        roots.add(matches[0])
        original[rel] = source
        projected[rel] = (root / "src" / str(i) / p.name).read_bytes().decode()
    require(len(roots) == 1, "multiple test roots")
    helper_root = root / "helpers"
    for p in sorted(helper_root.rglob("*.java")):
        rel = p.relative_to(helper_root).as_posix()
        require(
            rel not in projected and not (next(iter(roots)) / rel).exists(),
            "test path collision",
        )
        projected[rel] = p.read_bytes().decode()
    patch = diff(original, projected)
    require(patch, "no test changes")
    (root / "tests.patch").write_bytes(patch.encode())
    return dict(
        path="intent/migration/tests.patch",
        relative_to="TEST_SOURCE_ROOT",
        sha256=sha(root / "tests.patch"),
    )
