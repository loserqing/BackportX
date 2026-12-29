"""Independently compile and replay narrow production API backports for review."""

from copy import copy
from pathlib import Path
from zipfile import ZipFile

from .audit_environment import rebuilt_libraries
from .behavior import repeated
from .fixture_recovery import compile_candidate, independent, summary
from .historical_audit import ERRORS, bytecode
from .intent import compare_bindings
from .model import Snapshot, changed, require, txt, walk
from .port import apply_edits, declarations, diff
from .precision import suite
from .toolchain import call_bindings, compare, read_lock
from .verify import command, cp, load, save, sha


MATCH = {"SAME_READ", "EXTRACTED_READ"}


def analyze(v, root, tools, names, variant=None):
    """Use the locked ASM distribution already required by the coverage CLI."""
    _, reference, rebuilt, _ = v.reconstruction
    jars = read_lock((tools.parent / load(tools)["jacoco"]).resolve())
    rc, log = command(
        root,
        "confirm" if variant else "analyze",
        [
            v.bin / "java",
            "-Xmx384m",
            "-cp",
            cp(jars),
            Path(__file__).with_name("ApiReads.java"),
            v.fixture_manifest.parent / "compiler-only",
            reference,
            rebuilt,
            v.root / "candidate/classes",
            ",".join(sorted(names)),
            variant or "-",
            *(x[0] for x in v.fixture_runs.values()),
        ],
    )
    require(rc == 0, "ASM API comparison unavailable")
    result = {}
    for line in log.splitlines():
        if not line.startswith("API\t"):
            continue
        _, path, method, desc, kind, *details = line.split("\t")
        owner = path.replace("/", ".")
        key = owner + "#" + method + desc
        result[key] = dict(
            owner=owner, method=method, descriptor=desc, status=kind, details=details
        )
    return result


def project(history, candidate, records):
    """Only append pinned declarations, never replace virtual calls or state updates."""
    old = {}
    donors = {}
    chosen = {}
    for row in records.values():
        if row["status"] not in MATCH:
            continue
        owner = row["owner"]
        path = history.find(owner)
        require(path and path in history.paths[history.old], "no pinned source pair")
        donors[path] = history.read(history.base, path)
        old[path] = candidate.sources.get(path, history.read(history.old, path))
        chosen[owner + "#" + row["method"] + "()"] = row
    require(chosen, "no supported expression match")
    before, up = Snapshot(old), Snapshot(donors)
    classes = declarations(before)
    edits = []
    for key, r in sorted(chosen.items()):
        m = up.members.get(key)
        require(
            m and m.body and key not in before.members and m.owner in classes,
            "unmatched source declaration",
        )
        require(
            m.node.type == "method_declaration"
            and not m.flags.intersection({"static", "private", "synchronized"})
            and "@" not in m.header()
            and "throws" not in m.header()
            and not any(
                n.type
                in (
                    "assignment_expression",
                    "update_expression",
                    "object_creation_expression",
                    "lambda_expression",
                )
                for n in walk(m.body)
            ),
            "unsupported accessor declaration",
        )
        field = m.owner + "#" + r["details"][0]
        require(
            field in before.members
            and field in up.members
            and txt(before.members[field].node) == txt(up.members[field].node),
            "field declaration differs",
        )
        pos = classes[m.owner][2].end_byte - 1
        edits.append((m.path, pos, pos, "\n    " + txt(m.node) + "\n"))
    after = apply_edits(before, edits)
    require(changed(before, after) == {k: "added" for k in chosen}, "out-of-scope edit")
    return before, after, chosen


def build(v, root, tools, names, records, before, after, chosen, data):
    parent = [v.root / "candidate/overlay.jar", *v.libs]
    release = v.cfg["release"]
    bindings = []
    for label, snap in (("before", before), ("after", after)):
        info = call_bindings(
            root / label, snap, release, parent, command, v.bin / "java", v.compiler
        )
        save(root / label / "bindings.json", info)
        bindings.append(info)
    data["bindings"] = compare_bindings(before, after, *bindings)
    require(
        data["bindings"]["status"] == "STABLE"
        and all(
            bindings[1]["methods"].get(k) == r["descriptor"] for k, r in chosen.items()
        ),
        "compiler binding mismatch",
    )
    classes = root / "classes"
    files = [root / "after/source" / p for p in after.sources]
    require(
        not v.compile(root, "compile", files, classes, parent),
        "historical compiler rejected migration",
    )
    confirm = analyze(v, root, tools, names, classes)
    require(
        all(confirm.get(k) == r for k, r in records.items() if r["status"] in MATCH),
        "recompiled accessor differs",
    )
    jar = root / "overlay.jar"
    with ZipFile(jar, "w") as z:
        for p in sorted(classes.rglob("*.class")):
            z.write(p, p.relative_to(classes))
    owners = sorted({r["owner"] for r in chosen.values()})
    data["compatibility"] = test = compare(
        root,
        parent,
        owners,
        jar,
        v.cfg["japicmp"],
        v.cfg.get("target_jvm"),
        command,
        v.bin / "java",
    )
    require(
        test["api"] == test["bytecode"] == "OK", "API or JVM compatibility unverified"
    )
    data["artifact"] = sha(jar)
    (root / "production.patch").write_text(diff(before.sources, after.sources))
    return [jar, *parent]


def replay(v, root, libs, data, report, target, history):
    w = copy(v)
    w.root = root
    suites = data["suites"] = {}
    for label, (classes, locked, _) in v.fixture_runs.items():
        require(locked == bytecode(classes), "frozen fixture drift")
        independent(classes, libs[:1])
        row = suites[label] = dict(target_compile=compile_candidate(w, label, libs))
        original = v.root / "fixture-candidate" / label
        prior = suite(original / "run", label)
        require(prior == suite(original / "repeat", label), "unstable parent")
        current = repeated(v, root / "replay" / label, label, libs, classes)
        require(
            locked == bytecode(classes)
            and prior.keys() == current.keys()
            and all(prior[k][0] == current[k][0] for k in prior),
            "changed test inventory",
        )
        row.update(
            before=summary(prior),
            after=summary(current),
            changes={
                k: [prior[k][1], current[k][1]] for k in prior if prior[k] != current[k]
            },
        )
        require(
            all(current[k] == r for k, r in prior.items() if r[1] == "PASS"),
            "regressed test",
        )
    for label in ("legacy", "control", "focus"):
        if label in suites or report.get(label, {}).get("status") != "COMPLETE":
            continue
        classes = v.baseline / (label + "-classes")
        prior = suite(v.root / "candidate", label)
        current = repeated(v, root / "replay" / label, label, libs, classes)
        require(current == prior, "changed original suite: " + label)
        suites[label] = dict(status="UNCHANGED", instances=len(prior))
    from .audit_environment import related

    plan = report.get("history", {})
    paths = {p["path"] for p in plan.get("providers", [])}
    for group in ("providers", "legacy_fallback"):
        directory = v.root / "audit" / group
        classes = directory / "reference/focus-classes"
        if not (directory / "candidate/run/focus.json").is_file():
            continue
        original = {
            p: s
            for p, s in target.sources.items()
            if (p in paths) == (group == "providers")
        }
        if group == "providers":
            original.update(
                {p: history.read(history.old, p) for p in plan.get("restored", [])}
            )
        files = related(
            Snapshot(original), v.cfg["sources"], set(v.cfg["focus"] + v.cfg["control"])
        )
        w.cfg = dict(
            v.cfg, focus=sorted({p for per_owner in files.values() for p in per_owner})
        )
        prior = suite(directory / "candidate/run", "focus")
        locked = bytecode(classes)
        current = repeated(w, root / "replay" / group, "focus", libs, classes)
        require(
            current == prior and bytecode(classes) == locked,
            "changed supplemental suite: " + group,
        )
        suites[group] = dict(status="UNCHANGED", instances=len(prior))


def evaluate(v, history, target, candidate, report, tools):
    if not getattr(v, "fixture_runs", None) or not v.reconstruction:
        return
    names = set()
    for row in report["fixture_diagnostics"]["suites"].values():
        compile_result = row.get("target_compile", {})
        names.update(
            compile_result.get("projection", compile_result).get("missing", [])
        )
    if not names:
        return
    root = v.root / "api-migration"
    root.mkdir()
    data = dict(
        status="REVIEW",
        accepted=False,
        parent=report["artifact"],
        requested=sorted(names),
    )
    try:
        rebuilt_libraries(v, target)
        require(
            v.api_symbols == bytecode(v.fixture_manifest.parent / "compiler-only"),
            "upstream symbols drift",
        )
        require(
            sha(tools) == load(v.root / "acceptance/frozen.json")["coverage_manifest"],
            "tool manifest drift",
        )
        data["matches"] = records = analyze(v, root, tools, names)
        before, after, chosen = project(history, candidate, records)
        libs = build(v, root, tools, names, records, before, after, chosen, data)
        replay(v, root, libs, data, report, target, history)
        require(sha(libs[0]) == data["artifact"], "migration artifact drift")
        require(
            v.api_symbols == bytecode(v.fixture_manifest.parent / "compiler-only"),
            "upstream symbols drift",
        )
        original = {
            **{k: history.read(history.old, k) for k in before.sources},
            **target.sources,
        }
        (root / "combined.patch").write_text(
            diff(original, {**candidate.sources, **after.sources})
        )
        data["status"] = "REPLAYED_FOR_REVIEW"
    except ERRORS as exc:
        data["reason"] = str(exc)[:220]
    require(
        sha(v.root / "candidate/overlay.jar") == report["artifact"]
        and sha(v.fixture_manifest) == v.fixture_stamp
        and v.fingerprint() == v.lock
        and all(sha(p) == stamp for p, stamp in v.test_lock.items()),
        "API experiment input drift",
    )
    report["api_migration"] = data
    save(root / "report.json", data)
