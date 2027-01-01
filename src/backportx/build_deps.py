"""Recover compile-only inputs for an isolated historical rebuild."""

import re
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

from .model import require
from .toolchain import read_lock
from .verify import command, cp, load, save, sha


def configure(cfg, lock, out):
    lock = lock.resolve(strict=True)
    stamp = sha(lock)
    jars = read_lock(lock)
    require(sha(lock) == stamp, "build dependency lock changed")
    files = [lock, *jars]
    require(
        all(not p.is_relative_to(out.resolve()) for p in files),
        "build dependency inside output",
    )
    cfg["build_deps"] = (lock, stamp, jars)
    cfg["production"].extend(files)


def entries(path):
    with ZipFile(path) as jar:
        names = jar.namelist()
        require(len(names) == len(set(names)), "duplicate dependency entries")
        if "META-INF/MANIFEST.MF" in names:
            manifest = jar.read("META-INF/MANIFEST.MF")
            require(
                not re.search(rb"(?im)^class-path:", manifest),
                "unlocked manifest classpath",
            )
        return {
            re.sub(r"^META-INF/versions/\d+/", "", name)
            for name in names
            if name.endswith(".class")
            and Path(name).name not in ("module-info.class", "package-info.class")
        }


def providers(jars, reference):
    with ZipFile(reference) as jar:
        reserved = {
            re.sub(r"^META-INF/versions/\d+/", "", n)
            for n in jar.namelist()
            if n.endswith(".class")
        }
    index = defaultdict(set)
    for path in jars:
        classes = entries(path)
        require(not (classes & reserved), "dependency shadows reference: " + path.name)
        for name in classes:
            index[name[:-6].replace("/", ".")].add(path)
    return index


def missing(worker, out):
    spec = worker.cfg["rebuild"]
    release = int(worker.cfg["release"])
    code, log = command(
        out,
        "jdeps",
        [
            worker.bin / "jdeps",
            "-J-Duser.language=en",
            "-J-Duser.country=US",
            "--multi-release",
            str(release) if release >= 9 else "base",
            "--missing-deps",
            *(["--class-path", cp(spec["deps"])] if spec["deps"] else []),
            spec["reference"],
        ],
    )
    require(code == 0, "jdeps failed, see jdeps.log")
    return set(re.findall(r"(?m)^\s+\S+\s+->\s+(\S+)\s+not found\s*$", log))


def select(index, needs, diagnostic):
    from .historical_platform import missing_packages

    exact = needs | set(re.findall(r"class file for ([\w.$]+) not found", diagnostic))
    by_package = defaultdict(set)
    gaps = missing_packages(diagnostic)
    for name, jars in index.items():
        package = name.rpartition(".")[0]
        if package in gaps:
            by_package[package].update(jars)
    chosen = set()
    for name in sorted(exact):
        options = index.get(name, set())
        require(len(options) <= 1, "ambiguous dependency for " + name)
        chosen.update(options)
    # A split package alone is insufficient to choose an artifact.
    for options in by_package.values():
        if len(options) == 1:
            chosen.update(options)
    return chosen


def recover(worker, out, code, missing_classes, data):
    """Preserve the failed attempt. Never add dependencies to test/runtime paths."""
    lock, stamp, pool = worker.cfg["build_deps"]
    spec = worker.cfg["rebuild"]
    detail = data["dependency_recovery"] = dict(lock_sha256=stamp, attempts=[])
    require(
        sha(lock) == stamp and read_lock(lock) == pool, "build dependency lock drift"
    )
    index = providers([p for p in pool if p not in spec["deps"]], spec["reference"])
    needs = missing(worker, out)
    detail["unresolved_references"] = sorted(needs - index.keys())
    folder = out
    selected = set()
    while code and not load(folder / "rebuild.json")["bytecode_mismatches"]:
        logs = "\n".join(
            f.read_text(errors="replace") for f in folder.glob("compile*.log")
        )
        added = select(index, needs, logs) - selected
        if not added:
            break
        selected.update(added)
        require(
            all(len(paths & selected) <= 1 for paths in index.values()),
            "duplicate classes in recovered dependencies",
        )
        spec["deps"].extend(p for p in pool if p in added)
        folder = out / ("recovery-" + str(len(detail["attempts"]) + 1))
        folder.mkdir()
        step = dict(
            directory=folder.name,
            added=[dict(file=p.name, sha256=sha(p)) for p in pool if p in added],
        )
        detail["attempts"].append(step)
        code, missing_classes, _ = worker.rebuild(folder)
        step.update(exit=code, missing=len(missing_classes))
        require(worker.fingerprint() == worker.lock, "build dependency drift")
        save(out / "dependency-recovery.json", detail)
    if not code and missing_classes:
        detail["reference_source_files"] = source_hints(worker, folder, missing_classes)
    detail["selected_count"] = len(selected)
    save(out / "dependency-recovery.json", detail)
    return folder, code, missing_classes


def source_hints(worker, folder, missing):
    """Read bounded, diagnostic-only SourceFile hints from the reference binary."""
    return reference_sources(
        worker.bin, folder, worker.cfg["rebuild"]["reference"], missing
    )


def reference_sources(bin_dir, folder, reference, missing):
    names = [n[:-6].replace("/", ".") for n in missing]
    if not 0 < len(names) <= 32 or not all(
        re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", n) for n in names
    ):
        return []
    javap = bin_dir / "javap"
    if not javap.is_file():
        return []
    code, text = command(
        folder,
        "reference-sources",
        [
            javap,
            "-J-Duser.language=en",
            "-J-Duser.country=US",
            "-classpath",
            reference,
            *names,
        ],
    )
    return (
        sorted(set(re.findall(r'^Compiled from "([^"\r\n]+)"', text, re.M)))
        if not code
        else []
    )
