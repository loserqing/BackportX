"""Preflight a historical module and bind an explicitly trusted full release."""

import re
from zipfile import BadZipFile, ZipFile

from . import native_build
from .audit_environment import locate
from .build_deps import reference_sources
from .history import top_level_classes
from .model import require
from .verify import load, save, sha


def inspect_sources(v, module, reference):
    """File names from bytecode are hints. Only a real rebuild proves coverage."""
    with ZipFile(reference) as jar:
        names = top_level_classes(jar.namelist())
    main = module / "src/main"
    candidates = sorted(
        n for n in names if not (main / "java" / (n[:-6] + ".java")).is_file()
    )
    hints = reference_sources(v.bin, v.root, reference, candidates)
    present = {p.name for p in main.rglob("*") if p.is_file() and not p.is_symlink()}
    missing = sorted(set(hints) - present)
    return {
        "status": "SOURCE_GAPS"
        if missing
        else "UNRESOLVED"
        if candidates and not hints
        else "NO_OBVIOUS_GAPS",
        "reference_sha256": sha(reference),
        "expected": len(names),
        "unmapped_java_classes": candidates,
        "source_hints": hints,
        "missing_source_files": missing,
        "source_sets": sorted(p.name for p in main.iterdir() if p.is_dir()),
    }


def builder(root, tools):
    """Read wrapper metadata without executing a wrapper or downloading anything."""
    gradle = any(
        (root / p).is_file()
        for p in (
            "settings.gradle",
            "settings.gradle.kts",
            "build.gradle",
            "build.gradle.kts",
        )
    )
    maven = (root / "pom.xml").is_file()
    require(gradle != maven, "need a unique Maven or Gradle root")
    if gradle:
        wrapper, dist, name = (
            "gradle/wrapper/gradle-wrapper.properties",
            "gradle",
            "gradle",
        )
    else:
        wrapper, dist, name = (
            ".mvn/wrapper/maven-wrapper.properties",
            "apache-maven",
            "mvn",
        )
    path = root / wrapper
    if path.is_file():
        versions = re.findall(
            r"(?m)^\s*distributionUrl\s*=.*/"
            + dist
            + r"-([0-9][\w.\-]*)-(?:bin|all)\.(?:zip|tar\.gz)\s*$",
            path.read_text(),
        )
        require(len(versions) == 1, "unsupported wrapper distribution")
        matches = [tools / f"{dist}-{versions[0]}" / "bin" / name]
    else:
        matches = list(tools.glob(dist + "-*/bin/" + name))
    require(
        len(matches) == 1
        and matches[0].is_file()
        and matches[0].resolve().is_relative_to(tools),
        "missing or ambiguous local build tool for wrapper",
    )
    return matches[0]


def match_module(root, original):
    frozen = native_build.inventory(original / "src/main")
    java = {k: v for k, v in frozen.items() if k.startswith("java/")}
    require(java, "missing historical Java sources")
    matches = []
    for source in root.rglob("src/main/java"):
        if not source.is_dir() or source.is_symlink():
            continue
        # Avoid digesting unrelated modules.
        if not (source.parent / next(iter(java))).is_file():
            continue
        full = native_build.inventory(source.parent)
        if {k: v for k, v in full.items() if k.startswith("java/")} == java and all(
            full.get(k) == v for k, v in frozen.items()
        ):
            matches.append(source.parents[2])
    require(
        len(matches) == 1,
        "full release must uniquely match all frozen production files and the exact Java tree",
    )
    return matches[0]


def prepare(v, target, manifest):
    """Use the full release exclusively for the supplemental historical builder."""
    record = {}
    try:
        module, jar = locate(v, target)
        record.update(inspect_sources(v, module, jar))
        if manifest is None:
            return
        raw = load(manifest)
        require(
            isinstance(raw, dict)
            and set(raw)
            == {"root", "tools", "cache", "source_sha256", "reference_sha256"}
            and all(isinstance(x, str) and x for x in raw.values()),
            "invalid restore manifest",
        )
        require(
            raw["reference_sha256"] == record["reference_sha256"],
            "restore reference drift",
        )
        root, tools, cache = [
            (manifest.parent / raw[k]).resolve(strict=True)
            for k in ("root", "tools", "cache")
        ]
        require(
            root.is_dir() and tools.is_dir() and not tools.is_relative_to(root),
            "separate release and tool roots required",
        )
        restored = match_module(root, module)
        tool = builder(root, tools)
        spec = native_build.from_paths(
            root, restored, tool.resolve(), cache, v.root.parent
        )
        require(spec["source_hash"] == raw["source_sha256"], "restore source drift")
        record["restoration"] = {
            "module": spec["module"].as_posix(),
            "source_sha256": spec["source_hash"],
            "distribution": tool.parents[1].name,
        }
        v.cfg["native"] = spec
        v.cfg["restored_module"] = restored
        v.cfg["production"].extend([manifest, tool.resolve(), module / "src/main", jar])
    except (OSError, ValueError, KeyError, BadZipFile) as exc:
        record.update(status="UNAVAILABLE", reason=str(exc)[:220])
        if manifest is not None:
            raise
    finally:
        save(v.root / "source-check.json", record)
        v.source_check = record
