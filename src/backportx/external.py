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
        "--native-build",
        type=Path,
        help="authorize a trusted offline Maven or Gradle build from this Java manifest",
    )
    p.add_argument(
        "--extract-minimal",
        action="store_true",
        help="Java only: independently test one evidence-backed reduction without changing the submitted verdict",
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
    adapter = adapters()[getattr(args, "language", "java")]
    params = adapter.configure(args, cfg, port)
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


def run(args, port):
    """Run exactly one external candidate. Only this boundary can emit success."""
    out = None
    params = None
    args.summary = not args.json
    try:
        params = configure(args, port)
        args.patch_sha256 = params.patch_sha256
        args.out.mkdir(parents=True, exist_ok=False)
        out = args.out.resolve()
        data = evaluate(params, out, args.language)
        require(
            json.loads(args.config.read_bytes()) == params.cfg
            and args.patch.read_bytes() == params.submitted,
            "verification input changed",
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
        data["next_step"] = next_step(data)
        if out:
            try:
                save(out / "report.json", data)
            except OSError:
                out = None
        emit(data, args, out, error=True)
        return 4
    emit(data, args, out)
    return 0 if data["accepted"] else 3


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


def candidate_snapshot(target, sources):
    candidate = Snapshot(sources)
    removed = sorted(target.members.keys() - candidate.members.keys())
    require(not removed, "removed legacy members: " + ", ".join(removed)[:300])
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
