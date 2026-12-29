"""Add-only checks for the optional source reconstruction and behavior audit."""

import copy
from xml.etree import ElementTree as ET
from zipfile import BadZipFile
import subprocess

from .audit_environment import related, rebuilt_libraries
from .behavior import compare, original_suite, repeated, compile_deltas
from .evidence import jacoco, AGENT_SHA256
from .model import Snapshot, require, name, changed
from .precision import suite
from .toolchain import read_lock
from .verify import save, sha, load

ERRORS = (
    ValueError,
    KeyError,
    OSError,
    BadZipFile,
    ET.ParseError,
    subprocess.TimeoutExpired,
)


def coverage(v, root, tools, libs, jar, classes, owners, snapshot, keys, rows):
    manifest = load(tools)
    agent = (tools.parent / manifest["agent"]).resolve()
    require(sha(agent) == AGENT_SHA256, "unverified coverage agent")
    cli = read_lock((tools.parent / manifest["jacoco"]).resolve())
    d = root / "coverage"
    d.mkdir()
    xml = jacoco(
        v, d, root / "candidate/run", agent, cli, sorted(owners), jar, libs, classes
    )
    require(suite(d, "focus") == rows, "coverage replay changed a failure")
    bindings = load(v.root / "candidate-javac/bindings.json")
    desc = {**bindings["methods"], **bindings.get("constructors", {})}
    table = {}
    hits = {}
    for c in ET.parse(xml).iter("class"):
        owner = c.get("name").replace("/", ".")
        counter = c.find("counter[@type='INSTRUCTION']")
        if counter is not None:
            hits[owner] = int(counter.get("covered"))
        for m in c.findall("method"):
            counter = m.find("counter[@type='INSTRUCTION']")
            if counter is not None:
                table[owner, m.get("name"), m.get("desc")] = int(counter.get("covered"))
    methods = {}
    for key in keys:
        m = snapshot.members[key]
        label = "<init>" if m.node.type == "constructor_declaration" else name(m.node)
        count = table.get((m.owner, label, desc.get(key)))
        methods[key] = (
            "UNMAPPED" if count is None else "EXECUTED" if count > 0 else "NOT_EXECUTED"
        )
    return dict(classes={o: hits.get(o) for o in sorted(owners)}, methods=methods)


def regression(v, root, files, rebuilt, layers, jar, tools, snapshot, keys):
    require(any(files.values()), "no historical tests discovered")
    w = copy.copy(v)
    selected = sorted(set(f for group in files.values() for f in group))
    w.cfg = dict(v.cfg, focus=selected)
    original = root / "reference"
    original.mkdir(parents=True)
    result = w.suite(original, "focus", w.libs)
    require(result["status"] == "COMPLETE", "supplemental test baseline unavailable")
    classes = original / "focus-classes"
    from .acceptance import replay

    locked = bytecode(classes)
    rows = {"reference": suite(original, "focus")}
    require(
        rows["reference"] == replay(w, root / "repeat", "focus", w.libs, classes),
        "unstable supplemental baseline",
    )
    rows["rebuilt"] = repeated(w, root / "rebuilt", "focus", rebuilt, classes)
    rows["dependencies"] = (
        repeated(w, root / "dependencies", "focus", layers, classes)
        if layers
        else rows["reference"]
    )
    libs = [jar, *w.libs]
    rows["candidate"] = repeated(w, root / "candidate", "focus", libs, classes)
    data = compare(rows)
    data["tests"] = {k: [p.name for p in group] for k, group in files.items()}
    errors = {}
    try:
        companion(v, w, root, classes, rows, data)
    except ERRORS as exc:
        errors["companion"] = str(exc)[:220]
    try:
        data["coverage"] = coverage(
            w, root, tools, libs, jar, classes, files, snapshot, keys, rows["candidate"]
        )
    except ERRORS as exc:
        errors["coverage"] = str(exc)[:220]
    require(locked == bytecode(classes), "supplemental bytecode drift")
    if errors:
        data.update(status="INDETERMINATE", errors=errors)
        return data
    data["status"] = "MATCH" if set(data["counts"]) == {"UNCHANGED"} else "REVIEW"
    return data


def bytecode(folder):
    locked = {f: sha(f) for f in folder.rglob("*.class")}
    require(locked, "missing compiled classes")
    return locked


def companion(v, w, root, classes, rows, data):
    plan = v.root / "history/plan.json"
    probe = load(plan).get("guard_probe", {}) if plan.is_file() else {}
    if probe.get("status") == "REQUIRED":
        # Both variants include the main fix, only the companion guard differs.
        variants = {}
        for stage in ("helper-only", "expanded"):
            cp = v.root / "history" / stage / "classes"
            require(any(cp.rglob("*.class")), "missing companion trial")
            variants[stage] = repeated(w, root / stage, "focus", [cp, *w.libs], classes)
        require(variants["expanded"] == rows["candidate"], "trial and candidate differ")
        left, right = variants["helper-only"], variants["expanded"]
        require(
            left.keys() == right.keys()
            and all(left[k][0] == right[k][0] for k in left),
            "companion identity drift",
        )
        data["guard_probe"] = dict(
            member=probe["member"],
            deltas={
                k: [left[k][1], right[k][1]]
                for k in sorted(left)
                if left[k] != right[k]
            },
        )


def inspect(v, report, target, candidate, tools, history, rebuilt, root, data, gaps):
    jar = v.root / "candidate/overlay.jar"
    providers = report.get("history", {}).get("providers", [])
    layers = None
    if providers:
        classes = v.root / "history/providers/classes"
        require(any(classes.rglob("*.class")), "missing independent provider build")
        layers = [classes, *v.libs]
    data["compile_symbols"] = compile_deltas(v.baseline)
    data["stages"] = ["reference", "rebuilt", "dependencies", "candidate"]
    data["dependencies_only"] = bool(layers)
    for label in ("legacy", "control", "focus"):
        try:
            observed = original_suite(v, root / label, label, rebuilt, layers, report)
        except ERRORS as exc:
            observed = dict(status="INDETERMINATE", reason=str(exc)[:200])
        data["suites"][label] = observed
        if observed["status"] != "COMPARED":
            gaps.add(label + "_unavailable")
            continue
        for kind in observed["counts"]:
            if kind not in ("UNCHANGED", "MAIN_TARGET_RECOVERY", "PREEXISTING_FAILURE"):
                gaps.add(label + "_" + kind.lower())
    prov = {p["path"] for p in providers}
    restored = report.get("history", {}).get("restored", [])
    groups = {}
    if providers:
        groups["providers"] = {
            p: target.sources[p] for p in prov if p in target.sources
        }
        groups["providers"].update({p: history.read(history.old, p) for p in restored})
        data["introduced_files"] = sorted(prov - target.sources.keys())
        if data["introduced_files"]:
            gaps.add("introduced_without_old_tests")
    if report["baseline"]["legacy"].get("status") != "COMPLETE":
        groups["legacy_fallback"] = {
            p: s for p, s in target.sources.items() if p not in prov
        }
    for group, sources in groups.items():
        if not sources:
            data["regression"][group] = dict(status="NO_OLD_TYPE")
            gaps.add(group + "_no_old_type")
            continue
        try:
            files = related(
                Snapshot(sources),
                v.cfg["sources"],
                set(v.cfg["focus"] + v.cfg["control"]),
            )
            keys = sorted(
                k
                for k in changed(target, candidate)
                if k in candidate.members
                and candidate.members[k].path in sources
                and candidate.members[k].kind == "method"
                and candidate.members[k].body
            )
            result = regression(
                v, root / group, files, rebuilt, layers, jar, tools, candidate, keys
            )
            if result.get("guard_probe", {}).get("deltas"):
                gaps.add(group + "_guard_delta")
            if any(not tests for tests in files.values()):
                gaps.add(group + "_missing_tests")
            if not keys or set(
                result.get("coverage", {}).get("methods", {}).values()
            ) != {"EXECUTED"}:
                gaps.add(group + "_method_coverage")
        except ERRORS as exc:
            result = dict(status="INDETERMINATE", reason=str(exc)[:220])
        data["regression"][group] = result
        if result["status"] != "MATCH":
            gaps.add(group + "_regression")


def evaluate(v, report, target, candidate, tools, history):
    root = v.root / "audit"
    root.mkdir()
    gaps = set()
    data = dict(environment=v.rebuild_info, regression={}, suites={})
    try:
        require(v.reconstruction is not None, "historical environment unavailable")
        require(report.get("compiled"), "candidate unavailable")
        libs = rebuilt_libraries(v, target)
        trials = {
            d: bytecode(d)
            for d in (v.root / "history").glob("*/classes")
            if d.name == "classes"
            and d.parent.name in ("providers", "helper-only", "expanded")
        }
        inspect(v, report, target, candidate, tools, history, libs, root, data, gaps)
        require(
            all(locked == bytecode(d) for d, locked in trials.items()),
            "trial bytecode drift",
        )
        rebuilt_libraries(v, target)
    except ERRORS as exc:
        gaps.add("audit_incomplete")
        data["reason"] = str(exc)[:220]
    require(
        v.fingerprint() == v.lock
        and all(sha(p) == stamp for p, stamp in v.test_lock.items())
        and (
            not report.get("compiled")
            or sha(v.root / "candidate/overlay.jar") == report["artifact"]
        )
        and sha(tools) == load(v.root / "acceptance/frozen.json")["coverage_manifest"],
        "historical audit input drift",
    )
    collisions = {
        label: sorted(
            k
            for k, change in row.get("differences", {}).items()
            if change["status"].endswith("_REGRESSION")
            or change["status"] == "MASKED_DEPENDENCY_CHANGE"
        )
        for label, row in {**data["suites"], **data["regression"]}.items()
    }
    data["regressions"] = {k: v for k, v in collisions.items() if v}
    if data["regressions"]:
        gaps.add("observed_regression")
    data.update(
        blockers=sorted(gaps),
        status="REGRESSION" if data["regressions"] else "REVIEW" if gaps else "MATCH",
    )
    save(root / "report.json", data)
    return data
