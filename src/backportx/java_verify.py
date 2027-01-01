"""Java evidence adapter and verification stages shared with port."""

import shutil
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from . import external
from .contracts import classify
from .lineage import describe
from .model import Snapshot, changed, read_sources, require
from .port import align, diff
from .precision import next_step
from .toolchain import digest
from .verify import Verifier, load, save, settings


def configure(args, cfg, port):
    refs = bool(args.upstream or args.target)
    fields = {"environment", "target_coverage"}
    if not refs:
        fields.update(("before", "after", "target"))
    require(
        isinstance(cfg, dict)
        and set(cfg) == fields
        and all(isinstance(v, str) and v for v in cfg.values()),
        "expected config paths: " + ", ".join(sorted(fields)),
    )
    paths = {k: args.config.resolve().parent / v for k, v in cfg.items()}
    # Resolve linked manifests before interpreting their relative tool paths.
    paths["target_coverage"] = paths["target_coverage"].resolve()
    # Use the real port parser's defaults. No model, generation or retry switches
    # can be supplied via the external interface.
    inputs = {
        k: paths.get(k, args.config.resolve()) for k in ("before", "after", "target")
    }
    params = port.parse_args(
        [f"--{k}={v}" for k, v in inputs.items()]
        + [
            f"--verify={paths['environment']}",
            f"--target-coverage={paths['target_coverage']}",
            f"--out={args.out}",
            "--trust-tests",
            "--historical-acceptance",
            "--historical-audit",
            "--semantic-assessment",
            "--complete-evidence",
        ]
    )
    params.command = "verify"
    params.extract_minimal = getattr(args, "extract_minimal", False)
    params.isolate_targets = True
    params.revisions = (args.upstream, args.target) if refs else None
    params.native_build = getattr(args, "native_build", None)
    if params.native_build:
        paths["native_build"] = params.native_build.resolve()
    params.build_deps = getattr(args, "build_deps", None)
    if params.build_deps:
        paths["build_deps"] = params.build_deps.resolve()
    params.restore_build = getattr(args, "restore_build", None)
    if params.restore_build:
        params.restore_build = params.restore_build.resolve()
        paths["restore_build"] = params.restore_build
    params.inputs = paths
    return params


def aligned(before, after, old, out):
    left, right, moves = align(before, after, old)
    contract = classify(left, right)
    save(out / "contract.json", contract)
    pre, post = Snapshot(left), Snapshot(right)
    target = Snapshot({path: old[path] for path in left})
    save(
        out / "dependencies.json",
        dict(api_gaps=describe(pre, post, target, changed(pre, post))),
    )
    return pre, post, target, moves, contract


def runner(args, out):
    verifier = Verifier(settings(load(args.verify), args.verify.resolve().parent), out)
    require(
        not args.isolate_targets or "rebuild" not in verifier.cfg,
        "isolated tests require a classpath build",
    )
    if getattr(args, "native_build", None):
        from .native_build import configure as configure_native

        native = configure_native(args.native_build, out)
        verifier.cfg["native"] = native
        verifier.cfg["production"].extend([args.native_build.resolve(), native["tool"]])
    if getattr(args, "build_deps", None) and args.command == "verify":
        from .build_deps import configure as configure_deps

        configure_deps(verifier.cfg, args.build_deps, out.parent)
    return verifier


def freeze(args, out, verifier, baseline, contract, pre, post, target, history):
    independent = args.repair or args.command == "verify"
    evidence = None
    result = None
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
        if independent:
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
        or (independent and assessment["status"] == "TARGETS_ALREADY_PASS")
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
    return acceptance_lock, assessment, evidence, result


def bindings(
    args, out, verifier, baseline, contract, pre, post, target, history, acceptance_lock
):
    feasibility = None
    if args.historical_audit:
        from .audit_environment import reconstruct

        reconstruct(verifier, target)
        from . import semantic_agent

        feasibility = semantic_agent.assess(acceptance_lock[0], verifier.rebuild_info)
        save(out / "feasibility.json", feasibility)
        if history:
            from . import fixture_recovery

            fixture_recovery.freeze(verifier, history, post, baseline)
    if "mixed" in contract:
        compiler = verifier.upstream_bindings
    else:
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

    readiness = assess(post, contract, compiler, baseline, args.prerequisite, pre)
    save(out / "readiness.json", readiness)
    return bindings, readiness, feasibility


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


def attempts(
    args,
    pre,
    post,
    target,
    contract,
    assistant,
    baseline,
    readiness,
    acceptance_lock,
    evidence,
):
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

    return verify_attempt


def export(folder, output):
    for artifact in (
        "candidate.patch",
        "plan.json",
        "dependencies.json",
        "contract.json",
    ):
        shutil.copyfile(folder / artifact, output / artifact)


def prepare(submission, output, *, profile=True):
    from . import java_runtime

    args = submission.options
    args.diagnostics = {}
    out = output / "initial"
    out.mkdir()
    before, after, old = (
        external.snapshots(*args.revisions)
        if args.revisions
        else [read_sources(p) for p in (args.before, args.after, args.target)]
    )
    pre, post, target, _, contract = aligned(before, after, old, out)

    def check_inputs(manifests):
        require(
            all(digest(path) == sha for path, sha in manifests.items())
            and (
                args.revisions
                or [
                    read_sources(path)
                    for path in (args.before, args.after, args.target)
                ]
                == [before, after, old]
            ),
            "frozen input or evidence drift",
        )

    args.diagnostics["contract"] = contract

    def measure(applied, _restored):
        candidate = external.candidate_snapshot(target, applied, pre, post)
        if candidate.private_removals:
            args.diagnostics["private_removals"] = candidate.private_removals
        manifests = {path: digest(path) for path in (args.verify, args.target_coverage)}
        verifier = runner(args, out)
        verifier.observations = {}
        verifier.configure(target)
        if getattr(args, "native_cases", None):
            from .native_cases import java_tests

            java_tests(args.native_cases, verifier.cfg, out)
        from .source_restore import prepare as prepare_sources

        restore = getattr(args, "restore_build", None)
        if restore:
            manifests[restore] = digest(restore)
        prepare_sources(verifier, target, restore)
        args.diagnostics["source_check"] = verifier.source_check
        runtime = java_runtime.setup(verifier) if profile else None
        baseline = verifier.prepare()
        if contract["kind"] == "MIXED":
            from .mixed import plan

            verifier.dispatch = True
            verifier.legacy_bindings = verifier.bind("target-javac", target)
            verifier.upstream_bindings = verifier.bind("upstream-javac", post)
            contract["mixed"] = plan(
                contract,
                pre,
                post,
                target,
                verifier.legacy_bindings,
                verifier.upstream_bindings,
            )
            save(out / "contract.json", contract)
        args.diagnostics["baseline"] = baseline
        lock, assessment, evidence, early = freeze(
            args, out, verifier, baseline, contract, pre, post, target, None
        )
        args.diagnostics["applicability"] = assessment
        observations = verifier.observations
        observations["baseline"] = lock[0]["suites"]
        if early:
            check_inputs(manifests)
            return dict(
                early, patch_sha256=submission.patch_sha256, observations=observations
            )
        from . import runtime_contract

        runtime_lock = runtime_contract.freeze(
            verifier, pre, post, target, contract, lock
        )
        _, readiness, _ = bindings(
            args, out, verifier, baseline, contract, pre, post, target, None, lock
        )
        args.diagnostics["readiness"] = readiness
        info = dict(
            api_gaps=describe(pre, post, target, changed(pre, post)),
            api_mapping=[],
            prerequisite_edges=[],
            inferred=[],
            graph=None,
            operations=changed(target, candidate),
            candidate=candidate.id,
            patch_sha256=submission.patch_sha256,
            relocations={},
        )
        verify = attempts(
            args, pre, post, target, contract, None, baseline, readiness, lock, evidence
        )
        result = verify(out, verifier, None, target, candidate, info)
        if runtime_lock:
            result["runtime_contract"] = runtime_contract.evaluate(
                verifier, runtime_lock, target, candidate, result
            )
            observations["runtime_contract"] = result["runtime_contract"]
        if candidate.private_removals:
            result["private_removals"] = candidate.private_removals
            if result["accepted"]:
                result.update(
                    status="PRIVATE_REMOVAL_REVIEW",
                    accepted=False,
                    next_step="REVIEW_MIGRATION_SCOPE",
                )
        if result.get("compiled"):
            from .java_attribution import attribute

            result["attribution"] = attribute(
                verifier, pre, post, target, candidate, result
            )
            observations["attribution"] = result["attribution"]
            require(
                verifier.fingerprint() == verifier.lock
                and all(digest(path) == h for path, h in verifier.test_lock.items()),
                "attribution input drift",
            )
        result.update(applicability=assessment, patch_sha256=submission.patch_sha256)
        if result["status"] == "HISTORICAL_AUDIT_REVIEW":
            result["next_step"] = "REVIEW_HISTORICAL_AUDIT"

        def run_default():
            from copy import deepcopy

            dest = output / "default-runtime"
            dest.mkdir()
            second = prepare(deepcopy(submission), dest, profile=False)
            require(second.scope == target.sources, "runtime source drift")
            other = second.measure(applied, _restored)
            external.validate(other, submission.patch_sha256)
            save(
                dest / "report.json",
                {k: v for k, v in other.items() if k != "observations"},
            )
            return other, dest / "initial"

        java_runtime.cross_check(verifier, result, runtime, run_default)
        check_inputs(manifests)
        external.check_binding(submission, out, target, candidate, result)
        trace = dict(action="EXTERNAL_ONLY", selected="initial", attempts=1)
        if evidence:
            trace["semantic_evidence"] = evidence.summary
        export(out, output)
        save(output / "repair.json", trace)
        if profile and getattr(args, "extract_minimal", False):
            from .minimal import extract

            external.validate(result, submission.patch_sha256)
            result["minimal"] = extract(
                submission, output, verifier, result, pre, post, target, candidate
            )
            check_inputs(manifests)
            require(
                verifier.fingerprint() == verifier.lock
                and all(digest(p) == h for p, h in verifier.test_lock.items()),
                "input drift during minimal verification",
            )
            external.check_binding(submission, out, target, candidate, result)
        return dict(
            result,
            repair=trace,
            observations=observations,
            source_check=verifier.source_check,
        )

    return external.Plan(target.sources, measure)
