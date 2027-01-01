"""Independent observations on frozen upstream tests. Never grants acceptance."""

import copy
import re

from .migration import header
from .model import Snapshot, digest, require, txt
from .port import apply_edits
from .precision import resolve, suite
from .verify import save, sha


def isolate(plan, files):
    """Keep every target method, lifecycle callback, field and helper intact."""
    original = Snapshot({f"{i}/{p.name}": p.read_text() for i, p in enumerate(files)})
    keep = plan["targets"]
    relevant = {original.members[k].path for k in keep}
    edits = []
    for k, m in original.members.items():
        if (
            k not in keep
            and m.kind == "method"
            and re.search(
                r"@(?:[\w$]+\.)*(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b",
                m.header(),
            )
        ):
            edits.append((m.path, m.node.start_byte, m.node.end_byte, ""))
    reduced = apply_edits(original, edits)
    for k in keep:
        require(
            digest(txt(reduced.members[k].node)) == plan["intent"][k]["method_digest"],
            "target test changed",
        )
    return Snapshot({p: reduced.sources[p] for p in sorted(relevant)})


def observe(plan, full, rollback, replay):
    def group(rows):
        return {k: resolve(plan["methods"], k) for k in rows}

    mapped = group(full)
    if (
        full != replay
        or full.keys() != rollback.keys()
        or any(full[k][0] != rollback[k][0] for k in full)
    ):
        return dict(status="UNSTABLE_REPLAY")
    targets = set(plan["targets"])
    if (
        targets != set(mapped.values())
        or plan.get("removed")
        or any(x[1] == "SKIP" for x in full.values())
    ):
        return dict(status="INCOMPLETE_TARGET")
    delta = {k: rollback[k][1] + " -> " + full[k][1] for k in sorted(full)}
    if any(x[1] != "PASS" for x in full.values()):
        status = "TARGET_FAILED"
    elif any(x[1] == "SKIP" for x in rollback.values()):
        status = "INCOMPLETE_TARGET"
    elif any(x[1] == "ERROR" for x in rollback.values()):
        status = "TARGET_RUNTIME_DELTA"
    elif any(x[1] == "FAIL" for x in rollback.values()):
        status = "TARGET_ASSERTION_DELTA"
    else:
        status = "NO_TARGET_DELTA"
    return dict(status=status, outcomes=delta)


def measure(verifier, history, report, target, candidate, tools=None):
    plan = verifier.target_tests
    if plan["status"] != "READY":
        return dict(status=plan["status"])
    root = verifier.root / "intent"
    root.mkdir()
    v = copy.copy(verifier)
    v.cfg = dict(verifier.cfg, focus=[], sources=list(verifier.cfg["sources"]))
    kotlin = "kotlin" in plan
    from .testport import write_sources, compile_helpers, migrate_tests, export_patch
    from .effectiveness import evaluate

    if kotlin:
        from .kotlin import isolate as isolate_jvm

        v.cfg["focus"], slice_id = isolate_jvm(v, plan, verifier.cfg["focus"], root)
    else:
        snap = isolate(plan, verifier.cfg["focus"])
        slice_id = snap.id
        v.cfg["focus"] = write_sources(root / "tests", snap)
    jar = verifier.root / "candidate/overlay.jar"
    libs = [jar, *v.libs]
    helpers = {} if kotlin else compile_helpers(v, history, root, snap, libs)
    providers = verifier.root / "history/providers/classes"
    has_providers = (
        history is not None and history.record.get("status") == "FILE_MINIMAL"
    )
    locked = {p: sha(p) for d in (root, providers) for p in d.rglob("*") if p.is_file()}
    save(
        root / "frozen.json",
        dict(intent=plan["intent"], test_helpers=helpers, slice=slice_id),
    )
    full = root / "full"
    full.mkdir()
    results = dict(full=v.suite(full, "focus", libs))
    observation = dict(status="TARGET_UNAVAILABLE")
    if results["full"]["status"] == "COMPLETE":
        classes = full / "focus-classes"
        for stage, cp in (
            ("without-main", [providers, *v.libs] if has_providers else v.libs),
            ("repeat", libs),
        ):
            d = root / stage
            d.mkdir()
            results[stage] = v.suite(d, "focus", cp, classes)
        if all(x["status"] == "COMPLETE" for x in results.values()):
            observation = observe(
                plan,
                *(suite(root / d, "focus") for d in ("full", "without-main", "repeat")),
            )
    if observation["status"] in (
        "NO_TARGET_DELTA",
        "TARGET_RUNTIME_DELTA",
        "TARGET_ASSERTION_DELTA",
    ):
        observation["body_checks"] = probe_bodies(
            v, root, plan, target, candidate, report["contract"]
        )
    observation["effectiveness"] = evaluate(
        v, root, tools, candidate, report["contract"], plan, observation
    )
    try:
        migration = migrate_tests(verifier, history, root / "migration", libs)
    except (KeyError, ValueError) as error:
        migration = dict(status="REVIEW", reason=str(error)[:200])
    if migration["status"] == "TARGETS_AND_LEGACY_PASS":
        migrated = suite(root / "migration/candidate", "focus")
        isolated = (
            suite(full, "focus") if results["full"]["status"] == "COMPLETE" else {}
        )
        targets = {
            k: r
            for k, r in migrated.items()
            if resolve(plan["methods"], k) in plan["targets"]
        }
        if not targets or targets != isolated:
            migration["status"] = "TARGET_FIXTURE_DRIFT"
        else:
            try:
                migration["patch"] = export_patch(verifier, root / "migration")
            except ValueError as exc:
                migration["export_review"] = str(exc)[:200]
    observation["test_migration"] = dict(migration, diagnostic_only=True)
    save(root / "migration.json", observation["test_migration"])
    require(
        verifier.fingerprint() == verifier.lock
        and sha(jar) == report["artifact"]
        and all(sha(p) == h for p, h in {**locked, **verifier.test_lock}.items()),
        "intent inputs changed",
    )
    evidence = dict(
        **observation,
        comparison="PROVIDERS_ONLY" if has_providers else "ORIGINAL",
        results=results,
        helpers=helpers,
        diagnostic_only=True,
    )
    save(root / "result.json", evidence)
    return evidence


def restore_body(target, candidate, key):
    """Change one implementation only, retaining the surrounding candidate API."""
    if key not in target.members or key not in candidate.members:
        return None
    old, new = target.members[key], candidate.members[key]
    if (
        not old.body
        or not new.body
        or old.node.type != "method_declaration"
        or header(old) != header(new)
        or txt(old.body) == txt(new.body)
    ):
        return None
    return apply_edits(
        candidate, [(new.path, new.body.start_byte, new.body.end_byte, txt(old.body))]
    )


def probe_bodies(v, root, plan, target, candidate, contract):
    from .migration import compile_trial

    from .mixed import obligations, slot
    from .rollback_dependencies import restore

    results = {}
    keys = obligations(contract)
    if len(keys) > 8:
        return dict(status="BUDGET_EXCEEDED")
    for i, k in enumerate(keys):
        inherited = contract.get("mixed", {}).get("inherited", {}).get(k)
        if inherited:
            member = candidate.members.get(k)
            if not member or k in target.members:
                results[k] = dict(status="MISSING_OVERRIDE")
                continue
            # Remove only this override, leaving the JVM to dispatch to the ancestor.
            projected = apply_edits(
                candidate,
                [(member.path, member.node.start_byte, member.node.end_byte, "")],
            )
        else:
            projected = restore_body(target, candidate, k)
        if projected is None:
            results[k] = dict(status="NO_ALIGNED_BODY")
            continue
        label = "body-" + str(i)
        if inherited:
            # Other candidate edits may have redirected the inherited implementation.
            fallback = v.bind("intent/" + label + "-javac", projected)
            signature = slot(k, inherited["descriptor"])
            if fallback.get("inherited", {}).get(signature) != [inherited["origin"]]:
                results[k] = dict(status="INHERITED_DISPATCH_UNCONFIRMED")
                continue
        dependencies = []
        if not inherited:
            try:
                projected, dependencies = restore(v, root, label, target, projected, k)
            except (ValueError, OSError) as exc:
                results[k] = dict(status="RESTORE_UNRESOLVED", reason=str(exc)[:180])
                continue
        check = compile_trial(v, root, label, projected.sources)
        if not check["compiled"]:
            results[k] = dict(status="RESTORE_NOT_COMPILABLE")
            continue
        folder = root / label
        libs = [folder / "classes", *v.libs]
        valid = True
        # compile_trial owns folder. Only the replay needs a new directory.
        repeat = folder / "repeat"
        repeat.mkdir()
        for d in (folder, repeat):
            run = v.suite(d, "focus", libs, root / "full/focus-classes")
            if run["status"] != "COMPLETE":
                valid = False
                break
        if not valid:
            results[k] = dict(status="RESTORE_UNAVAILABLE")
            continue
        first = suite(folder, "focus")
        if first != suite(repeat, "focus"):
            results[k] = dict(status="UNSTABLE_REPLAY")
            continue
        row = observe(
            plan, suite(root / "full", "focus"), first, suite(root / "repeat", "focus")
        )
        results[k] = dict(row, folder=label)
        if dependencies:
            results[k]["restored_references"] = dependencies
    return results


def provider_tests(verifier, history, target, *, supplemental=False):
    """Compare old tests for affected providers on the original and full classpaths."""
    from .testbridge import discover

    files = {
        r["path"]: target.sources[r["path"]]
        for r in history.record["providers"]
        if r["path"] in target.sources
    }
    for path in history.record.get("restored", []):
        files[path] = history.read(history.old, path)
    if not files:
        return dict(status="NO_EXISTING_PROVIDER")
    found = discover(
        Snapshot(files), verifier.cfg["sources"], set(verifier.cfg["focus"])
    )
    if supplemental:
        from .audit_environment import related

        extra = related(
            Snapshot(files),
            verifier.cfg["sources"],
            set(verifier.cfg["focus"] + verifier.cfg["control"]),
        )
        found = sorted(set(found).union(*extra.values()))
    if not found:
        return dict(status="NO_TESTS")
    v = copy.copy(verifier)
    v.cfg = dict(verifier.cfg, legacy=found)
    root = v.root / "history/regression"
    root.mkdir()
    old = root / "old"
    old.mkdir()
    baseline = v.suite(old, "legacy", v.libs)
    evidence = dict(
        status="INCOMPLETE", tests=[p.name for p in found], baseline=baseline
    )
    if baseline["status"] == "COMPLETE":
        d = root / "new"
        d.mkdir()
        libs = [v.root / "candidate/overlay.jar", *v.libs]
        result = v.suite(d, "legacy", libs, old / "legacy-classes")
        evidence["candidate"] = result
        if result["status"] == "COMPLETE":
            a, b = suite(old, "legacy"), suite(d, "legacy")
            evidence["status"] = "MATCH" if a == b else "REVIEW"
            evidence["changes"] = sorted(
                k for k in a.keys() | b.keys() if a.get(k) != b.get(k)
            )
    save(root / "result.json", evidence)
    return evidence
