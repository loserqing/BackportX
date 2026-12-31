"""Freeze method symbols before JUnit forks. Never sort results or change tests."""

import re
from .model import Snapshot, name, require, digest
from .precision import rollback_suite
from .verify import command, save, sha


def symbols(files):
    """Only opt into a replay profile for tests that enumerate reflected methods."""
    names = set()
    enumerates = False
    for file in sorted(set(files)):
        snapshot = Snapshot({file.name: file.read_text()})
        for m in snapshot.members.values():
            if any(
                call.rpartition(".")[2] in {"getMethods", "getDeclaredMethods"}
                for call in m.calls
            ):
                enumerates = True
            if m.node.type == "method_declaration":
                identifier = name(m.node)
                if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]{0,254}", identifier):
                    names.add(identifier)
    return sorted(names) if enumerates else []


def setup(v):
    files = [path for group in ("focus", "control", "legacy") for path in v.cfg[group]]
    try:
        if not any(
            "getMethods" in (text := file.read_text()) or "getDeclaredMethods" in text
            for file in files
        ):
            return None
        names = symbols(files)
    except ValueError:
        return None
    if not names:
        return None
    folder = v.root / "runtime"
    folder.mkdir()
    spec = folder / "symbols.txt"
    archive = folder / "symbols.jsa"
    spec.write_text(
        "VERSION: 1.0\n@SECTION: Symbol\n"
        + "".join(f"{len(n)} -1: {n}\n" for n in names),
        encoding="ascii",
    )
    java = v.bin / "java"
    v.replay_vm = []
    options = ["-Xshare:on", f"-XX:SharedArchiveFile={archive}"]
    info = dict(
        mode="DEFAULT",
        symbols=len(names),
        manifest_sha256=sha(spec),
        launcher_sha256=sha(java),
    )
    # Dump JDK classes and symbol names only. No test or production classpath.
    rc, _ = command(
        folder,
        "dump",
        [java, "-Xshare:dump", f"-XX:SharedArchiveConfigFile={spec}", options[-1]],
    )
    if (
        rc == 0
        and archive.is_file()
        and command(folder, "probe", [java, *options, "-version"])[0] == 0
    ):
        v.replay_vm = options
        v.cfg["production"].extend([spec, archive])
        info["mode"] = "CDS"
    else:
        info["reason"] = "ARCHIVE_UNAVAILABLE"
    save(
        folder / "profile.json",
        dict(info, archive_sha256=sha(archive) if v.replay_vm else None),
    )
    return info


def reconcile(primary, other, first, second):
    """Require the original unprofiled pipeline as well as the pinned execution."""
    equal = bool(first) and first == second
    status = "MATCH"
    if not other.get("accepted"):
        status = "DEFAULT_GATE_BLOCKED"
    elif not equal or any(
        primary.get(k) != other.get(k) for k in ("candidate", "patch_sha256", "status")
    ):
        status = "RUNTIME_DRIFT"
    elif primary["precision"]["fixed"] != other["precision"]["fixed"]:
        status = "TARGET_DRIFT"
    return dict(
        status=status,
        default_verdict=other["status"],
        primary_sha256=digest(first),
        default_sha256=digest(second),
    )


def cross_check(v, result, profile, run_default):
    if not profile:
        return
    result["runtime"] = dict(profile)
    if result.get("precision", {}).get("rollback") is True:
        # The exact comparison covers all four forks, including the assertion site.
        result["runtime"]["baseline_sha256"] = digest(rollback_suite(v.baseline))
    v.observations["runtime"] = result["runtime"]
    if profile["mode"] != "CDS" or not result.get("accepted"):
        return
    other, root = run_default()
    primary = rollback_suite(v.baseline)
    original = rollback_suite(root / "baseline") if other.get("compiled") else {}
    check = reconcile(result, other, primary, original)
    result["runtime"]["comparison"] = check
    if check["status"] != "MATCH":
        result.update(
            accepted=False, status="RUNTIME_REVIEW", next_step="RESTORE_TESTS"
        )
        result["historical_audit"].update(status="REVIEW")
        result["historical_audit"]["blockers"].append(check["status"].lower())
    require(
        v.fingerprint() == v.lock and all(sha(p) == h for p, h in v.test_lock.items()),
        "runtime comparison input drift",
    )
