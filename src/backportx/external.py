"""Strict verification of one immutable, externally supplied Java diff."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from .model import Snapshot, require
from .toolchain import digest


def commands(sub):
    p = sub.add_parser(
        "verify",
        help="independently verify a Java patch without rewriting it",
        allow_abbrev=False,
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
        help="paths to environment, target_coverage and before/after/target snapshots",
    )
    p.add_argument(
        "--upstream",
        help="single-parent Git commit to backport (instead of three snapshots)",
    )
    p.add_argument("--target", help="Git revision of the unmodified maintenance branch")
    p.add_argument("--out", type=Path, required=True, help="fresh evidence directory")
    p.add_argument(
        "--trust-tests",
        action="store_true",
        help="authorize execution of trusted project code and tests",
    )
    p.add_argument(
        "--json", action="store_true", help="emit one versioned JSON decision to stdout"
    )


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
            "--repair",
            "--historical-acceptance",
            "--historical-audit",
            "--semantic-assessment",
            "--complete-evidence",
        ]
    )
    params.command = "verify"
    params.json = args.json
    params.summary = not args.json
    params.submitted = args.patch.read_bytes()
    params.patch_sha256 = hashlib.sha256(params.submitted).hexdigest()
    params.revisions = (args.upstream, args.target) if refs else None
    return params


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


def apply(target, patch):
    """Git's cached application cannot write any patch path into a checkout."""
    require(patch.strip(), "empty patch")
    with tempfile.TemporaryDirectory() as tmp:
        git(tmp, "init", "-q", "--bare", "--template=")
        index = bytearray()
        for name, source in target.sources.items():
            require(
                ".git" not in Path(name.lower()).parts
                and "/src/test/" not in "/" + name,
                "expected production paths",
            )
            oid = git(tmp, "hash-object", "-w", "--stdin", data=source.encode()).strip()
            index.extend(b"100644 " + oid + b"\t" + name.encode() + b"\0")
        git(tmp, "update-index", "-z", "--index-info", data=index)
        git(tmp, "apply", "--cached", "--whitespace=nowarn", "-", data=patch)
        rows = git(tmp, "ls-files", "--stage", "-z").decode().split("\0")
        blobs = {}
        for row in filter(None, rows):
            meta, name = row.split("\t", 1)
            mode, oid, stage = meta.split()
            require(
                mode == "100644" and stage == "0" and name in target.sources,
                "out-of-scope path or mode: " + name,
            )
            blobs[name] = oid
        require(blobs.keys() == target.sources.keys(), "removed or renamed source")
        sources = {
            p: git(tmp, "cat-file", "blob", v).decode() for p, v in blobs.items()
        }
    require(sources != target.sources, "empty diff")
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
    require(
        hashlib.sha256(args.submitted).hexdigest() == report["patch_sha256"]
        and report.get("model_calls") == 0,
        "external verification input drift",
    )
    if report.get("accepted"):
        initial = json.loads((folder / "baseline/legacy.json").read_bytes())
        final = json.loads((folder / "candidate/legacy.json").read_bytes())
        require(
            initial
            and all(final.get(k) == "PASS" for k, v in initial.items() if v == "PASS"),
            "lost legacy test",
        )

        gate = report["historical_acceptance"]
        audit = report["historical_audit"]
        require(
            report["status"] in {"FIX_EVIDENCE", "API_EVIDENCE"}
            and report["compiled"]
            and gate["accepted"]
            and gate["blockers"] == []
            and audit["status"] == "MATCH"
            and audit["blockers"] == []
            and not audit["regressions"],
            "strict evidence missing",
        )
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
        verdict=data["status"],
        accepted=data.get("accepted") is True,
        patch_sha256=getattr(args, "patch_sha256", None),
        candidate=data.get("candidate"),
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
