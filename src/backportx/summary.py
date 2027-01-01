"""A read-only view of verifier decisions. Never recompute acceptance."""

import json
import sys
from pathlib import Path


def _tests(row):
    counts = (row or {}).get("counts", {})
    if counts:
        return f"{counts.get('PASS', 0)}/{sum(counts.values())} passed"
    return (row or {}).get("status", "not run")


def _hint(data, root):
    if data.get("recovery"):
        return data["recovery"]["message"]
    reason = data.get("reason", "")
    if "File exists" in reason:
        return "Choose a new --out directory to preserve earlier results."
    if "use --verify and --trust-tests together" in reason:
        return "Review the config and test code first. Only pair --verify with --trust-tests for trusted inputs."
    if "No such file" in reason or "missing path" in reason:
        return "Check input paths. Paths inside the environment JSON are relative to that file."
    if "japicmp" in reason:
        return "Run backportx setup --download or provide BACKPORTX_JAPICMP."
    gap = (data.get("historical_acceptance") or {}).get("unsupported", {})
    if "NOT_EXERCISED" in gap.values():
        return "Add tests for the unexecuted methods or review the migration scope."
    if root:
        for stage in ("baseline", "candidate"):
            for label in ("focus", "legacy", "control"):
                suite = (data.get("baseline") or {}) if stage == "baseline" else data
                if (suite.get(label) or {}).get("status") != "TEST_COMPILE_ERROR":
                    continue
                log = root / stage / (label + "-compile.log")
                if log.is_file():
                    with log.open(errors="replace") as stream:
                        line = next((line for line in stream if "error:" in line), "")
                    return f"Check {label} test dependencies. {line.strip()[:300]}\nLog: {log}"
    if data.get("status") == "REVIEW":
        return "Draft only. Verify with reviewed tests before considering this patch."
    if data.get("accepted") is True:
        return "Review the diff and run the full project CI before merging."
    if data.get("status") == "LEGACY_CONFLICT":
        return "Review the failing legacy assertions with the maintainer."
    if data.get("status") == "TARGETS_ALREADY_PASS":
        return "No patch needed for these assertions. Check whether they cover the requested change."
    return data.get("next_step") or "Inspect the report."


def render(data, root=None):
    rows = [
        f"BackportX  {data['status']}",
        "Accepted by selected checks: "
        + ("yes" if data.get("accepted") is True else "no")
        + "  |  Release: "
        + ("yes" if data.get("release") is True else "no"),
    ]
    if data.get("gate"):
        rows.append(
            "Required check: "
            + data["gate"]["decision"]
            + " (agent advice cannot override this result)"
        )
    if data.get("runtime_contract"):
        rows.append("Exception recovery only: " + data["runtime_contract"]["status"])
    if data.get("reason"):
        rows.append("Reason: " + data["reason"])
    if data.get("minimal"):
        item = data["minimal"]
        rows.append("Minimal candidate (separate decision): " + item["status"])
        if item.get("report"):
            rows.append(item["report"])
    decision = data.get("historical_acceptance") or {}
    for blocker in decision.get("blockers", []):
        rows.append(f"Historical check: {blocker}")
    for method, reason in decision.get("unsupported", {}).items():
        rows.append(f"  {reason}  {method}")
    before = data.get("baseline") or {}
    for key in ("focus", "legacy", "control"):
        if key in before or key in data:
            rows.append(f"{key:8} {_tests(before.get(key))} -> {_tests(data.get(key))}")
        changes = (data.get("checks") or {}).get(key) or {}
        for field in ("fixed", "regressions"):
            tests = changes.get(field, [])
            for test in tests[:5]:
                rows.append(f"  {field}: {test}")
            if len(tests) > 5:
                rows.append(f"  {len(tests) - 5} more {field} in report.json")
    if data.get("behavior"):
        evidence = data["behavior"]
        rows.append(
            f"Behavior cases  {evidence['status']}  ({evidence.get('cases', 0)} bound)"
        )
    if data.get("api"):
        rows.append(f"API: {data['api']}")
    precision = data.get("precision") or {}
    if precision.get("status") == "NO_TEST_PAIR":
        rows.append("No paired assertion evidence. Check control and focus tests.")
    elif precision.get("status"):
        rows.append("Assertions: " + precision["status"])
    evidence = (data.get("intent") or {}).get("effectiveness") or {}
    methods = evidence.get("methods") or {}
    if methods and evidence.get("coverage") == "COMPLETE":
        executed = sum(v.get("execution") == "EXECUTED" for v in methods.values())
        rows.append(f"Measured methods executed: {executed}/{len(methods)}")
    if evidence.get("reason"):
        rows.append(f"Coverage: {evidence['reason']}")
    rows.append(f"Next: {_hint(data, root)}")
    if root:
        for name in ("candidate.patch", "report.json", "acceptance/decision.json"):
            if (root / name).is_file():
                rows.append(str(root / name))
    return "\n".join(rows)


def emit(data, args, folder, *, error=False, ascii_only=False):
    if getattr(args, "json", False) and args.command == "verify":
        from .external import decision

        print(json.dumps(decision(data, args, folder)))
        return
    stream = sys.stderr if error else sys.stdout
    if getattr(args, "summary", False):
        try:
            print(render(data, args.out if folder else None), file=stream)
            return
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            # Unknown report layouts must not change port's verdict or exit code.
            pass
    print(json.dumps(data, ensure_ascii=ascii_only), file=stream)


def show(path: Path):
    path = path / "report.json" if path.is_dir() else path
    try:
        data = json.loads(path.read_bytes())
        print(render(data, path.parent))
        return 0
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as error:
        print(f"Cannot read report {path}: {error}", file=sys.stderr)
        return 4
