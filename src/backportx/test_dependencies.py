"""Paired, non-qualifying replay for suites blocked by prior production APIs."""

from . import fixture_methods, precision
from .behavior import repeated
from .fixture_recovery import independent
from .historical_audit import ERRORS, bytecode
from .migration import compile_trial
from .model import Snapshot, require, txt
from .testport import parse
from .verify import save


def overlays(before, after, target, candidate, tests, refs, names):
    """Only import pre-existing, unchanged static declarations selected by javac."""
    donor = Snapshot({**before.sources, **tests.sources})
    left, roots, members = fixture_methods.project(
        target, donor, refs, tests.sources, names
    )
    right, other, added = fixture_methods.project(
        candidate, donor, refs, tests.sources, names
    )
    require(roots == other and members == added, "asymmetric prerequisite")
    for key in members:
        require(
            key in before.members
            and key in after.members
            and txt(before.members[key].node) == txt(after.members[key].node),
            "prerequisite changed by upstream patch: " + key,
        )
    return left, right, members


def diagnose(v, report, before, after, target, candidate):
    labels = ("control", "focus")
    base = report.get("baseline", {})
    if not (
        report.get("compiled")
        and v.target_tests.get("status") == "READY"
        and report.get("focus", {}).get("status") == "TEST_COMPILE_ERROR"
        and all(base.get(k, {}).get("status") == "TEST_COMPILE_ERROR" for k in labels)
        and base.get("legacy", {}).get("status") == "COMPLETE"
    ):
        return
    data = dict(status="BLOCKED", diagnostic_only=True, accepted=False)
    root = v.root / "test-dependencies"
    try:
        names = set.intersection(
            *(
                fixture_methods.missing(v.baseline / (k + "-compile.log"))
                for k in labels
            )
        )
        if not names:
            return
        root.mkdir()
        data["shared_methods"] = sorted(names)
        tests = parse(v.cfg["control"])
        donor = Snapshot({**before.sources, **tests.sources})
        refs = fixture_methods.index(v, root / "donor", donor, v.libs, v.cfg["sources"])
        left, right, members = overlays(
            before, after, target, candidate, tests, refs, names
        )
        data["members"] = members
        data["source_ids"] = dict(reference=left.id, candidate=right.id)
        sides = {}
        for tag, snapshot in (("reference", left), ("candidate", right)):
            require(
                compile_trial(v, root, tag, snapshot.sources)["compiled"],
                "cannot compile " + tag,
            )
            sides[tag] = [root / tag / "classes", *v.libs]
        rows = {}
        data["counts"] = {}
        for label in ("legacy", *labels):
            d = root / label
            d.mkdir()
            classes = v.baseline / "legacy-classes"
            if label != "legacy":
                result = v.suite(d, label, sides["reference"])
                require(result["status"] == "COMPLETE", "cannot run full " + label)
                classes = d / (label + "-classes")
            locked = bytecode(classes)
            for tag, libs in sides.items():
                independent(classes, libs)
                rows[tag, label] = repeated(v, d / tag, label, libs, classes)
            original = precision.suite(v.baseline if label == "legacy" else d, label)
            require(rows["reference", label] == original, "reference drift: " + label)
            require(bytecode(classes) == locked, "test bytecode drift")
            data["counts"][label] = len(original)
        focus_lock = locked
        restored = repeated(
            v,
            root / "rollback",
            "focus",
            sides["reference"],
            root / "focus/focus-classes",
        )
        require(
            bytecode(root / "focus/focus-classes") == focus_lock,
            "rollback bytecode drift",
        )
        require(restored == rows["reference", "focus"], "rollback mismatch")
        evidence = precision.compare(
            v.target_tests,
            *(rows[tag, k] for k in ("focus", "control", "legacy") for tag in sides),
            precision.suite(root / "focus/candidate/repeat", "focus"),
        )
        data.update(status="REPLAYED", comparison=evidence, rollback=True)
    except ERRORS as exc:
        data["reason"] = str(exc)[:240]
    if root.is_dir():
        save(root / "report.json", data)
    return data
