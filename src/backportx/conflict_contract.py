"""Freeze observable behavior in fresh JVMs and isolate runtime-only changes."""

from copy import copy
from pathlib import Path
import re
from zipfile import ZipFile

from .behavior import repeated
from .fixture_recovery import summary
from .historical_audit import bytecode
from .model import parts, require, walk, name
from .precision import suite
from .verify import cp, command, save, sha

FIELDS = "initial outcome state calls callbacks retry final total_calls total_callbacks".split()
OBSERVE = ("outcome", "calls", "callbacks", "retry", "total_calls", "total_callbacks")
MODES = {
    m + "-" + b for m in ("default", "consume", "rethrow") for b in ("true", "false")
}


def parse(log):
    result = {}
    delegates = set()
    for line in log.splitlines():
        if not line.startswith("TRACE\t"):
            continue
        _, delegate, key, *values = line.split("\t")
        require(
            key not in result and len(values) == len(FIELDS),
            "duplicate or malformed observation",
        )
        delegates.add(delegate)
        result[key] = dict(zip(FIELDS, values))
    require(result.keys() == MODES and len(delegates) == 1, "incomplete callback trace")
    return dict(delegate=delegates.pop(), rows=result)


def compare(old, current):
    require(
        old["delegate"] == current["delegate"]
        and old["rows"].keys() == current["rows"].keys() == MODES,
        "behavior inventory changed",
    )
    conflicts = {}
    for k, r in old["rows"].items():
        x = current["rows"][k]
        require(
            r["initial"] == r["state"] == r["final"] == "absent"
            and r["calls"] == "1"
            and r["retry"] == "normal",
            "unusable reference",
        )
        diff = {f: [r[f], x[f]] for f in OBSERVE if r[f] != x[f]}
        expected = {"initial": "false", "final": "true"}
        if k.endswith("-false"):
            expected["state"] = "true"
        elif r["outcome"] == "same":
            expected["state"] = "false"
        diff.update({f: [v, x[f]] for f, v in expected.items() if x[f] != v})
        if diff:
            conflicts[k] = diff
    return conflicts


def trace(v, root, contract, libs, tag):
    result = []
    for attempt in ("run", "repeat"):
        require(bytecode(contract["classes"]) == contract["lock"], "client drift")
        rc, log = command(
            root,
            tag + "-" + attempt,
            [
                v.bin / "java",
                "-Xmx256m",
                "-cp",
                cp([contract["classes"], *libs]),
                "CallbackTrace",
                *contract["args"],
            ],
        )
        require(not rc, "external trace unavailable: " + tag)
        result.append(parse(log))
    require(result[0] == result[1], "unstable callback trace")
    save(root / (tag + ".json"), result[0])
    return result[0]


def freeze(v, root, task, row, base):
    require(len(task["overrides"]) == 1, "expected one concrete override")
    writer = next(iter(task["candidates"]))
    child = next(iter(task["overrides"])).split("#")[0]
    refs = {
        parts(n).split("::")[1]
        for n in walk(base.members[writer].body)
        if n.type == "method_reference" and parts(n).startswith("this::")
    }
    require(len(refs) == 1, "ambiguous callback")
    args = [
        row["owner"],
        child,
        name(base.members[writer].node),
        row["method"],
        refs.pop(),
        "-",
    ]
    classes = root / "clients"
    rc, _ = command(
        root,
        "client-compile",
        [
            v.bin / "javac",
            "-proc:none",
            "-cp",
            cp(v.libs),
            "-d",
            classes,
            Path(__file__).with_name("CallbackTrace.java"),
        ],
    )
    require(not rc, "Byte Buddy client unavailable")
    c = dict(classes=classes, lock=bytecode(classes), args=args)
    old = trace(v, root, c, v.libs, "old")
    c["args"][-1] = old["delegate"]
    prior = [v.root / "candidate/overlay.jar", *v.libs]
    extra = v.root / "api-migration/overlay.jar"
    if extra.is_file():
        prior.insert(0, extra)
    require(trace(v, root, c, prior, "prior") == old, "preexisting callback drift")
    c.update(old=old, stamp=sha(root / "old.json"))
    return c


def detect(log, libs):
    if "MockMaker" not in log or "Could not self-attach" not in log:
        return
    matches = [p for p in libs if re.fullmatch(r"byte-buddy-agent-[\d.]+\.jar", p.name)]
    if len(matches) != 1:
        return
    with ZipFile(matches[0]) as jar:
        lines = jar.read("META-INF/MANIFEST.MF").decode().splitlines()
        if "Premain-Class: net.bytebuddy.agent.Installer" in lines:
            return matches[0]


def same_tests(before, after):
    require(
        before
        and before.keys() == after.keys()
        and all(x[0] == after[k][0] for k, x in before.items()),
        "test identities changed",
    )
    require(
        all(after[k] == x for k, x in before.items() if x[1] == "PASS"),
        "regressed test",
    )
    require(all(x[1] != "SKIP" for x in after.values()), "skipped test")


def environment(v, root, first, variant):
    # Same precompiled test classes and same JUnit selectors. Never change v.cfg.
    root.mkdir(parents=True, exist_ok=True)
    runs = v.fixture_runs
    labels = sorted(runs)
    log = "\n".join(
        (first / "replay" / label / "run" / (label + ".log")).read_text()
        for label in labels
    )
    agent = detect(log, v.libs) if not v.cfg["agent"] else None
    w = copy(v)
    result = dict(adapted=bool(agent), suites={}, accepted=False)
    if agent:
        result["agent"] = sha(agent)
        w.cfg = dict(v.cfg, agent=agent)
    layers = {"old": v.libs, "first": [first / "candidate/overlay.jar", *v.libs]}
    if variant:
        layers["revision"] = [variant / "candidate/overlay.jar", *v.libs]
    for label in labels:
        classes, lock, _ = runs[label]
        require(bytecode(classes) == lock, "fixture changed")
        record = result["suites"][label] = {}
        observed = {}
        for kind, libs in layers.items():
            if kind == "old":
                folder = v.fixture_manifest.parent / label / "old"
            else:
                folder = (first if kind == "first" else variant) / "replay" / label
            baseline = suite(folder / "run", label)
            require(baseline == suite(folder / "repeat", label), "unstable suite")
            current = (
                repeated(w, root / kind / label, label, libs, classes)
                if agent
                else baseline
            )
            same_tests(baseline, current)
            if kind == "revision":
                same_tests(observed["first"], current)
                same_tests(suite(first / "replay" / label / "run", label), baseline)
            observed[kind] = current
            record[kind] = dict(original=summary(baseline), runtime=summary(current))
        require(bytecode(classes) == lock, "fixture drift")
    if agent:
        require(sha(agent) == result["agent"], "agent drift")
    save(root / "environment.json", result)
    return result


def regression(first, revision, labels):
    failures = []
    for label in labels:
        a, b = [
            suite(root / "replay" / label / "run", label) for root in (first, revision)
        ]
        require(
            a.keys() == b.keys() and all(a[k][0] == b[k][0] for k in a),
            "changed test inventory",
        )
        for key, prev in a.items():
            if prev[1] == "PASS" and b[key][1] != "PASS":
                failures.append((b[key][2] or {}).get("type"))
    return failures


def absent(v, root, c, libs, tag):
    runs = []
    for index in (1, 2):
        rc, log = command(
            root,
            "absent-" + tag + str(index),
            [
                v.bin / "java",
                "-cp",
                cp(libs),
                Path(__file__).with_name("AbsentDelegate.java"),
                *c["args"],
            ],
        )
        require(not rc, "unavailable null behavior")
        runs.append(log.strip().splitlines())
    require(len(runs[0]) == 2 and runs[0] == runs[1], "unstable null behavior")
    return runs[0]
