"""Optional diagnostic replay of incomplete Java suites. Never contributes to acceptance."""

from .toolchain import digest
from .model import require

ECJ_SHA = "01f5a92ac19bb2b3bf85e295a68f2c73c264369109158b566ce9b490af982948"


def probe(verifier, folder, libs):
    from .verify import cp, command, save, load

    cfg = verifier.cfg
    ecj = cfg["test_compiler"]
    require(digest(ecj) == ECJ_SHA, "unverified ECJ jar")
    d = folder / "test-diagnostic"
    d.mkdir()
    classes = d / "classes"
    classes.mkdir()
    files = cfg["focus"]
    rc, _ = command(
        d,
        "ecj",
        [
            verifier.bin / "java",
            "-Xmx512m",
            "-Duser.language=en",
            "-jar",
            ecj,
            "-17",
            "-proc:none",
            "-proceedOnError",
            "-encoding",
            "UTF-8",
            "-parameters",
            "-d",
            classes,
            "-sourcepath",
            cp(cfg["sources"]),
            "-classpath",
            cp(libs),
            *files,
        ],
    )
    evidence = dict(diagnostic_only=True, compiler_exit=rc, status="NO_CLASSES")
    if any(classes.rglob("*.class")):
        states = {}
        for side, path in (("legacy", verifier.libs), ("candidate", libs)):
            w = d / side
            w.mkdir()
            run = verifier.suite(w, "focus", path, classes)
            evidence[side] = run
            if run["status"] == "COMPLETE":
                states[side] = load(w / "focus.json")
        if len(states) == 2:
            old, new = states.values()
            evidence.update(
                status="PARTIAL",
                same_ids=old.keys() == new.keys()
                and load(d / "legacy/focus-ids.json")
                == load(d / "candidate/focus-ids.json"),
                transitions={
                    k: [old.get(k), new.get(k)]
                    for k in sorted(old.keys() | new.keys())
                    if old.get(k) != new.get(k)
                },
                still_failing=sum(v in ("ERROR", "FAIL") for v in new.values()),
            )
        else:
            evidence["status"] = "NOT_COMPARABLE"
    save(d / "summary.json", evidence)
    return evidence


def discover(snapshot, roots, focus):
    """Only infer missing legacy suites from exact, package-local conventions."""
    from pathlib import Path
    from .model import Snapshot

    result = {}
    for path, info in snapshot.files.items():
        pkg = info["package"]
        stem = Path(path).stem
        expected = (pkg + "." if pkg else "") + stem
        if expected not in snapshot.classes:
            continue
        for label in [stem + "Test", stem + "Tests", "Test" + stem]:
            for root, ext in ((r, e) for r in roots for e in (".java", ".kt")):
                file = root / pkg.replace(".", "/") / (label + ext)
                if not file.is_file() or file.is_symlink():
                    continue
                require(
                    file.resolve().is_relative_to(root.resolve()),
                    "test outside historical root",
                )
                require(
                    file.resolve() not in focus,
                    "legacy discovery overlaps upstream test",
                )
                if ext == ".kt":
                    # The compiler PSI validates the inferred package and class in configure().
                    result[str(file.resolve())] = file
                    continue
                unit = Snapshot({file.name: file.read_text()})
                key = (pkg + "." if pkg else "") + label
                if key not in unit.classes:
                    continue
                require(
                    key not in result or result[key] == file,
                    "ambiguous historical suite " + key,
                )
                result[key] = file
    return [result[k] for k in sorted(result)]
