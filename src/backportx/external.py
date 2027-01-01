"""Strict verification of one immutable, externally supplied diff."""

import hashlib
import json
import os
import subprocess
import tempfile
from argparse import Namespace
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .model import Snapshot, require
from .reproducibility import receipt
from .summary import emit
from .toolchain import digest
from .verify import save


def adapters():
    from . import java_verify, python_verify

    return {"java": java_verify, "python": python_verify}


def commands(sub):
    p = sub.add_parser(
        "verify",
        help="independently verify a submitted patch without rewriting it",
        allow_abbrev=False,
    )
    p.add_argument(
        "--language",
        choices=tuple(adapters()),
        default="java",
        help="Java (default) or experimental Python snapshot verification",
    )
    p.add_argument(
        "--patch",
        type=Path,
        required=True,
        help="unified diff relative to the target snapshot (a/ and b/)",
    )
    p.add_argument(
        "--config",
        type=Path,
        default=Path("verification.json"),
        help="verification config for the selected language",
    )
    p.add_argument(
        "--upstream",
        help="single-parent Git commit to backport (instead of three snapshots)",
    )
    p.add_argument("--target", help="Git revision of the unmodified maintenance branch")
    p.add_argument(
        "--build-deps",
        type=Path,
        help="approved Maven lock for offline Java historical compilation only",
    )
    p.add_argument(
        "--restore-build",
        type=Path,
        help="recover the historical module and offline native builder from a trusted pinned release manifest",
    )
    p.add_argument(
        "--native-build",
        type=Path,
        help="authorize a trusted offline Maven or Gradle build from this Java manifest",
    )
    p.add_argument(
        "--extract-minimal",
        action="store_true",
        help="Java only: independently test one evidence-backed reduction without changing the submitted verdict",
    )
    p.add_argument(
        "--require-patch-sha256",
        help="pin the reviewed patch digest in a trusted CI job",
    )
    p.add_argument(
        "--behavior",
        type=Path,
        help="reviewed behavior proposal for --binding or --auto-bind",
    )
    p.add_argument(
        "--binding",
        type=Path,
        help="trusted native binding with approved proposal SHA-256",
    )
    p.add_argument(
        "--auto-bind",
        action="store_true",
        help="regenerate a reviewed API binding from snapshots",
    )
    p.add_argument(
        "--require-mapping-sha256", help="approved bind evidence digest for --auto-bind"
    )
    p.add_argument("--out", type=Path, required=True, help="fresh evidence directory")
    p.add_argument(
        "--trust-tests",
        action="store_true",
        help="authorize execution of trusted project code and tests",
    )
    p.add_argument(
        "--json", action="store_true", help="emit one versioned JSON decision to stdout"
    )


@dataclass(frozen=True)
class Plan:
    """An adapter supplies the allowed production files and an evidence collector."""

    scope: dict[str, str]
    measure: Callable[[dict[str, str], dict[str, str]], dict]


@dataclass(frozen=True)
class Submission:
    options: Namespace
    cfg: dict[str, str]
    submitted: bytes
    prepare: Callable[["Submission", Path], Plan]

    @property
    def patch_sha256(self):
        return hashlib.sha256(self.submitted).hexdigest()


def configure(args, port):
    require(
        args.trust_tests,
        "review the project, patch and tests before granting --trust-tests",
    )
    cfg = json.loads(args.config.read_bytes())
    refs = bool(args.upstream or args.target)
    require(
        not refs or (args.upstream and args.target),
        "provide --upstream and --target together",
    )
    require(
        not getattr(args, "native_build", None) or args.language == "java",
        "--native-build is Java-only",
    )
    require(
        not getattr(args, "extract_minimal", False) or args.language == "java",
        "--extract-minimal is Java-only",
    )
    if getattr(args, "restore_build", None):
        require(args.language == "java", "--restore-build is Java-only")
        require(
            not args.native_build and not args.build_deps,
            "choose exactly one historical builder",
        )
    if getattr(args, "build_deps", None):
        require(args.language == "java", "--build-deps is Java-only")
        require(not args.native_build, "use the native cache or --build-deps, not both")
    adapter = adapters()[getattr(args, "language", "java")]
    params = adapter.configure(args, cfg, port)
    auto = getattr(args, "auto_bind", False)
    mapping_pin = getattr(args, "require_mapping_sha256", None)
    if auto or mapping_pin is not None:
        require(
            auto
            and args.behavior
            and not args.binding
            and not refs
            and mapping_pin
            and len(mapping_pin) == 64,
            "automatic binding requires snapshots, --behavior and --require-mapping-sha256, without --binding",
        )
    elif getattr(args, "behavior", None) or getattr(args, "binding", None):
        require(
            args.behavior and args.binding, "provide --behavior and --binding together"
        )
        from .native_cases import read

        params.behavior_policy = read(args)
    require(
        all(
            not args.out.resolve().is_relative_to(p.resolve())
            for p in params.inputs.values()
        ),
        "output must be outside every source and test input",
    )
    return Submission(params, cfg, args.patch.read_bytes(), adapter.prepare)


def check_gates(report, patch_sha256):
    require(
        report.get("model_calls") == 0 and report.get("patch_sha256") == patch_sha256,
        "external verification input drift",
    )
    if report.get("accepted"):
        require(
            not report.get("private_removals"),
            "private removal needs independent review",
        )
        gate, audit = report["historical_acceptance"], report["historical_audit"]
        require(
            report["status"] in {"FIX_EVIDENCE", "API_EVIDENCE"}
            and report["compiled"] is True
            and gate["accepted"] is True
            and gate["blockers"] == []
            and not gate.get("conflicts")
            and audit["status"] == "MATCH"
            and audit["blockers"] == []
            and not audit.get("regressions"),
            "strict evidence missing",
        )


def validate(report, patch_sha256):
    """Every adapter can veto a candidate. No adapter can bypass these gates."""
    check_gates(report, patch_sha256)
    require(report.get("release") is False, "verification cannot authorize release")
    require(isinstance(report.get("accepted"), bool), "missing adapter decision")
    if not report["accepted"]:
        return
    proof = report["precision"]
    require(
        report.get("candidate")
        and report["api"] == "OK"
        and report["historical_acceptance"]["status"] in {"PASS", "VERIFIED"}
        and not proof.get("control_regressions")
        and proof["rollback"] is True
        and proof["fixed"]
        and proof["legacy_regressions"] == [],
        "strict evidence missing",
    )


def evaluate(params, out, language):
    """Use the same Git round trip, verifier and release veto for each submission."""
    plan = params.prepare(params, out)
    applied = apply_sources(plan.scope, params.submitted)
    restored = apply_sources(applied, params.submitted, reverse=True)
    require(restored == plan.scope, "reverse application did not restore the baseline")
    data = plan.measure(applied, restored)
    validate(data, params.patch_sha256)
    data["language"] = language
    observations = data.pop("observations", None)
    if observations:
        record = receipt(language, data, observations)
        save(out / "observations.json", record)
        data["observations_sha256"] = digest(out / "observations.json")
    return data


def recovery(action, message):
    """Return advice only. Never retry, change inputs or grant acceptance."""
    return dict(action=action, retry_unchanged=False, message=message)


def gate(report, patch_sha256, *, blocked=False):
    """Only the live verifier can provide this decision. No agent output is consumed."""
    passed = not blocked and report.get("accepted") is True
    if passed:
        validate(report, patch_sha256)
        require(report.get("observations_sha256"), "missing observations")
    return dict(
        schema="backportx.gate/v1",
        decision="PASS" if passed else "HOLD",
        exit_code=0 if passed else 4 if blocked else 3,
        patch_sha256=patch_sha256,
        merge_authorized=False,
    )


def run(args, port):
    """Run exactly one external candidate. Only this boundary can emit success."""
    out = None
    params = None
    args.summary = not args.json
    try:
        params = configure(args, port)
        args.patch_sha256 = params.patch_sha256
        pin = getattr(args, "require_patch_sha256", None)
        require(
            pin is None or pin == args.patch_sha256,
            "submitted patch does not match CI pin",
        )
        args.out.mkdir(parents=True, exist_ok=False)
        out = args.out.resolve()
        if getattr(args, "auto_bind", False):
            from .api_binding import generate

            folder = out / "mapping"
            folder.mkdir()
            params.options.behavior_policy = generate(
                args, folder, params.options.inputs, pin=args.require_mapping_sha256
            )
        if getattr(params.options, "behavior_policy", None):
            from .native_cases import verify

            data = verify(params, out, args.language, evaluate)
        else:
            data = evaluate(params, out, args.language)
        require(
            json.loads(args.config.read_bytes()) == params.cfg
            and args.patch.read_bytes() == params.submitted,
            "verification input changed",
        )
        audit = data.get("historical_audit") or {}
        if "audit_incomplete" in audit.get("blockers", []):
            data["recovery"] = recovery(
                "REVIEW_HISTORICAL_EVIDENCE",
                "Verification finished with incomplete historical evidence. "
                "Hold for review. Inspect historical_audit in report.json before "
                "any separate run with a corrected environment.",
            )
            env = audit.get("environment") or {}
            if env.get("dependency_recovery"):
                data["recovery"]["dependencies"] = {
                    "selected": env["dependency_recovery"].get("selected_count"),
                    "compiled": env.get("compiled"),
                    "expected": env.get("expected"),
                    "source_files": env["dependency_recovery"].get(
                        "reference_source_files", []
                    ),
                }
        data["gate"] = gate(data, params.patch_sha256)
        if data["gate"]["decision"] == "PASS":
            require(
                digest(out / "observations.json") == data["observations_sha256"],
                "verification observations changed",
            )
        save(out / "report.json", data)
    except Exception as exc:
        from .precision import next_step

        reason = str(exc)
        if args.language == "python" and isinstance(exc, ImportError):
            reason = "install backportx[python-verify] in the active environment"
        data = dict(
            getattr(params.options, "diagnostics", {}) if params else {},
            status="BLOCKED",
            reason=reason[:350],
            language=args.language,
            accepted=False,
            release=False,
            patch_sha256=getattr(args, "patch_sha256", None),
        )
        data["gate"] = gate(data, data["patch_sha256"], blocked=True)
        if isinstance(exc, FileExistsError):
            if params is not None and out is None:
                data["recovery"] = recovery(
                    "CHECK_OUTPUT_PATH",
                    "Cannot create --out. Keep existing results and choose a fresh "
                    "output path with valid parent directories.",
                )
            else:
                data["recovery"] = recovery(
                    "CHECK_WORKSPACE_COLLISION",
                    "Internal path collision. Preserve the evidence and inspect "
                    "the conflicting path and filesystem semantics. Do not retry "
                    "with only a new output directory.",
                )
        elif isinstance(exc, FileNotFoundError):
            data["recovery"] = recovery(
                "CHECK_REQUIRED_PATH",
                "Check the missing input or tool in reason. Resolve configuration "
                "paths relative to their declaring file before retrying.",
            )
        data["next_step"] = (
            data["recovery"]["action"] if "recovery" in data else next_step(data)
        )
        if out:
            try:
                save(out / "report.json", data)
            except OSError:
                out = None
        emit(data, args, out, error=True)
        return 4
    emit(data, args, out)
    return data["gate"]["exit_code"]


def git(cwd, *args, data=b""):
    env = {
        k: os.environ[k] for k in ("PATH", "TMPDIR", "SystemRoot") if k in os.environ
    }
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_LITERAL_PATHSPECS="1",
    )
    r = subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=cwd,
        env=env,
        input=data,
        capture_output=True,
        timeout=30,
    )
    require(
        r.returncode == 0,
        "Git " + args[0] + " failed: " + r.stderr.decode(errors="replace")[:240],
    )
    return r.stdout


def snapshots(upstream, target):
    """Resolve refs once and read blobs, never checking out the working tree."""
    repo = Path.cwd()

    def resolve(ref):
        return (
            git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
            .decode()
            .strip()
        )

    after, old = resolve(upstream), resolve(target)
    parents = git(repo, "rev-list", "--parents", "-n1", after).decode().split()
    require(len(parents) == 2, "expected a single-parent upstream commit")
    before = parents[1]
    paths = (
        git(repo, "diff-tree", "--no-renames", "--name-only", "-r", "-z", before, after)
        .decode()
        .split("\0")
    )
    files = [p for p in paths if p.endswith(".java") and "/src/test/" not in "/" + p]
    require(files, "no production Java changes")
    return tuple(
        {p: git(repo, "cat-file", "blob", rev + ":" + p).decode() for p in files}
        for rev in (before, after, old)
    )


def apply_sources(original, patch, *, reverse=False):
    """Git's cached application cannot write any patch path into a checkout."""
    require(patch.strip(), "empty patch")
    with tempfile.TemporaryDirectory() as tmp:
        git(tmp, "init", "-q", "--bare", "--template=")
        index = bytearray()
        for name, source in original.items():
            require(
                ".git" not in Path(name.lower()).parts
                and "/src/test/" not in "/" + name,
                "expected production paths",
            )
            oid = git(tmp, "hash-object", "-w", "--stdin", data=source.encode()).strip()
            index.extend(b"100644 " + oid + b"\t" + name.encode() + b"\0")
        git(tmp, "update-index", "-z", "--index-info", data=index)
        flags = ["--reverse"] if reverse else []
        git(tmp, "apply", "--cached", "--whitespace=nowarn", *flags, "-", data=patch)
        rows = git(tmp, "ls-files", "--stage", "-z").decode().split("\0")
        blobs = {}
        for row in filter(None, rows):
            meta, name = row.split("\t", 1)
            mode, oid, stage = meta.split()
            require(
                mode == "100644" and stage == "0" and name in original,
                "out-of-scope path or mode: " + name,
            )
            blobs[name] = oid
        require(blobs.keys() == original.keys(), "removed or renamed source")
        sources = {
            p: git(tmp, "cat-file", "blob", v).decode() for p, v in blobs.items()
        }
    require(sources != original, "empty diff")
    return sources


def apply(target, patch):
    return candidate_snapshot(target, apply_sources(target.sources, patch))


def private_removals(target, candidate, before=None, after=None):
    """Only upstream-confirmed private implementation changes may reach the binary checks."""
    from .model import tokens

    private, blocked = [], []
    for key in sorted(target.members.keys() - candidate.members.keys()):
        m = target.members[key]
        prior = before.members.get(key) if before is not None else None
        if (
            prior
            and after is not None
            and key not in after.members
            and m.owner in candidate.classes
            and m.owner in after.classes
            and m.node.type in {"method_declaration", "field_declaration"}
            and "private" in m.flags
            and "private" in prior.flags
            and list(tokens(m.node)) == list(tokens(prior.node))
            and not set(m.symbol.split(","))
            & {"serialVersionUID", "serialPersistentFields"}
        ):
            private.append(key)
        else:
            blocked.append(key)
    require(not blocked, "removed legacy members: " + ", ".join(blocked)[:300])
    return private


def candidate_snapshot(target, sources, before=None, after=None):
    candidate = Snapshot(sources)
    candidate.private_removals = private_removals(target, candidate, before, after)
    return candidate


def check_binding(args, folder, target, candidate, report):
    from .port import diff

    require(
        report["candidate"] == candidate.id
        and (folder / "candidate.patch").read_bytes()
        == diff(target.sources, candidate.sources).encode(),
        "candidate changed during evaluation",
    )
    if report.get("compiled"):
        require(
            digest(folder / "candidate/overlay.jar") == report["artifact"],
            "compiled candidate drift",
        )
    check_gates(report, hashlib.sha256(args.submitted).hexdigest())
    if report.get("accepted"):
        initial = json.loads((folder / "baseline/legacy.json").read_bytes())
        final = json.loads((folder / "candidate/legacy.json").read_bytes())
        require(
            initial
            and all(final.get(k) == "PASS" for k, v in initial.items() if v == "PASS"),
            "lost legacy test",
        )

        require(not report["historical_audit"]["regressions"], "audit regression")
    require(
        digest(folder / "acceptance/frozen.json")
        == report["applicability"]["frozen_sha256"],
        "frozen acceptance changed",
    )


def decision(data, args, folder):
    a = data.get("historical_acceptance", {})
    h = data.get("historical_audit", {})
    p = data.get("precision", {})
    regressions = p.get("legacy_regressions")
    observed = h.get("regressions", {}).get("legacy")
    if observed:
        regressions = sorted(set(observed).union(regressions or []))
    return dict(
        schema="backportx.verify/v1",
        **{
            k: data[k]
            for k in ("gate", "private_removals", "runtime_contract", "behavior")
            if k in data
        },
        **({"source_check": data["source_check"]} if "source_check" in data else {}),
        **({"recovery": data["recovery"]} if "recovery" in data else {}),
        **({"minimal": data["minimal"]} if "minimal" in data else {}),
        verdict=data["status"],
        accepted=data.get("accepted") is True,
        patch_sha256=getattr(args, "patch_sha256", None),
        candidate=data.get("candidate"),
        observations_sha256=data.get("observations_sha256"),
        compiled=data.get("compiled"),
        target_fixes=p.get("fixed"),
        rollback=p.get("rollback"),
        legacy_regressions=regressions,
        audit_regressions=h.get("regressions"),
        acceptance=a.get("status"),
        audit=h.get("status"),
        blockers=sorted(set(a.get("blockers", []) + h.get("blockers", []))),
        next_step=data.get("next_step"),
        reason=data.get("reason"),
        report=str(folder / "report.json") if folder else None,
    )
