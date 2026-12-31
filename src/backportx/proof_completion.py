"""Supplement a rejected backport from trusted, frozen inputs. Never promote a candidate."""

from copy import copy
from collections import Counter
import re

from .audit_environment import related
from .behavior import repeated
from .fixture_recovery import independent
from .historical_audit import ERRORS, bytecode, regression
from .migration import compile_trial
from .model import Snapshot, changed, digest, require
from .precision import suite
from .semantic_assessment import inventory
from .verify import load, save, sha, typename
from .witness import restore_body
from .rollback_dependencies import restore


def aligned(left, right):
    require(
        left
        and left.keys() == right.keys()
        and all(
            left[k][0] == right[k][0] and left[k][1] != "SKIP" and right[k][1] != "SKIP"
            for k in left
        ),
        "execution inventory drift",
    )


def rollback_check(before, after, restored):
    aligned(before, after)
    aligned(before, restored)
    require(before == restored, "rollback outcome or error fingerprint drift")
    require(all(r[1] == "PASS" for r in after.values()), "candidate suite not green")
    delta = Counter(before[k][1] for k in before if before[k][1] != "PASS")
    return dict(
        status="RUNTIME_REPRODUCED"
        if delta.get("ERROR")
        else "ASSERTION_REPRODUCED"
        if delta
        else "NO_DELTA",
        recovered=dict(delta),
        instances=len(before),
    )


def rollback(context, v, root, target, candidate, jar):
    require(context.probe["mode"] == "ORIGINAL", "full frozen suite required")
    keys = changed(target, candidate)
    require(
        0 < len(keys) <= 8 and set(keys.values()) == {"modified"}, "unbounded rollback"
    )
    reverted = candidate
    for key in sorted(keys):
        reverted = restore_body(target, reverted, key)
        require(reverted is not None, "cannot restore aligned implementation")
    require(reverted.id == target.id, "residual source change")
    require(
        compile_trial(v, root, "reverted", reverted.sources)["compiled"],
        "rollback compile failed",
    )
    classes = context.classes
    libs = [p for p in v.libs if p != v.baseline / "classes"]
    old = suite(context.v.baseline, "focus")
    current = suite(v.root / "semantic-replay/run", "focus")
    control = root / "reverted/classes"
    independent(classes, [control, *libs])
    locked = bytecode(control)
    original = repeated(v, root / "off", "focus", [control, *libs], classes)
    restored = repeated(v, root / "on", "focus", [jar, *libs], classes)
    require(
        locked == bytecode(control) and restored == current, "rollback replay drift"
    )
    row = rollback_check(old, restored, original)
    require(
        any(
            k in context.signals and old[k][1] != "PASS"
            for k in context.probe["targets"]
        ),
        "unconfirmed target",
    )
    return dict(
        row, restored_source=reverted.id, keys=sorted(keys), test_digest=context.lock
    )


def suites(v, source):
    roots = v.cfg["sources"]
    excluded = {
        p.resolve() for label in ("focus", "legacy", "control") for p in v.cfg[label]
    }
    found = related(source, roots, excluded)
    # Indirect clients often exercise a whole package through public entry points.
    # Refuse overflow instead of selecting whichever tests happen to pass.
    for owner, files in found.items():
        if files:
            continue
        pkg = owner.rpartition(".")[0]
        choices = {}
        for path in roots:
            for f in sorted((path / pkg.replace(".", "/")).glob("*.java")):
                if f.resolve() in excluded or not re.fullmatch(
                    r"Test.+|.+Tests?", f.stem
                ):
                    continue
                require(
                    not f.is_symlink()
                    and f.resolve().is_relative_to(path.resolve())
                    and str(f.resolve()) in v.lock,
                    "outside frozen test roots",
                )
                key = typename(f)
                require(
                    key.rpartition(".")[0] == pkg and key not in choices,
                    "ambiguous test source",
                )
                choices[key] = f
        files.extend(choices.values())
    all_files = {f for group in found.values() for f in group}
    require(
        0 < len(all_files) <= 8 and all(str(f.resolve()) in v.lock for f in all_files),
        "test discovery empty or over budget",
    )
    return found


def supplement(v, root, target, candidate, jar, keys, tools):
    require(0 < len(keys) <= 8, "coverage budget")
    src = Snapshot(
        {target.members[k].path: target.sources[target.members[k].path] for k in keys}
    )
    files = suites(v, src)
    require(
        compile_trial(v, root, "base", target.sources)["compiled"],
        "old build unavailable",
    )
    data = regression(
        v,
        root / "tests",
        files,
        [root / "base/classes", *v.libs],
        None,
        jar,
        tools,
        candidate,
        keys,
    )
    save(root / "tests.json", data)
    require(data["status"] == "MATCH", "supplemental tests changed or unavailable")
    w = copy(v)
    w.cfg = dict(v.cfg, focus=sorted(set(f for group in files.values() for f in group)))
    classes = root / "tests/reference/focus-classes"
    locked = bytecode(classes)
    current = suite(root / "tests/candidate/run", "focus")
    require(
        all(r[1] == "PASS" for r in current.values()), "non-green supplemental baseline"
    )
    methods = {}
    for i, k in enumerate(sorted(keys)):
        hit = data["coverage"]["methods"][k]
        methods[k] = dict(execution=hit)
        if hit != "EXECUTED":
            continue
        projected = restore_body(target, candidate, k)
        require(
            projected and changed(candidate, projected) == {k: "modified"},
            "body isolation failed",
        )
        label = f"restore-{i}"
        projected, deps = restore(v, root, label, target, projected, k)
        if deps:
            methods[k]["restored_references"] = deps
        require(
            compile_trial(v, root, label, projected.sources)["compiled"],
            "body restore failed",
        )
        restored = repeated(
            w, root / label, "focus", [root / label / "classes", *v.libs], classes
        )
        aligned(current, restored)
        methods[k]["restoration"] = dict(Counter(row[1] for row in restored.values()))
        methods[k]["status"] = (
            "EXECUTION_ONLY" if restored == current else "REVIEW_DELTA"
        )
    require(bytecode(classes) == locked, "supplemental class drift")
    return dict(methods=methods, instances=len(current), status="MEASURED")


def complete(v, context, report, snapshots, candidate, tools, history=None, pins=None):
    decision = report.get("contract_decision")
    if not decision or report["accepted"] or not report.get("artifact"):
        return
    before, after, target = snapshots
    facts = decision["facts"]
    root = v.root / "completion"
    root.mkdir()
    jar = v.root / "candidate/overlay.jar"
    frozen = context.v.root / "acceptance/frozen.json"

    def intact():
        require(
            sha(frozen) == context.stamp
            and sha(jar) == report["artifact"]
            and digest(inventory(context.classes)) == context.lock
            and v.fingerprint() == context.v.lock
            and sha(tools) == load(frozen)["coverage_manifest"]
            and all(sha(p) == h for p, h in context.v.test_lock.items()),
            "completion inputs changed",
        )

    intact()
    data = dict(diagnostic_only=True, artifact=report["artifact"], frozen=context.stamp)
    summary = {}

    def attempt(stage, fn, *args):
        try:
            data[stage] = fn(*args)
        except ERRORS as exc:
            data[stage] = dict(status="INCOMPLETE", reason=str(exc)[:200])
        intact()
        summary[stage] = data[stage]["status"]

    if facts["expectations"].get("EXCEPTION_EXPECTED_BEFORE_PATCH"):
        from .behavior_lineage import migrate

        attempt(
            "lineage",
            migrate,
            v,
            context,
            root,
            before,
            after,
            target,
            candidate,
            history,
            pins,
        )
        if data["lineage"].get("same_exception_type"):
            summary["legacy_exception_reproduced"] = True
    if decision["action"] == "VERIFY_EVIDENCE":
        if facts["unexercised"]:
            keys = [
                k
                for k, x in report["historical_acceptance"]["unsupported"].items()
                if x == "NOT_EXERCISED"
            ]
            attempt(
                "coverage", supplement, v, root, target, candidate, jar, keys, tools
            )
            if data["coverage"].get("status") == "MEASURED":
                summary["uncovered_after"] = sum(
                    x["execution"] != "EXECUTED"
                    for x in data["coverage"]["methods"].values()
                )
            summary["execution_only"] = sum(
                x.get("status") == "EXECUTION_ONLY"
                for x in data["coverage"].get("methods", {}).values()
            )
        if facts["rollback_missing"]:
            attempt("rollback", rollback, context, v, root, target, candidate, jar)
    if not summary:
        summary["review"] = "NO_AUTOMATIC_CHANGE"
    if summary.get("legacy_exception_reproduced"):
        report["next_step"] = "REVIEW_PREREQUISITE_REGRESSION"
    elif summary.get("execution_only"):
        report["next_step"] = "ADD_DISCRIMINATING_ASSERTIONS"
    elif summary.get("rollback") == "RUNTIME_REPRODUCED":
        report["next_step"] = "VERIFY_RUNTIME_CONTRACT"
    facts["supplemental"] = summary
    report["completion"] = summary
    save(root / "result.json", dict(data, summary=summary))
    decision_path = v.root / "contract-decision.json"
    save(
        decision_path,
        dict(
            load(decision_path),
            facts=facts,
            completion_sha256=sha(root / "result.json"),
        ),
    )
