"""Derive a reviewable native binding from frozen sources, independently of a patch."""

import json
import re
from pathlib import Path
from types import SimpleNamespace

from .model import digest, read_sources, require
from .toolchain import digest as file_digest
from .verify import load, save


def commands(sub):
    parser = sub.add_parser(
        "bind",
        allow_abbrev=False,
        help="derive a behavior binding from reviewed snapshots without running the patch",
    )
    parser.add_argument("--language", choices=("java", "python"), default="java")
    parser.add_argument("--behavior", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=Path("verification.json"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--trust-tests",
        action="store_true",
        help="authorize the configured project inputs and compiler",
    )


def canonical(word):
    return re.sub("[-_]", "", word).lower()


def only(values, label):
    items = list(values)
    require(len(items) == 1, f"expected one {label}, found {len(items)}")
    return items[0]


def inputs(paths, language):
    if language == "python":
        from .python_verify import read_tree

        return {
            k: read_tree(paths[k], k in ("before", "after", "target"))
            for k in ("before", "after", "target", "focus", "legacy", "control")
        }
    source = {k: read_sources(paths[k]) for k in ("before", "after", "target")}
    from .verify import settings

    env = paths["environment"]
    cfg = settings(load(env), env.resolve().parent)
    for suite in ("focus", "legacy", "control"):
        require(
            cfg[suite] and all(p.suffix == ".java" for p in cfg[suite]),
            "automatic Java binding requires explicit Java test suites",
        )
        source[suite] = {
            f"tests/{i}/{p.name}": p.read_text() for i, p in enumerate(cfg[suite])
        }
    return source


def generate(args, folder, paths, *, pin=None):
    try:
        from .behavior_proposal import plan
    except ImportError as exc:
        raise ValueError("install backportx[behavior] for binding discovery") from exc
    proposal = plan(args.behavior.read_bytes())
    rules = proposal["obligations"]
    require(
        any(c["kind"] == "repair" for c in rules)
        and all(c["kind"] in ("repair", "preserve") for c in rules),
        "automatic binding requires an existing API repair",
    )
    require(
        all(c["inputs"].keys() == rules[0]["inputs"].keys() for c in rules),
        "inconsistent proposal inputs",
    )
    original = inputs(paths, args.language)
    snapshots = {k: digest(v) for k, v in original.items()}
    if args.language == "java":
        from .java_binding import discover
    else:
        from .python_binding import discover
    spec, proof = discover(original, proposal, folder, paths)
    spec.update(
        language=args.language,
        operation=proposal["operation"],
        proposal_sha256=proposal["proposal_sha256"],
    )
    from .native_cases import read

    # Validate with the normal renderer before exposing an executable binding.
    draft = folder / "proposal.binding"
    save(draft, spec)
    try:
        bound = read(
            SimpleNamespace(
                language=args.language, behavior=args.behavior, binding=draft
            )
        )
        require(bound.proposal == proposal, "behavior proposal changed during binding")
        proof.update(
            schema="backportx.binding-evidence/v1",
            snapshots=snapshots,
            proposal_sha256=proposal["proposal_sha256"],
            binding_sha256=file_digest(draft),
        )
        save(folder / "evidence.json", proof)
        evidence = folder / "evidence.json"
        bound.pins[evidence] = file_digest(evidence)
        require(
            pin is None or bound.pins[evidence] == pin,
            "approved API mapping or source evidence changed",
        )
        bound.discovery = (paths, snapshots)
        bound.check()
        binding = folder / "binding.json"
        draft.rename(binding)
    finally:
        draft.unlink(missing_ok=True)
    bound.pins[binding] = bound.pins.pop(draft.resolve())
    bound.check()
    return bound


def run(args):
    try:
        require(
            args.trust_tests,
            "review project and compiler inputs before granting --trust-tests",
        )
        config = load(args.config)
        paths = {
            k: args.config.resolve().parent / config[k]
            for k in (
                ("before", "after", "target", "environment")
                if args.language == "java"
                else ("before", "after", "target", "focus", "legacy", "control")
            )
        }
        require(
            all(
                not args.out.resolve().is_relative_to(p.resolve())
                for p in paths.values()
            ),
            "keep output separate from source inputs",
        )
        args.out.mkdir(parents=True)
        bound = generate(args, args.out.resolve(), paths)
        result = {
            "status": "READY_FOR_REVIEW",
            "mapping_sha256": bound.pins[args.out.resolve() / "evidence.json"],
            "binding": str(args.out / "binding.json"),
            "binding_sha256": bound.binding_sha256,
            "evidence": str(args.out / "evidence.json"),
        }
    except Exception as exc:  # noqa: BLE001 - normalize optional adapter errors at CLI boundary
        result = {"status": "BLOCKED", "reason": str(exc)[:350]}
    print(json.dumps(result, indent=None if args.json else 2))
    return 0 if result["status"] == "READY_FOR_REVIEW" else 4
