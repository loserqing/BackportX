"""One formal repair attempt from a bounded production draft and frozen test helpers."""

from collections import Counter
from copy import copy, deepcopy
from shutil import copyfile

from . import fixture_methods, migration
from .behavior import repeated
from .fixture_recovery import independent
from .historical_audit import ERRORS, bytecode
from .model import require, Snapshot
from .port import diff, package_owner
from .precision import suite
from .verify import load, save, sha, typename


def choose(lifecycle):
    require(
        lifecycle.get("status") == "REPLAYED_FOR_REVIEW",
        "incomplete production proposal",
    )
    feedback = lifecycle.get("feedback", {})
    if feedback.get("status") in {
        "CONFLICT_RESOLVED_FOR_REVIEW",
        "HISTORICAL_NULL_CONFLICT",
    }:
        require(
            not feedback.get("remaining") and feedback.get("source_id"),
            "unresolved revision",
        )
        return feedback
    require(
        feedback.get("status") == "NO_OBSERVED_CONFLICT", "incomplete client evidence"
    )
    return lifecycle


def fixtures(v, history):
    """Commit to the pre-candidate helper projections without modifying the baseline."""
    require(sha(v.fixture_manifest) == v.fixture_stamp, "fixture freeze drift")
    frozen = load(v.fixture_manifest)["suites"]
    roots = [
        r[: -len("main/java/")] + "test/java/"
        for r in history.roots
        if r.endswith("src/main/java/")
    ]
    require(len(roots) == 1, "ambiguous test root")
    old, new, memberships = {}, {}, {}
    v.native_helpers = deepcopy(v.native_helpers)
    for label in ("control", "focus"):
        files = tuple(v.cfg[label])
        plans = v.diagnostic_helpers.get(label)
        if not plans:
            continue
        overlay, plan = plans
        inputs, prior, after, _ = plan
        recorded = frozen[label]["methods"]
        require(
            prior.id == recorded["original"]
            and inputs
            == {typename(p).replace(".", "/") + ".java": p.read_text() for p in files},
            "test input drift",
        )
        staged = v.native_helpers.setdefault(files, {})
        for f in fixture_methods.locked_files(overlay):
            relative = f.relative_to(v.fixture_manifest.parent / label)
            require(
                recorded["overlay"][relative.as_posix()] == sha(f), "helper not frozen"
            )
            rel = relative.relative_to("overlay").as_posix()
            path = roots[0] + rel
            require(
                history.read(history.old, path) == prior.sources[rel]
                and f.read_text() == after.sources[rel],
                "historical helper mismatch",
            )
            old[path] = prior.sources[rel]
            staged[f] = overlay[f]
        for f in fixture_methods.locked_files(staged):
            path = roots[0] + typename(f).replace(".", "/") + ".java"
            require(path not in {roots[0] + p for p in inputs}, "test replacement")
            if path not in old:
                require(
                    path not in history.paths[history.old]
                    and history.read(history.base, path) == f.read_text(),
                    "unverified helper addition",
                )
            require(
                new.setdefault(path, f.read_text()) == f.read_text(),
                "inconsistent helper versions",
            )
        memberships[label] = recorded["members"]
    require(new and memberships, "no frozen helper dependency")
    patch = v.root / "test-support.patch"
    patch.write_bytes(diff(old, new).encode())
    return dict(files=sorted(new), members=memberships, sha256=sha(patch))


def rebuild(v, h, base, draft, parent):
    """Recompile providers from source. A test-only dependency cannot earn FILE_MINIMAL."""
    root = v.root / "history"
    root.mkdir()
    providers = deepcopy(h.record["providers"])
    for path in sorted(draft.sources.keys() - parent.sources.keys()):
        require(
            path in base.sources and history_source(h, path) == base.sources[path],
            "extra source not in old checkout",
        )
        providers.append(
            dict(
                path=path,
                owner=package_owner(path, base.sources[path]),
                commit=h.base,
                role="test_dependency",
            )
        )
    h.record = dict(base=h.base, target=h.old, providers=providers, trials=[])
    check = migration.checker(v, root, h.record)
    sources = draft.sources
    independent_sources = {p["path"]: sources[p["path"]] for p in providers}
    require(
        len(independent_sources) == len(providers) and independent_sources,
        "missing provider",
    )
    require(
        check("providers", independent_sources)["compiled"], "independent build failed"
    )
    for i, p in enumerate(providers):
        path = p["path"]
        trial = check(
            "without-" + str(i), {k: s for k, s in sources.items() if k != path}
        )
        p["withdrawal"] = trial["label"]
        p["required"] = not p.get("role") and migration.withdrawal_matches(p, trial)
    h.record["status"] = (
        "FILE_MINIMAL" if all(p["required"] for p in providers) else "COMPOSED_REVIEW"
    )
    save(root / "plan.json", h.record)


def history_source(h, path):
    require(path in h.paths[h.old], "missing pinned source")
    return h.read(h.old, path)


def replay(v, result):
    """Supplement missing native control runs without substituting them for original tests."""
    root = v.root / "independent"
    root.mkdir()
    jar = v.root / "candidate/overlay.jar"
    libs = [jar, *v.libs]
    observed = {}
    for label in ("control", "focus"):
        folder = v.root / "candidate"
        if label == "control":
            folder = root / "fresh"
            folder.mkdir()
            outcome = v.suite(folder, label, libs)
        else:
            outcome = result["focus"]
        observed[label] = row = dict(status=outcome["status"])
        if outcome["status"] != "COMPLETE":
            continue
        classes = folder / (label + "-classes")
        independent(classes, libs)
        lock = bytecode(classes)
        cases = suite(folder, label)
        sample = v.fixture_runs.get(label)
        expected = sample[2] if sample else None
        require(
            expected
            and cases.keys() == expected.keys()
            and all(
                r[0] == expected[k][0]
                and (r[1] == "SKIP") == (expected[k][1] == "SKIP")
                for k, r in cases.items()
            ),
            "test identity or skip drift",
        )
        require(
            cases == repeated(v, root / label, label, libs, classes)
            and bytecode(classes) == lock,
            "independent replay drift",
        )
        if label in v.diagnostic_helpers:
            helper, plan = v.diagnostic_helpers[label]
            fixture_methods.locked_files(helper)
            d = root / label / "bindings"
            d.mkdir()
            w = copy(v)
            extra = v.baseline.parent / "fixture-probe" / label / "helpers"
            w.cfg = dict(
                v.cfg, sources=[*v.cfg["sources"], *([extra] if extra.is_dir() else [])]
            )
            fixture_methods.validate(w, d, plan, libs)
        row.update(stable=True, counts=dict(Counter(x[1] for x in cases.values())))
    save(root / "report.json", observed)
    return observed


def blockers(source, report, observed):
    life = source["lifecycle"]
    reasons = {k for k, items in life["scope"].items() if items}
    if life["feedback"]["status"] == "HISTORICAL_NULL_CONFLICT":
        reasons.add("historical_null_conflict")
    if not report.get("accepted") or not report["historical_acceptance"]["accepted"]:
        reasons.add("strict_gate")
    if (
        report["historical_audit"]["status"] != "MATCH"
        or report["historical_audit"]["blockers"]
    ):
        reasons.add("audit")
    if report.get("overloads", {}).get("status") != "STABLE":
        reasons.add("bindings")
    providers = report.get("provider_tests", {})
    for side in ("baseline", "candidate"):
        counts = providers.get(side, {}).get("counts", {})
        if not counts.get("PASS") or set(counts) != {"PASS"}:
            reasons.add("provider_not_green")
    if providers.get("status") != "MATCH" or not set(
        source["provider_tests"]["tests"]
    ) <= set(providers["tests"]):
        reasons.add("provider_regression_or_missing")
    for label in ("control", "focus"):
        row = observed.get(label, {})
        if not row.get("stable") or set(row["counts"]) != {"PASS"}:
            reasons.add(label + "_incomplete")
    return sorted(reasons)


def attempt(parent, history, target, candidate, info, source, verify, trace):
    """One distinct child. No recursion, model retry or fallback to a diagnostic pass."""
    from .rescope import summary

    trace.update(action="COMPOSE", stop="COMPOSITION_BLOCKED")
    log = trace["composition"] = dict(parent=candidate.id, accepted=False)
    v = copy(parent)
    v.root = parent.root.parent / "composed"
    v.root.mkdir()
    v.composed = True
    h = copy(history)
    result = None
    try:
        proposal = choose(source["lifecycle"])
        base, draft = parent.local_drafts[proposal["source_id"]]
        require(
            draft.id == proposal["source_id"] == Snapshot(draft.sources).id
            and draft.id != candidate.id
            and candidate.sources.keys() <= draft.sources.keys()
            and all(base.sources[k] == body for k, body in target.sources.items()),
            "duplicate or drifting composition",
        )
        log["candidate"] = draft.id
        (v.root / "acceptance").mkdir()
        copyfile(
            parent.root / "acceptance/frozen.json", v.root / "acceptance/frozen.json"
        )
        save(v.root / "contract.json", source["contract"])
        support = log["support"] = fixtures(v, h)
        rebuild(v, h, base, draft, candidate)
        v.legacy_bindings = v.bind("target-javac", base)
        v.history_additions = [
            package_owner(k, draft.sources[k])
            for k in sorted(draft.sources.keys() - base.sources.keys())
        ]
        metadata = dict(
            info,
            history=h.record,
            prerequisite_edges=h.record["providers"],
            candidate=draft.id,
            composition=dict(parent=candidate.id, support=support),
        )
        trace["attempts"] += 1
        result = verify(v.root, v, h, base, draft, metadata)
        require(
            result["candidate"] == draft.id
            and result["contract"] == source["contract"]
            and result["historical_acceptance"]["frozen_sha256"]
            == source["historical_acceptance"]["frozen_sha256"],
            "composition evidence drift",
        )
        observed = log["suites"] = replay(v, result) if result.get("compiled") else {}
        reasons = log["blockers"] = blockers(source, result, observed)
        require(
            sha(v.root / "test-support.patch") == support["sha256"]
            and (
                not result.get("compiled")
                or sha(v.root / "candidate/overlay.jar") == result["artifact"]
            ),
            "composition artifact drift",
        )
        if reasons:
            if result["accepted"]:
                result.update(
                    status="COMPOSITION_REVIEW",
                    accepted=False,
                    next_step="REVIEW_EVIDENCE",
                )
            trace["stop"] = (
                "REVIEW_CONTRACT"
                if "historical_null_conflict" in reasons
                else "REVIEW_EVIDENCE"
            )
        else:
            trace.update(selected="composed", stop="ACCEPTED")
            log["accepted"] = True
        trace["revision"] = summary(result)
        result["composition"] = log
        save(v.root / "report.json", result)
    except ERRORS as exc:
        log.update(reason=str(exc)[:240], accepted=False)
        trace.update(selected="initial", stop="COMPOSITION_BLOCKED")
        if result:
            result.update(
                accepted=False,
                status="COMPOSITION_REVIEW",
                composition=log,
                next_step="REVIEW_EVIDENCE",
            )
            save(v.root / "report.json", result)
    require(
        parent.fingerprint() == parent.lock
        and sha(parent.root / "candidate/overlay.jar") == source["artifact"]
        and all(sha(p) == s for p, s in parent.test_lock.items()),
        "parent input drift",
    )
    save(v.root / "composition.json", log)
    return (result if log["accepted"] else source), trace
