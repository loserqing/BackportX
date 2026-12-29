"""One production-only scope revision from a completed historical assessment."""

import copy
import re

from .migration import checker, finish, header
from .model import Snapshot, name, require, txt, walk
from .port import apply_edits, declarations
from .repair_scope import resolve_scope
from .projection import children, guard, sig
from .semantics import params
from .verify import save


def route(report):
    gate = report["historical_acceptance"]
    gaps = set(gate["blockers"])
    if report["accepted"]:
        return "ACCEPTED"
    if report.get("contract_decision", {}).get("action") == "REVIEW_CONTRACT":
        return "REVIEW_CONFLICT"
    if gate["conflicts"] or any(
        x.endswith(("_unstable", "_identity_drift", "_skipped")) for x in gaps
    ):
        return "REVIEW_CONFLICT"
    if "legacy_unavailable" in gaps or "legacy_not_green" in gaps:
        return "REBUILD_BASELINE"
    if gate["status"] == "REVIEW_EXISTING_FAILURES":
        return "REVIEW_EXISTING_FAILURES"
    if "prerequisite_review" in gaps and any(
        "visibility" in i for i in report.get("history", {}).get("providers", [])
    ):
        return "LOCALIZE_ACCESS"
    if (
        report["status"] == "FOCUS_FAILED"
        and gate["comparison"]["pending"]
        and report.get("precision", {}).get("pending")
        and "control_changed" not in gaps
        and report.get("paired", {}).get("status") == "MATCH"
        and report["contract"]["kind"] == "REPAIR"
    ):
        return "EXPAND_CHECKS"
    if gate["unsupported"]:
        return "REVIEW_COVERAGE"
    return "REVIEW_EVIDENCE"


def bridge(old, candidate, providers):
    """Use private forwarding in a new nested subclass instead of changing an old API."""
    changes = [p for p in providers if "visibility" in p]
    require(len(changes) == 1, "ambiguous visibility scope")
    item = changes[0]
    path, consumer, symbol = item["path"], item["consumer"], item["visibility"]
    require(
        path != consumer and sum(p["path"] == path for p in providers) == 1,
        "shared visibility provider",
    )
    key = item["owner"] + "#" + symbol + "()"
    method = old.members[key]
    require(
        old.sources[path].encode()[: method.node.start_byte]
        + txt(method.node).replace("protected ", "public ", 1).encode()
        + old.sources[path].encode()[method.node.end_byte :]
        == candidate.sources[path].encode(),
        "non-visibility edits in old provider",
    )
    decl = method.header()
    require(
        re.fullmatch(
            r"protected\s+[\w.$]+\s+"
            + re.escape(symbol)
            + r"\(\)(?:\s+throws\s+[\w.$, ]+)?",
            decl,
        ),
        "unsupported protected method",
    )
    require(not decl.startswith("protected void "), "no forwarded value")
    owners = [
        p["owner"]
        for p in providers
        if p["path"] == consumer and "$" in p["owner"] and p["owner"] not in old.classes
    ]
    require(len(owners) == 1, "no unique new nested receiver")
    owner = owners[0]
    _, node, body = declarations(candidate)[owner]
    parent = txt(node.child_by_field_name("superclass")).split("<")[0].split()
    require(
        parent and parent[-1] == item["owner"].split(".")[-1], "unexpected superclass"
    )
    alias = "backport" + symbol[0].upper() + symbol[1:]
    require(
        not any(alias in s for s in candidate.sources.values()), "forwarder collision"
    )
    edits = []
    for m in candidate.members.values():
        if (
            m.path != consumer
            or m.owner != owner.rsplit("$", 1)[0]
            or m.kind != "method"
            or not m.body
        ):
            continue
        args = m.node.child_by_field_name("parameters")
        receivers = {
            name(p)
            for p in args.named_children
            if txt(p.child_by_field_name("type")).split("<")[0] == owner.split("$")[-1]
        }
        for call in walk(m.body):
            if (
                call.type == "method_invocation"
                and name(call) == symbol
                and txt(call.child_by_field_name("object")) in receivers
                and not children(call.child_by_field_name("arguments"))
            ):
                n = call.child_by_field_name("name")
                edits.append((consumer, n.start_byte, n.end_byte, alias))
    require(len(edits) == 1, "expected a single protected call")
    pos = body.end_byte - 1
    prefix = candidate.sources[consumer].encode()[:pos].rsplit(b"\n", 1)[-1]
    start = pos - len(prefix) if not prefix.strip() else pos
    indent = " " * node.start_point.column
    local = decl.replace("protected ", "private ", 1).replace(
        symbol + "()", alias + "()"
    )
    edits.append(
        (
            consumer,
            start,
            pos,
            "\n"
            + indent
            + "    "
            + local
            + " {\n"
            + indent
            + "        return this."
            + symbol
            + "();\n"
            + indent
            + "    }\n"
            + indent,
        )
    )
    revised = apply_edits(candidate, edits)
    return path, Snapshot({p: s for p, s in revised.sources.items() if p != path})


def checks(pre, post, candidate, key):
    """Only insert anchored upstream guards and exact JDK validation wrappers."""
    a, b, c = [s.members[key] for s in (pre, post, candidate)]
    require(
        all(m.body for m in (a, b, c))
        and params(a) == params(b) == params(c)
        and header(b) == header(c),
        "unaligned method",
    )
    after, now = children(b.body), children(c.body)
    anchors = [sig(n) for n in now]
    edits = []
    for i, n in enumerate(after):
        if not i or not guard(n) or sig(n) in anchors:
            continue
        left = sig(after[i - 1])
        if anchors.count(left) != 1 or sum(sig(x) == left for x in after) != 1:
            continue
        pos = now[anchors.index(left)].end_byte
        edits.append((c.path, pos, pos, "\n" + " " * n.start_point.column + txt(n)))

    def initializers(member):
        found = {}
        for n in walk(member.body):
            if n.type == "variable_declarator":
                found.setdefault(name(n), []).append(n.child_by_field_name("value"))
        return found

    before, up, local = map(initializers, (a, b, c))
    for dest in sorted(up.keys() & local.keys() & before.keys()):
        if any(len(group[dest]) != 1 for group in (before, up, local)):
            continue
        x, y, z = before[dest][0], up[dest][0], local[dest][0]
        if not (
            x
            and y
            and z
            and sig(x) == sig(y)
            and y.type == "method_invocation"
            and name(y) == "requireNonNull"
        ):
            continue
        if txt(y.child_by_field_name("object")) != "Objects" or not all(
            "import java.util.Objects;" in s.files[m.path]["imports"]
            for s, m in ((post, b), (candidate, c))
        ):
            continue
        args = children(y.child_by_field_name("arguments"))
        if (
            args
            and sig(args[0]) == sig(z)
            and all(n.type == "string_literal" for n in args[1:])
        ):
            edits.append((c.path, z.start_byte, z.end_byte, txt(y)))
    require(0 < len(edits) <= 4, "no bounded validation delta")
    return apply_edits(candidate, edits)


def regenerate(
    action,
    v,
    history,
    pre,
    post,
    old,
    candidate,
    contract,
    proposal=None,
    *,
    downstream=False,
):
    h = copy.copy(history) if history else None
    root = v.root / "history"
    root.mkdir()
    original = dict(old.sources)
    record = dict(providers=[], trials=[])
    if h:
        record.update(base=h.base, target=h.old)
        h.record = record
    compile_step = checker(v, root, record)
    if action == "LOCALIZE_ACCESS":
        require(history, "no pinned history")
        providers = history.record["providers"]
        removed, updated = bridge(old, candidate, providers)
        del original[removed]
        record["providers"] = copy.deepcopy(
            [i for i in providers if i["path"] != removed]
        )
        record["restored"] = [removed]
    elif (
        downstream
        and action == "EXPAND_CHECKS"
        and proposal is None
        and not (history and history.record["providers"])
        and all(
            k in post.members
            and k in candidate.members
            and sig(post.members[k].node) == sig(candidate.members[k].node)
            for k in contract["existing"]
        )
    ):
        from .downstream import transfer

        updated = transfer(v, pre, post, old, candidate, contract["existing"])
    elif isinstance(proposal, dict):
        from .proposal import replace

        require(
            action == "EXPAND_CHECKS"
            and proposal
            and proposal.keys() <= set(contract["existing"])
            and not (history and history.record.get("providers")),
            "unverified semantic scope",
        )
        updated = candidate
        for key, body in sorted(proposal.items()):
            if isinstance(body, str) and txt(updated.members[key].body) == body.strip():
                continue
            updated = replace(pre, post, old, updated, key, body)
    else:
        require(
            action == "EXPAND_CHECKS"
            and len(contract["existing"]) == 1
            and not (history and history.record["providers"]),
            "ambiguous behavior scope",
        )
        if proposal is None:
            updated = checks(pre, post, candidate, contract["existing"][0])
        else:
            from .proposal import replace

            updated = replace(
                pre, post, old, candidate, contract["existing"][0], proposal
            )
    require(updated.id != candidate.id, "duplicate revision")
    sources = dict(updated.sources)
    trial = compile_step("projection", sources)
    if not trial["compiled"]:
        require(action == "EXPAND_CHECKS" and h, "projection needs pinned history")
        resolve_scope(v, h, updated, trial, sources, original, record, compile_step)
    if record["providers"]:
        base, revision = finish(root, record, sources, original, post, compile_step)
    else:
        base, revision = Snapshot(original), updated
    return base, revision, h


def summary(report):
    gate = report["historical_acceptance"]
    return dict(
        candidate=report["candidate"],
        **({"conditions": report["conditions"]} if "conditions" in report else {}),
        **(
            {
                "audit": {
                    k: report["historical_audit"][k]
                    for k in ("status", "blockers", "regressions")
                }
            }
            if "historical_audit" in report
            else {}
        ),
        isolated_tests=report.get("intent", {}).get("results", {}),
        legacy=report.get("legacy", {}).get("counts", {}),
        provider_tests=report.get("provider_tests", {}),
        frozen_sha256=gate["frozen_sha256"],
        accepted=report["accepted"],
        status=report["status"],
        gate=gate["status"],
        blockers=gate["blockers"],
        conflicts=gate["conflicts"],
        pending=gate["comparison"]["pending"],
        fixed=report.get("precision", {}).get("fixed", []),
        providers=[p["path"] for p in report.get("history", {}).get("providers", [])],
    )


def retry(
    report,
    verifier,
    history,
    pre,
    post,
    target,
    candidate,
    info,
    verify,
    planner=None,
    *,
    feedback=False,
    offline_feedback=False,
    strategies=False,
    agent_owns_behavior=False,
):
    import shutil
    import subprocess
    from .port import package_owner
    from .verify import sha

    action = route(report)
    trace = dict(action=action, initial=summary(report), selected="initial", attempts=1)
    if (
        not report["accepted"]
        and getattr(verifier, "local_drafts", None)
        and report.get("lifecycle", {}).get("planner") == "local"
    ):
        from .composition import attempt

        return attempt(
            verifier, history, target, candidate, info, report, verify, trace
        )
    if planner:
        trace["planner"] = dict(model=planner.model, calls=0, status="NOT_ROUTED")
    if agent_owns_behavior and action == "EXPAND_CHECKS":
        trace["delegate"] = "semantic"
        return report, trace
    if action not in ("LOCALIZE_ACCESS", "EXPAND_CHECKS"):
        return report, trace
    v = copy.copy(verifier)
    v.root = verifier.root.parent / "revision"
    v.root.mkdir()
    (v.root / "acceptance").mkdir()
    shutil.copyfile(
        verifier.root / "acceptance/frozen.json", v.root / "acceptance/frozen.json"
    )
    proposal = None
    if planner and action == "EXPAND_CHECKS":
        if history and history.record.get("providers"):
            trace.update(stop="UNSUPPORTED_SCOPE", reason="ambiguous behavior scope")
            return report, trace
        from .proposal import propose

        record = trace["planner"]
        try:
            proposal = propose(
                planner,
                report,
                pre,
                post,
                target,
                candidate,
                record,
            )
            record.update(status="PROPOSED")
        except (ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            record.update(
                status="ABSTAINED" if record.get("action") == "stop" else "UNAVAILABLE"
            )
            trace.update(stop="NO_PROPOSAL", reason=str(exc)[:220])
            return report, trace
        finally:
            record.update(calls=planner.calls, receipts=list(planner.receipts))
    try:
        base, revised, h = regenerate(
            action,
            v,
            history,
            pre,
            post,
            target,
            candidate,
            report["contract"],
            proposal,
            downstream=offline_feedback,
        )
    except (ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        if proposal is not None:
            trace["planner"]["status"] = "REJECTED_PROPOSAL"
        trace.update(stop="UNSUPPORTED_SCOPE", reason=str(exc)[:220])
        return report, trace
    require(revised.id != candidate.id, "duplicate revision")
    v.history_additions = [
        package_owner(p, revised.sources[p])
        for p in sorted(revised.sources.keys() - base.sources.keys())
    ]
    v.legacy_bindings = v.bind("revision-target-javac", base)
    metadata = dict(info, revision=dict(action=action, source=candidate.id))
    if h:
        metadata.update(history=h.record, prerequisite_edges=h.record["providers"])
    save(v.root / "contract.json", report["contract"])
    result = verify(v.root, v, h, base, revised, metadata)
    require(
        result["historical_acceptance"]["frozen_sha256"]
        == report["historical_acceptance"]["frozen_sha256"]
        and sha(verifier.root / "candidate/overlay.jar") == report["artifact"],
        "repair comparison drift",
    )
    trace.update(attempts=2, revision=summary(result))
    if proposal is not None:
        trace["planner"]["status"] = "VERIFIED_ATTEMPT"
    original = set(trace["initial"]["providers"])
    final = set(trace["revision"]["providers"])
    trace["scope"] = dict(
        added=sorted(final - original),
        removed=sorted(original - final),
        companions=[
            c
            for p in result.get("history", {}).get("providers", [])
            for c in p.get("companions", [])
        ],
    )
    previous = report.get("provider_tests", {})
    current = result.get("provider_tests", {})
    if not set(previous.get("tests", [])).issubset(current.get("tests", [])):
        trace["stop"] = "PROVIDER_SCOPE_LOST"
        return report, trace
    if result["accepted"] and result["historical_acceptance"]["accepted"]:
        trace["selected"] = "revision"
        return result, trace
    if strategies and planner:
        from .strategies import search

        return search(
            planner, result, v, h, base, revised, post, metadata, verify, trace
        ) or (report, trace)
    if (feedback and planner) or (offline_feedback and planner is None):
        from .feedback import retry as refine

        final = refine(
            planner, result, v, h, base, revised, post, metadata, verify, trace
        )
        if final is not None:
            trace["selected"] = "feedback"
            return final, trace
        if trace["attempts"] > 2:
            trace["stop"] = "FEEDBACK_NOT_ACCEPTED"
            return report, trace
    trace["stop"] = "REVISION_NOT_ACCEPTED"
    return report, trace
