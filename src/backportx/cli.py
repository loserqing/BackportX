"""BackportX command-line interface."""

import argparse
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError
import json
import shutil
import subprocess
import sys
from pathlib import Path

from . import external, onboarding
from .summary import emit, show
from .assistant import DeepSeek
from .precision import next_step
from .contracts import SUCCESS, classify
from .model import Snapshot, read_sources, require, changed
from .lineage import describe
from .port import align, diff, generate
from .history import source_map
from .toolchain import japicmp_path, JAPICMP_SHA, digest, resolve_maven
from .verify import command
from .verify import preflight, Verifier, jdk, load, save, settings


def catalog(items):
    result = []
    for index, (pre, post) in enumerate(items, 1):
        a, b = read_sources(pre), read_sources(post)
        paths = {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}
        require(
            paths and paths <= a.keys() & b.keys(),
            "prerequisites must edit existing Java files",
        )
        result.append(
            (
                str(index),
                Snapshot({p: a[p] for p in paths}),
                Snapshot({p: b[p] for p in paths}),
            )
        )
    return result


def evaluate_attempt(
    args,
    out,
    verifier,
    history,
    target,
    candidate,
    info,
    contract,
    assistant,
    baseline,
    readiness,
    acceptance_lock,
    evidence=None,
):
    from . import acceptance

    patch = diff(target.sources, candidate.sources)
    require(patch, "empty diff")
    (out / "candidate.patch").write_bytes(patch.encode())
    save(out / "plan.json", info)
    save(
        out / "dependencies.json",
        {
            key: info[key]
            for key in (
                "api_gaps",
                "api_mapping",
                "prerequisite_edges",
                "inferred",
                "graph",
            )
        },
    )
    result = dict(
        status="REVIEW",
        contract=contract,
        accepted=False,
        candidate=candidate.id,
        release=False,
        model_receipts=assistant.receipts if assistant else [],
        model_calls=assistant.calls if assistant else 0,
    )
    if args.verify:
        result["baseline"] = baseline
        result["readiness"] = readiness
        result.update(
            verifier.evaluate(candidate, baseline, out / "candidate", target, contract)
        )
    migrated = history if history and history.record.get("status") else None
    if migrated:
        result["history"] = migrated.record
    if (history or args.isolate_targets) and result.get("compiled"):
        from .witness import measure, provider_tests

        if migrated:
            result["provider_tests"] = provider_tests(
                verifier, migrated, target, supplemental=args.historical_audit
            )
        result["intent"] = measure(
            verifier, history, result, target, candidate, args.target_coverage
        )
        require(
            verifier.fingerprint() == verifier.lock
            and digest(out / "candidate/overlay.jar") == result["artifact"]
            and all(digest(p) == h for p, h in verifier.test_lock.items()),
            "changed verification inputs",
        )
    if migrated and not args.historical_audit:
        if result["accepted"]:
            result.update(
                behavior=result["status"],
                status="PREREQUISITE_REVIEW",
                accepted=False,
            )
    retained = [
        *info.get("retained_paths", []),
        *(
            item
            for step in info.get("steps", [])
            for item in step.get("retained_paths", [])
        ),
    ]
    if retained:
        result["semantic_review"] = retained
        if result["accepted"]:
            result.update(
                behavior=result["status"], status="SEMANTIC_REVIEW", accepted=False
            )
    if args.evidence and result.get("compiled"):
        from .evidence import run_evidence

        try:
            result["evidence"] = run_evidence(
                verifier,
                out / "candidate",
                target,
                candidate,
                args.evidence.resolve(),
            )
        except (
            ValueError,
            OSError,
            KeyError,
            TypeError,
            ParseError,
            BadZipFile,
        ) as exc:
            result["evidence"] = dict(status="UNAVAILABLE", reason=str(exc)[:240])
        require(
            verifier.fingerprint() == verifier.lock
            and digest(out / "candidate/overlay.jar") == result["artifact"],
            "changed inputs after diagnostics",
        )
    if args.historical_acceptance:
        result["historical_acceptance"] = decision = acceptance.evaluate(
            verifier, result, acceptance_lock, args.target_coverage
        )
        if (
            not args.historical_audit
            and result["accepted"]
            and not decision["accepted"]
        ):
            result.update(status="HISTORICAL_REVIEW", accepted=False)
    if args.historical_audit:
        from .historical_audit import evaluate

        audit = evaluate(
            verifier, result, target, candidate, args.target_coverage, history
        )
        result["historical_audit"] = audit
        if (
            history
            and result.get("compiled")
            and not getattr(verifier, "composed", False)
        ):
            from . import fixture_recovery

            fixture_recovery.evaluate(verifier, result)
            from . import api_migration

            api_migration.evaluate(
                verifier, history, target, candidate, result, args.target_coverage
            )
            local = getattr(args, "offline_lifecycle", None)
            if local or getattr(args, "deepseek_lifecycle", None):
                from . import lifecycle

                lifecycle.evaluate(
                    verifier,
                    history,
                    target,
                    candidate,
                    result,
                    args.target_coverage,
                    (local or args.deepseek_lifecycle).resolve(),
                    None if local else args.model,
                    acceptance_lock,
                )
        if migrated:
            from .qualification import finalize

            decision = finalize(verifier, result, target, candidate, migrated)
            if result["accepted"] and "prerequisite_review" in decision["blockers"]:
                result.update(
                    behavior=result["status"],
                    status="PREREQUISITE_REVIEW",
                    accepted=False,
                )
        if result["accepted"] and not decision["accepted"]:
            result.update(status="HISTORICAL_REVIEW", accepted=False)
        if audit["blockers"] and result["accepted"]:
            result.update(status="HISTORICAL_AUDIT_REVIEW", accepted=False)
    if args.historical_audit:
        from .conditions import check

        check(verifier, target, candidate, result)
    if evidence:
        evidence.check(out, result)
    result["next_step"] = next_step(result)
    save(out / "report.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="backportx",
        description="Review Java backports without modifying a checkout.",
    )
    parser.add_argument("--version", action="version", version="%(prog)s 0.1.0a3.dev0")
    sub = parser.add_subparsers(dest="command", required=True)
    onboarding.commands(sub)
    external.commands(sub)
    view = sub.add_parser("show", help="summarize an existing output directory or report.json")
    view.add_argument("path", type=Path)
    resolver = sub.add_parser(
        "resolve", help="lock Maven runtime dependencies from explicit coordinates"
    )
    resolver.add_argument("coordinates", nargs="+", metavar="GROUP:ARTIFACT:VERSION")
    resolver.add_argument("--maven-home", required=True, type=Path)
    resolver.add_argument("--repository", required=True, type=Path)
    resolver.add_argument(
        "--online",
        action="store_true",
        help="allow Maven Central access for this command",
    )
    resolver.add_argument("--out", required=True, type=Path)
    port = sub.add_parser("port", help="generate a candidate and optionally verify it")
    port.add_argument("--summary", action="store_true", help="print a human summary instead of terminal JSON, preserving report.json and exit codes")
    for key in ["before", "after", "target", "out"]:
        port.add_argument("--" + key, required=True, type=Path)
    port.add_argument(
        "--prerequisite",
        nargs=2,
        action="append",
        default=[],
        type=Path,
        metavar=("BEFORE", "AFTER"),
    )
    port.add_argument(
        "--complete-evidence",
        action="store_true",
        help="Try additional trusted package tests, rollback and prerequisite trials on rejected repairs",
    )
    port.add_argument(
        "--behavior-history",
        nargs=3,
        metavar=("REPO", "UPSTREAM_BASE", "TARGET"),
        help="Pinned read-only Git interval for an isolated behavior migration",
    )
    port.add_argument(
        "--semantic-assessment",
        action="store_true",
        help="offline diagnostic replay on trusted before/after/legacy Java sources, requires --target-coverage",
    )
    port.add_argument(
        "--assess-only",
        action="store_true",
        help="freeze and assess the unchanged target only, with no model or candidate",
    )
    port.add_argument(
        "--history",
        type=Path,
        help="trusted local Git repository for automatic prerequisite discovery",
    )
    port.add_argument("--upstream-base", help="full commit ID of the before snapshot")
    port.add_argument("--target-rev", help="full commit ID of the old snapshot")
    port.add_argument(
        "--isolate-targets",
        action="store_true",
        help="run supplementary tests and per-method rollback diagnostics on a trusted classpath",
    )
    port.add_argument(
        "--target-coverage",
        type=Path,
        help="JaCoCo manifest for isolated target effectiveness, implies --isolate-targets",
    )
    model_mode = port.add_mutually_exclusive_group()
    model_mode.add_argument(
        "--gpt-agent",
        action="store_true",
        help="opt in to GPT via Codex CLI with full historical audit and repair",
    )
    port.add_argument(
        "--structured-feedback",
        action="store_true",
        help="include behavioral transitions (default for integrated DeepSeek)",
    )
    model_mode.add_argument(
        "--deepseek-agent",
        action="store_true",
        help="allow bounded production-source exploration and repeated local verification with aggregate feedback",
    )
    model_mode.add_argument(
        "--deepseek",
        action="store_true",
        help="send only conflicting declarations and selected type context to DeepSeek",
    )
    port.add_argument(
        "--deepseek-repair",
        action="store_true",
        help="one DeepSeek semantic proposal after initial historical verification, implies --repair",
    )
    port.add_argument(
        "--refactorings", type=Path, help="trusted RefactoringMiner runtime lock"
    )
    port.add_argument(
        "--evidence", type=Path, help="trusted JaCoCo and PIT tool manifest"
    )
    port.add_argument(
        "--agent-max-tokens",
        type=int,
        help="per-response cap from 1024 to 32768, default 6500, or 16384 with --thinking",
    )
    port.add_argument(
        "--thinking", action="store_true", help="opt in to high DeepSeek reasoning"
    )
    port.add_argument("--model", default="deepseek-v4-pro")
    port.add_argument(
        "--verify", type=Path, help="JSON test environment for a trusted project"
    )
    port.add_argument(
        "--trust-tests",
        action="store_true",
        help="allow local execution of trusted Java code, tests and fixtures",
    )
    port.add_argument(
        "--historical-acceptance",
        action="store_true",
        help="require additional reproducible historical evidence, implies --isolate-targets",
    )
    port.add_argument(
        "--repair",
        action="store_true",
        help="one offline, acceptance-driven production revision under the same historical gate",
    )
    port.add_argument(
        "--historical-audit",
        action="store_true",
        help="rebuild the local reference module and compare trusted historical suites, implies --historical-acceptance",
    )
    model_mode.add_argument(
        "--offline-feedback",
        action="store_true",
        help="with --repair, enable a bounded downstream producer transfer and at most one verified guard refinement without a model",
    )
    port.add_argument(
        "--deepseek-feedback",
        action="store_true",
        help="with --deepseek-repair, permit one extra proposal for a proven historical guard regression",
    )
    port.add_argument(
        "--deepseek-strategies",
        action="store_true",
        help="with --deepseek-repair, let DeepSeek compose up to three compiler-bounded alternatives and verify each independently",
    )
    port.add_argument(
        "--historical-platform",
        action="store_true",
        help="Diagnose failed legacy module rebuilds using the archived build JDK API and the original bytecode target. Review only.",
    )
    port.add_argument(
        "--build-deps",
        type=Path,
        metavar="MAVEN_LOCK",
        help="Optional trusted Maven lock for missing historical compile-only dependencies.",
    )
    port.add_argument(
        "--offline-lifecycle",
        type=Path,
        metavar="ASM_LOCK",
        help="Derive and independently replay bounded lifecycle variants locally. Includes callback traces and diagnostic test runtime checks. Requires --history. With --repair, independently verify one composed candidate.",
    )
    port.add_argument(
        "--deepseek-lifecycle",
        type=Path,
        metavar="ASM_LOCK",
        help="Send bounded production methods to DeepSeek for a review-only state migration. Requires --history and historical audit inputs.",
    )
    port.add_argument(
        "--deepseek-conflicts",
        action="store_true",
        help="With --deepseek-lifecycle: trace trusted classes, allow the existing classpath Byte Buddy agent on Mockito self-attach errors and send measured production differences for a bounded correction and at most one follow-up for a verified null regression.",
    )
    args = parser.parse_args(argv)
    submitted = args.command == "verify"
    if submitted:
        try:
            args = external.configure(args, port)
        except (OSError, ValueError, TypeError) as error:
            failed = dict(status="BLOCKED", reason=str(error)[:350], accepted=False)
            emit(failed, args, None, error=True)
            return 4
    if args.command == "show":
        return show(args.path)
    if args.command in ("init", "setup") or (
        args.command == "doctor" and (args.verify or args.target_coverage)
    ):
        return onboarding.run(args)
    if getattr(args, "historical_platform", False):
        args.historical_audit = True
    if getattr(args, "build_deps", None) and not getattr(
        args, "historical_platform", False
    ):
        parser.error("--build-deps requires --historical-platform")
    if getattr(args, "assess_only", False) or getattr(
        args, "semantic_assessment", False
    ):
        args.historical_acceptance = True
    if getattr(args, "gpt_agent", False):
        args.deepseek_agent = True
        args.repair = True
        if args.model == "deepseek-v4-pro":
            args.model = "gpt-6.3-astra"
    if getattr(args, "offline_lifecycle", None) or getattr(
        args, "deepseek_lifecycle", None
    ):
        args.historical_audit = True
    if getattr(args, "deepseek_strategies", False):
        args.deepseek_feedback = True
    if getattr(args, "deepseek_feedback", False) or getattr(
        args, "offline_feedback", False
    ):
        args.historical_audit = True
    if getattr(args, "historical_audit", False):
        args.historical_acceptance = True
    if getattr(args, "deepseek_repair", False):
        args.repair = True
    integrated = getattr(args, "repair", False) and args.deepseek_agent
    if integrated:
        args.historical_audit = True
    if getattr(args, "repair", False):
        args.historical_acceptance = True
    if getattr(args, "target_coverage", None) or getattr(
        args, "historical_acceptance", False
    ):
        args.isolate_targets = True
    out = None
    assistant = None
    readiness = None
    baseline = None
    contract = None
    history = None
    output = None
    verifier = None
    acceptance_lock = None
    assessment = None
    evidence = None
    try:
        if args.command == "resolve":
            args.out.mkdir(parents=True, exist_ok=False)
            out = args.out.resolve()
            data = resolve_maven(args, out, jdk(), command)
            save(out / "classpath.lock.json", data)
            print(
                json.dumps(
                    {
                        "artifacts": len(data["artifacts"]),
                        "lock": str(out / "classpath.lock.json"),
                    }
                )
            )
            return 0
        require(shutil.which("git"), "Git is required for three-way merges")
        if args.command == "doctor":
            print(
                json.dumps(
                    dict(
                        git=shutil.which("git"),
                        jdk=str(jdk()),
                        japicmp=str(japicmp_path())
                        if japicmp_path().is_file()
                        and digest(japicmp_path()) == JAPICMP_SHA
                        else None,
                        python=sys.version.split()[0],
                    )
                )
            )
            return 0
        require(
            not args.complete_evidence
            or (args.repair and args.semantic_assessment and args.historical_audit),
            "--complete-evidence needs --repair --semantic-assessment --historical-audit",
        )
        require(
            not args.behavior_history or (args.complete_evidence and not args.history),
            "use --behavior-history with --complete-evidence only, without --history",
        )
        require(
            not args.semantic_assessment
            or (
                args.verify
                and args.target_coverage
                and not args.refactorings
                and not args.prerequisite
            ),
            "--semantic-assessment needs trusted classpath verification and --target-coverage without source rewrites",
        )
        require(
            not args.assess_only
            or (
                args.verify
                and not any(
                    getattr(args, name)
                    for name in vars(args)
                    if name.startswith("deepseek")
                    or name
                    in (
                        "gpt_agent",
                        "repair",
                        "prerequisite",
                        "refactorings",
                        "evidence",
                    )
                )
            ),
            "--assess-only requires trusted verification without repair, models or extra edits",
        )
        require(
            not args.gpt_agent
            or not (
                args.deepseek_lifecycle
                or args.deepseek_repair
                or args.deepseek_feedback
                or args.deepseek_strategies
                or args.deepseek_conflicts
            ),
            "GPT agent cannot be mixed with DeepSeek options",
        )
        require(
            not args.structured_feedback or integrated,
            "structured feedback requires integrated repair",
        )
        require(
            bool(args.verify) == args.trust_tests,
            "use --verify and --trust-tests together",
        )
        require(
            not args.deepseek_agent or args.verify,
            "--deepseek-agent requires --verify and --trust-tests",
        )
        require(
            args.agent_max_tokens is None
            or (args.deepseek_agent and 1024 <= args.agent_max_tokens <= 32768),
            "--agent-max-tokens requires --deepseek-agent and a value in 1024..32768",
        )
        require(
            not args.isolate_targets or args.verify,
            "--isolate-targets requires verification",
        )
        require(
            not args.offline_feedback
            or (
                args.repair
                and not args.deepseek_repair
                and not args.deepseek_lifecycle
                and not args.deepseek_conflicts
            ),
            "--offline-feedback needs --repair without model options",
        )
        require(
            not args.deepseek_feedback or args.deepseek_repair,
            "--deepseek-feedback requires --deepseek-repair",
        )
        require(
            not args.deepseek_conflicts or args.deepseek_lifecycle,
            "--deepseek-conflicts requires --deepseek-lifecycle",
        )
        if args.offline_lifecycle:
            require(
                not args.assess_only
                and not args.gpt_agent
                and not any(
                    val for k, val in vars(args).items() if k.startswith("deepseek")
                ),
                "--offline-lifecycle cannot be combined with model options or --assess-only",
            )
        if args.deepseek_lifecycle or args.offline_lifecycle:
            require(
                args.history
                and (args.offline_lifecycle or args.deepseek_lifecycle).is_file(),
                "state migration requires history and ASM lock",
            )
        if args.historical_audit:
            require(
                args.verify and args.target_coverage,
                "historical audit needs trusted verification and --target-coverage",
            )
        if args.repair:
            require(
                args.verify
                and not (
                    args.deepseek
                    or (args.deepseek_agent and not integrated)
                    or args.prerequisite
                    or args.refactorings
                    or args.evidence
                ),
                "repair needs classpath verification without initial model, relocation, explicit prerequisites or PIT",
            )
        if args.history or args.upstream_base or args.target_rev:
            require(
                args.history and args.upstream_base and args.target_rev and args.verify,
                "use --history, --upstream-base and --target-rev together with verification",
            )
            require(
                not (
                    args.prerequisite
                    or args.refactorings
                    or args.deepseek
                    or (args.deepseek_agent and not integrated)
                    or args.evidence
                ),
                "history migration requires standalone offline verification",
            )
        if args.deepseek_agent and not integrated:
            args.deepseek = True
        require(
            not args.thinking or args.deepseek or integrated,
            "--thinking requires a model mode",
        )
        require(not args.evidence or args.verify, "evidence requires verification")
        for folder in [
            args.before,
            args.after,
            args.target,
            *[p for pair in args.prerequisite for p in pair],
        ]:
            require(
                not args.out.resolve().is_relative_to(folder.resolve()),
                "output must be outside every source input",
            )
        args.out.mkdir(parents=True, exist_ok=False)
        out = args.out.resolve()
        if args.repair:
            output = out
            out = output / "initial"
            out.mkdir()
        before, after, old = external.snapshots(*args.revisions) if submitted and args.revisions else [
            read_sources(p) for p in (args.before, args.after, args.target)
        ]
        relocations = {}
        if args.refactorings:
            from .relocation import mine

            require(
                args.verify and not args.prerequisite,
                "refactoring alignment requires verification without prerequisites",
            )
            before, after, relocations = mine(
                before, after, old, args.refactorings.resolve(), out / "refactoring"
            )
        left, right, moves = align(before, after, old)
        contract = classify(left, right)
        save(out / "contract.json", contract)
        pre, post = Snapshot(left), Snapshot(right)
        target = Snapshot({path: old[path] for path in left})
        save(
            out / "dependencies.json",
            dict(api_gaps=describe(pre, post, target, changed(pre, post))),
        )
        if submitted:
            submitted_candidate = external.apply(target, args.submitted)
        production = None
        bindings = None
        if args.verify:
            verifier = Verifier(
                settings(load(args.verify), args.verify.resolve().parent), out
            )
            require(
                not args.isolate_targets or "rebuild" not in verifier.cfg,
                "isolated tests require a classpath build",
            )
            if args.history:
                from .ancestry import History

                require(
                    not moves and "rebuild" not in verifier.cfg,
                    "history mode requires aligned sources and classpath verification",
                )
                history = History(
                    args.history, args.upstream_base, args.target_rev, pre, target
                )
            if "rebuild" in verifier.cfg:
                production = source_map(verifier.cfg["rebuild"])[0]
                for name in before:
                    if before[name] == after.get(name):
                        continue
                    mapped = moves.get(name, name)
                    relative = mapped.split("src/main/java/")[-1]
                    require(
                        mapped in old and old[mapped] == production.get(relative),
                        "wrong historical target: " + mapped,
                    )
            verifier.configure(target)
            if history and args.historical_audit:
                from . import fixture_recovery

                fixture_recovery.native(verifier, history)
            if args.deepseek_lifecycle or args.offline_lifecycle:
                verifier.lifecycle_cache = {}
                verifier.conflict_feedback = bool(
                    args.offline_lifecycle or args.deepseek_conflicts
                )
            baseline = verifier.prepare()
            if args.historical_acceptance:
                from . import acceptance

                acceptance_lock = acceptance.freeze(
                    verifier, baseline, contract, target, args.target_coverage
                )
                from .applicability import assess as assess_patch

                assessment = assess_patch(
                    acceptance_lock[0],
                    pre,
                    post,
                    target,
                    verifier.baseline,
                    out / "acceptance/original",
                )
                assessment["frozen_sha256"] = acceptance_lock[1]
                if args.semantic_assessment:
                    from .semantic_assessment import run as semantic_check

                    observations = semantic_check(
                        verifier,
                        acceptance_lock[0],
                        (pre, post, target),
                        history,
                        args.target_coverage.resolve(),
                    )
                    if args.repair:
                        from .repair_evidence import Evidence

                        evidence = Evidence(
                            verifier,
                            observations,
                            (pre, post, target),
                            acceptance_lock[1],
                            acceptance_lock[0],
                        )
                    assessment["semantics"] = {
                        k: observations[k]
                        for k in (
                            "status",
                            "diagnostic_only",
                            "reason",
                            "signals",
                            "next_step",
                        )
                        if k in observations
                    }
                    require(
                        digest(out / "acceptance/frozen.json") == acceptance_lock[1]
                        and verifier.fingerprint() == verifier.lock
                        and all(digest(p) == h for p, h in verifier.test_lock.items()),
                        "changed semantic assessment inputs",
                    )
                save(out / "applicability.json", assessment)
                if (
                    args.assess_only
                    or assessment["status"] == "ALREADY_APPLIED"
                    or (args.repair and assessment["status"] == "TARGETS_ALREADY_PASS")
                ):
                    require(
                        digest(out / "acceptance/frozen.json") == acceptance_lock[1]
                        and verifier.fingerprint() == verifier.lock
                        and all(digest(p) == h for p, h in verifier.test_lock.items()),
                        "changed applicability inputs",
                    )
                    result = dict(
                        status=assessment["status"],
                        stage="applicability",
                        applicability=assessment,
                        accepted=False,
                        release=False,
                        contract=contract,
                        baseline=baseline,
                        model_calls=0,
                        next_step=assessment["next_step"],
                    )
                    save(out / "report.json", result)
                    if output:
                        save(output / "report.json", result)
                    emit(result, args, out, ascii_only=True)
                    return 3
            if args.historical_audit:
                from .audit_environment import reconstruct

                reconstruct(verifier, target)
                from . import semantic_agent

                feasibility = semantic_agent.assess(
                    acceptance_lock[0], verifier.rebuild_info
                )
                save(out / "feasibility.json", feasibility)
                if history:
                    fixture_recovery.freeze(verifier, history, post, baseline)
            verifier.legacy_bindings = verifier.bind("target-javac", target)
            compiler = verifier.bind("upstream-javac", post)
            if args.historical_audit:
                from .conditions import freeze as freeze_conditions
                from .model import digest as source_digest

                verifier.condition_plan = freeze_conditions(
                    pre, post, target, verifier.legacy_bindings, compiler
                )
                verifier.condition_stamp = source_digest(verifier.condition_plan)
                save(out / "conditions-frozen.json", verifier.condition_plan)
            bindings = compiler.get("calls")
            from .readiness import assess

            readiness = assess(
                post, contract, compiler, baseline, args.prerequisite, pre
            )
            save(out / "readiness.json", readiness)
            if "rebuild" in verifier.cfg or args.deepseek:
                status = preflight(baseline)
                if args.deepseek and readiness["blockers"]:
                    status = readiness["blockers"][0]
                if status and (status != "NO_DELTA" or contract["kind"] == "REPAIR"):
                    result = dict(
                        status=status,
                        baseline=baseline,
                        release=False,
                        model_calls=0,
                        stage="preflight",
                        contract=contract,
                        accepted=False,
                        readiness=readiness,
                    )
                    result["next_step"] = next_step(result)
                    save(out / "report.json", result)
                    emit(result, args, out, ascii_only=True)
                    return 3
        assistant = (
            DeepSeek(
                args.model,
                agent=args.deepseek_agent,
                max_tokens=args.agent_max_tokens,
                thinking=args.thinking,
            )
            if args.deepseek
            else None
        )
        from .revision import adapt

        prerequisites = catalog(args.prerequisite)

        def build(client):
            return generate(
                before,
                after,
                old,
                client,
                prerequisites,
                production,
                lambda d: save(out / "dependencies.json", d),
                bindings=bindings,
            )

        def draft(label, candidate):
            from .intent import compare_bindings

            result = verifier.bind(label, candidate)
            checks = compare_bindings(
                target, candidate, verifier.legacy_bindings, result
            )
            save(out / label / "overloads.json", checks)
            if checks["changes"]:
                result = {**result, "overload_drift": True}
            return result

        unresolved = None
        if submitted:
            candidate = submitted_candidate
            info = dict(
                api_gaps=describe(pre, post, target, changed(pre, post)),
                api_mapping=[], prerequisite_edges=[], inferred=[], graph=None,
                operations=changed(target, candidate), candidate=candidate.id,
                patch_sha256=args.patch_sha256,
            )
        elif history and readiness["missing_api_types"]:
            from .migration import migrate
            from .port import package_owner

            target, candidate = migrate(history, verifier, pre, post, target)
            verifier.history_additions = [
                package_owner(p, candidate.sources[p])
                for p in sorted(candidate.sources.keys() - target.sources.keys())
            ]
            verifier.legacy_bindings = verifier.bind("history-target-javac", target)
            info = dict(
                api_gaps=describe(pre, post, target, changed(pre, post)),
                api_mapping=[],
                prerequisite_edges=history.record["providers"],
                inferred=[],
                graph={},
                history=history.record,
            )
        elif args.deepseek_agent and not integrated:
            from .agent import run_agent

            target, candidate, info = run_agent(
                build, assistant, (pre, post, target), verifier, baseline, contract, out
            )
        else:
            try:
                target, candidate, info = adapt(
                    build,
                    assistant,
                    draft if args.verify else None,
                    lambda attempts: save(out / "revisions.json", attempts),
                )
            except ValueError as error:
                if not integrated or not str(error).startswith("conflicting bodies "):
                    raise
                unresolved = str(error)
                info = {}
                candidate = None
        info["relocations"] = relocations

        def verify_attempt(folder, runner, repo, original, draft, metadata):
            evaluated = evaluate_attempt(
                args,
                folder,
                runner,
                repo,
                original,
                draft,
                metadata,
                contract,
                assistant,
                baseline,
                readiness,
                acceptance_lock,
                evidence,
            )
            if args.historical_platform:
                from . import historical_platform

                extra = historical_platform.diagnose(runner, original, args.build_deps)
                if extra:
                    evaluated["platform_replay"] = extra
                    save(folder / "report.json", evaluated)
            if args.historical_audit:
                from .test_dependencies import diagnose

                diagnostic = diagnose(runner, evaluated, pre, post, original, draft)
                if diagnostic:
                    evaluated["test_dependencies"] = diagnostic
                    save(folder / "report.json", evaluated)
            if args.complete_evidence and evidence:
                from .proof_completion import complete

                complete(
                    runner,
                    evidence,
                    evaluated,
                    (pre, post, target),
                    draft,
                    args.target_coverage.resolve(),
                    repo,
                    args.behavior_history,
                )
                save(folder / "report.json", evaluated)
            return evaluated

        if not unresolved:
            result = verify_attempt(out, verifier, history, target, candidate, info)
        if args.repair:
            from .rescope import retry, route

            planner = None
            if submitted:
                selected = result
                trace = dict(action="EXTERNAL_ONLY", selected="initial", attempts=1)
                result.update(applicability=assessment, patch_sha256=args.patch_sha256)
                if result["status"] == "HISTORICAL_AUDIT_REVIEW":
                    result["next_step"] = "REVIEW_HISTORICAL_AUDIT"
                external.check_binding(args, out, target, candidate, result)
            elif unresolved:
                trace = dict(
                    action="INITIAL_CONFLICT",
                    attempts=0,
                    selected=None,
                    reason=unresolved,
                )
                selected = None
            else:
                planner = (
                    DeepSeek(args.model)
                    if args.deepseek_repair
                    and (not integrated or args.deepseek_feedback)
                    and route(result) == "EXPAND_CHECKS"
                    else None
                )
                selected, trace = retry(
                    result,
                    verifier,
                    history,
                    pre,
                    post,
                    target,
                    candidate,
                    info,
                    verify_attempt,
                    planner,
                    feedback=args.deepseek_feedback,
                    offline_feedback=args.offline_feedback,
                    strategies=args.deepseek_strategies,
                    agent_owns_behavior=integrated and not args.deepseek_feedback,
                )
            if evidence:
                trace["semantic_evidence"] = evidence.summary
            if args.deepseek_repair and planner is None:
                trace["planner"] = dict(model=args.model, calls=0, status="NOT_ROUTED")
            if args.deepseek_strategies:
                trace.setdefault(
                    "strategies",
                    dict(
                        status="NOT_ROUTED",
                        calls=0,
                        reason=trace.get("stop", trace["action"]),
                    ),
                )
            elif args.deepseek_feedback:
                trace.setdefault("feedback", dict(status="NOT_ROUTED", calls=0))
            if integrated:

                def make_client():
                    if args.gpt_agent:
                        from .gpt import CodexGPT

                        return CodexGPT(
                            args.model,
                            max_tokens=args.agent_max_tokens,
                            thinking=args.thinking,
                        )
                    return DeepSeek(
                        args.model,
                        agent=True,
                        max_tokens=args.agent_max_tokens,
                        thinking=args.thinking,
                    )

                revised = semantic_agent.search(
                    make_client,
                    build,
                    verify_attempt,
                    verifier,
                    history,
                    (pre, post, target),
                    contract,
                    feasibility,
                    bindings,
                    trace,
                    selected,
                    candidate,
                    info,
                    structured=args.structured_feedback or not args.gpt_agent,
                    evidence=evidence,
                )
                if revised is not None:
                    selected = revised
                if selected is None:
                    save(output / "repair.json", trace)
                    raise ValueError(unresolved)
            result = dict(selected, repair=trace)
            if planner:
                result.update(
                    model_calls=planner.calls, model_receipts=planner.receipts
                )
            if integrated:
                meta = trace["semantic"]
                result["feasibility"] = feasibility
                result["model_calls"] = result.get("model_calls", 0) + meta["calls"]
                result["model_receipts"] = [
                    *result.get("model_receipts", []),
                    *meta.get("receipts", []),
                ]
            folder = output / trace["selected"]
            for artifact in (
                "candidate.patch",
                "plan.json",
                "dependencies.json",
                "contract.json",
            ):
                shutil.copyfile(folder / artifact, output / artifact)
            if trace["selected"] == "composed":
                support_patch = folder / "test-support.patch"
                require(
                    digest(support_patch) == trace["composition"]["support"]["sha256"],
                    "test support drift",
                )
                shutil.copyfile(support_patch, output / "test-support.patch")
            save(output / "repair.json", trace)
            save(output / "report.json", result)
        if assessment:
            result["applicability"] = assessment
            save((output or out) / "report.json", result)
        emit(result, args, output or out)
        if submitted:
            return 0 if result["accepted"] else 3
        return 0 if result["status"] in SUCCESS | {"REVIEW"} else 3
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        ParseError,
        BadZipFile,
        AttributeError,
        subprocess.TimeoutExpired,
    ) as error:
        failed = dict(
            status="BLOCKED",
            reason=str(error)[:350],
            release=False,
            contract=contract,
            accepted=False,
        )
        if assessment:
            failed["applicability"] = assessment
        if history:
            failed["history"] = history.record
        if baseline is not None:
            failed["baseline"] = baseline
            failed["readiness"] = readiness
        if assistant:
            failed.update(
                model_calls=assistant.calls, model_receipts=assistant.receipts
            )
        failed["next_step"] = next_step(failed)
        if output:
            out = output
        if out:
            try:
                save(out / "report.json", failed)
            except OSError:
                pass
        emit(failed, args, out, error=True)
        return 4


if __name__ == "__main__":
    sys.exit(main())
