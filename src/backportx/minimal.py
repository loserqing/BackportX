"""One immutable method-level reduction, separate from the submitted verdict."""

from copy import copy, deepcopy
from dataclasses import replace

from . import external
from .java_attribution import probe
from .model import changed, require, tokens, txt
from .port import apply_edits, diff
from .precision import rollback_suite, suite
from .verify import load, save, sha


def partition(report):
    """Only a pure gap in method evidence can start an extraction."""
    gate = report.get("historical_acceptance", {})
    audit = report.get("historical_audit", {})
    proof = report.get("precision", {})
    contract = report.get("contract", {})
    require(
        report.get("status") == "HISTORICAL_REVIEW"
        and report.get("accepted") is False
        and contract.get("kind") == "REPAIR"
        and not contract.get("expected")
        and gate.get("blockers") == ["change_not_proven"]
        and not gate.get("conflicts")
        and gate.get("original", {}).get("accepted") is True
        and audit.get("status") == "MATCH"
        and not audit.get("blockers")
        and not audit.get("regressions")
        and proof.get("rollback_evidence", {}).get("status") == "EXACT"
        and proof.get("rollback") is True
        and proof.get("fixed"),
        "requires a stable repair blocked only by method evidence",
    )
    roles = report["attribution"]["members"]
    keep = {k for k, v in roles.items() if v["role"] == "FIX_WITNESS"}
    drop = {k for k, v in roles.items() if v["role"] == "INCIDENTAL_TO_OBSERVED_FIX"}
    require(
        keep
        and drop
        and keep | drop == set(roles) == set(contract["existing"])
        and gate["unsupported"] == {k: "EXECUTED_NO_DIFFERENCE" for k in drop},
        "unresolved or interacting changes",
    )
    fixed = set()
    for k in keep:
        replay = gate["body_replay"][k]
        require(
            replay["status"] == "CONFIRMED" and replay["matched"],
            "missing method witness",
        )
        fixed.update(replay["matched"])
    require(fixed == set(proof["fixed"]), "incomplete assertion attribution")
    for k in drop:
        row = roles[k]
        a, b, only, without = row["observations"]
        require(
            row["kind"] == "method"
            and len(set(row["sources"])) == 4
            and a == only
            and b == without
            and a != b,
            "inconclusive counterfactual",
        )
    return sorted(keep), sorted(drop)


def project(base, edited, keep, drop):
    """Start from the original. Copy bodies only. No additional imports or helpers."""
    keys = keep + drop
    require(
        len(base.files) == len(edited.files) == 1
        and base.files.keys() == edited.files.keys()
        and changed(base, edited) == {k: "modified" for k in keys},
        "requires aligned changes to existing methods in one file",
    )
    edits = []
    for k in keys:
        a, b = base.members[k], edited.members[k]
        require(
            a.node.type == b.node.type == "method_declaration"
            and a.body
            and b.body
            and a.path == b.path
            and a.header() == b.header()
            and txt(a.body) != txt(b.body),
            "non-body change",
        )
        edits.append((a.path, a.body.start_byte, a.body.end_byte, txt(b.body)))
    reconstructed = apply_edits(base, edits)
    path = next(iter(base.files))

    def shell(s):
        return [
            tuple(tokens(n))
            for n in s.files[path]["root"].named_children
            if n.type != "import_declaration"
        ]

    require(
        shell(reconstructed) == shell(edited)
        and set(edited.files[path]["imports"]) <= set(base.files[path]["imports"]),
        "unaccounted source or import changes",
    )
    projected = apply_edits(base, edits[: len(keep)])
    require(
        changed(base, projected) == {k: "modified" for k in keep}, "projection drift"
    )
    return projected


def comparable(parent, child):
    frozen = [load(p / "acceptance/frozen.json") for p in (parent, child)]
    for key in ("target", "coverage_manifest", "plan", "suites", "version"):
        require(frozen[0][key] == frozen[1][key], "frozen input drift: " + key)
    for stage in ("baseline", "candidate"):
        for label in ("control", "focus", "legacy"):

            def read(p):
                return (
                    rollback_suite(p / stage)
                    if label == "focus"
                    else suite(p / stage, label)
                )

            require(
                read(parent) == read(child),
                "test evidence drift: " + stage + "/" + label,
            )


def attempt(submission, directory, before, after, target, patch):
    """Fresh adapter, compiler, fixtures, test JVMs and native build, with no retries."""
    args = deepcopy(submission.options)
    args.extract_minimal = False
    args.out = directory
    args.revisions = None
    directory.mkdir()
    for name, source in (("before", before), ("after", after), ("target", target)):
        path = directory / (name + ".json")
        save(path, source.sources)
        setattr(args, name, path)
    child = replace(submission, options=args, submitted=patch)
    result = external.evaluate(child, directory, "java")
    save(directory / "report.json", result)
    return result


def extract(submission, output, verifier, report, pre, post, target, candidate):
    try:
        keep, drop = partition(report)
        reduced = project(target, candidate, keep, drop)
        upstream = project(pre, post, keep, drop)
    except (ValueError, KeyError, TypeError) as exc:
        return dict(status="INELIGIBLE", accepted=False, reason=str(exc)[:240])
    root = output / "minimal"
    root.mkdir()
    index = root / "result.json"
    patch = diff(target.sources, reduced.sources).encode()
    file = root / "candidate.patch"
    file.write_bytes(patch)
    plan = dict(
        parent_patch=submission.patch_sha256,
        parent_candidate=candidate.id,
        patch_sha256=sha(file),
        candidate=reduced.id,
        target=target.id,
        upstream=[pre.id, post.id],
        projected_upstream=upstream.id,
        retained=keep,
        omitted=drop,
        fixed=report["precision"]["fixed"],
    )
    save(root / "plan.json", plan)
    outcome = dict(
        status="REVIEW",
        accepted=False,
        release=False,
        report=str(index),
        patch=str(file),
        patch_sha256=plan["patch_sha256"],
    )
    try:
        require(report["contract"]["upstream"] == plan["upstream"], "upstream drift")
        full = attempt(submission, root / "full", pre, post, target, patch)
        outcome["full_verdict"] = full["status"]
        require(
            full["contract"] == report["contract"] and full["candidate"] == reduced.id,
            "full contract or candidate drift",
        )
        comparable(verifier.root, root / "full/initial")
        require(full["precision"]["fixed"] == plan["fixed"], "target drift")
        if full["accepted"]:
            outcome.update(status="FULL_VERIFIED", accepted=True)
        else:
            gate = full["historical_acceptance"]
            require(
                full["status"] == "HISTORICAL_REVIEW"
                and gate["blockers"] == ["change_not_proven"]
                and not gate["conflicts"]
                and set(gate["unsupported"]) == set(drop)
                and full["historical_audit"]["status"] == "MATCH"
                and full["precision"]["rollback"] is True,
                "independent full verification has other blockers",
            )
            # A separate diagnostic contract never satisfies the original contract.
            runner = copy(verifier)
            runner.observations = {}
            rows, _ = probe(runner, root, upstream)
            require(
                rows == rollback_suite(verifier.root / "candidate"),
                "upstream projection differs",
            )
            scoped = attempt(submission, root / "scoped", pre, upstream, target, patch)
            outcome["scoped_verdict"] = scoped["status"]
            require(
                scoped["candidate"] == reduced.id
                and scoped["precision"]["fixed"] == plan["fixed"]
                and scoped["contract"]["existing"] == keep
                and scoped["contract"]["upstream"] == [pre.id, upstream.id],
                "projected contract drift",
            )
            comparable(verifier.root, root / "scoped/initial")
            if scoped["accepted"]:
                outcome["status"] = "SCOPED_EVIDENCE_ONLY"
        require(
            file.read_bytes() == patch and load(root / "plan.json") == plan,
            "minimal inputs changed",
        )
    except (ValueError, OSError, KeyError, TypeError) as exc:
        outcome.update(status="REVIEW", accepted=False, reason=str(exc)[:240])
    save(index, outcome)
    return outcome
