"""Optional Kotlin/JVM tests for the Java verifier. Production inputs stay Java."""

import base64
import os
from dataclasses import dataclass
from pathlib import Path

from .model import digest, require
from .toolchain import digest as sha


@dataclass(frozen=True)
class TestSources:
    sources: dict[str, str]

    @property
    def id(self):
        return digest(self.sources)


def configure(raw, base, cfg):
    paths = raw.get("kotlin_compiler", [])
    require(
        isinstance(paths, list) and all(isinstance(p, str) for p in paths),
        "expected kotlin_compiler JAR list",
    )
    jars = [(base / p).resolve() for p in paths]
    require(
        all(
            p.is_file()
            and p.suffix == ".jar"
            and not any(c in str(p) for c in ("*", "\n", os.pathsep))
            for p in jars
        ),
        "invalid Kotlin compiler classpath",
    )
    if jars:
        cfg["kotlin_compiler"] = jars
        cfg["production"].extend([*jars, Path(__file__).with_name("KotlinTests.java")])
    require(
        jars
        or not any(
            f.suffix == ".kt"
            for label in ("support", "legacy", "focus", "control")
            for f in cfg[label]
        ),
        "Kotlin tests require trusted kotlin_compiler JARs",
    )


def compile_tests(v, folder, label, files, out, libs):
    from .verify import cp, command

    jars = v.cfg.get("kotlin_compiler")
    require(jars, "Kotlin tests require trusted kotlin_compiler JARs")
    support = v.baseline / "support"
    return command(
        folder,
        label + "-kotlin",
        [
            v.bin / "java",
            "-Xmx512m",
            "-Dfile.encoding=UTF-8",
            "-cp",
            cp(jars),
            "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler",
            "-no-stdlib",
            "-no-reflect",
            "-jvm-target",
            "17",
            "-java-parameters",
            "-classpath",
            cp(libs),
            "-d",
            out,
            *([f"-Xfriend-paths={support}"] if support in libs else []),
            *[f"-Xjava-source-roots={p}" for p in v.cfg["sources"]],
            *files,
        ],
    )[0]


def index(v, files, folder):
    """Freeze declarations before observing JUnit results. PSI uses UTF-16 offsets."""
    from .verify import cp, command, save

    files = sorted({p for p in files if p.suffix == ".kt"})
    if not files:
        return {}
    jars = v.cfg.get("kotlin_compiler")
    require(jars, "Kotlin tests require trusted kotlin_compiler JARs")
    folder.mkdir()
    helper = Path(__file__).with_name("KotlinTests.java")
    rc, _ = command(
        folder,
        "compile",
        [v.bin / "javac", "-proc:none", "-classpath", cp(jars), "-d", folder, helper],
    )
    require(not rc, "cannot compile Kotlin PSI reader")
    records = {p: dict(sha256=sha(p), tests={}) for p in files}
    rc, output = command(
        folder,
        "psi",
        [v.bin / "java", "-Xmx384m", "-cp", cp([folder, *jars]), "KotlinTests", *files],
    )
    require(not rc, "Kotlin test discovery failed, see psi.log")

    def decode(s):
        return base64.b64decode(s, validate=True).decode()

    for row in output.splitlines():
        if not row.startswith("TEST\t"):
            continue
        _, i, owner, method, start, end, close, text = row.split("\t")
        owner, method, source = map(decode, (owner, method, text))
        key = owner + "#" + method + "()"
        tests = records[files[int(i)]]["tests"]
        require(
            key not in tests and "#" not in method, "ambiguous Kotlin method: " + key
        )
        line = (
            files[int(i)]
            .read_text()
            .encode("utf-16-le")[: 2 * int(start)]
            .decode("utf-16-le")
            .count("\n")
        )
        tests[key] = dict(
            start=int(start),
            end=int(end),
            close=int(close),
            lines=[line, line + source.count("\n")],
            digest=digest(source),
        )
    for path, rec in records.items():
        require(
            sha(path) == rec["sha256"] and rec["tests"],
            "no stable Kotlin test declarations in " + path.name,
        )
    save(folder / "declarations.json", {str(p): r for p, r in records.items()})
    return records


def declarations(records, files):
    found = {}
    for p in files:
        if p.suffix != ".kt":
            continue
        require(
            p in records and sha(p) == records[p]["sha256"],
            "unindexed or modified Kotlin test",
        )
        for k, row in records[p]["tests"].items():
            require(k not in found, "duplicate Kotlin test " + k)
            found[k] = row
    return found


def extend_plan(records, control, focus):
    from .precision import plan

    def java_files(paths):
        return [p for p in paths if p.suffix == ".java"]

    a, b = java_files(control), java_files(focus)
    if a or b:
        result = plan(a, b)
        require(
            result["status"] in ("READY", "NO_CHANGED_TEST"),
            "unresolved Java portion of mixed test plan",
        )
    else:
        result = dict(
            intent={},
            methods={},
            targets={},
            unchanged=[],
            removed=[],
            sources=[],
            matched_helpers={},
        )
    old, new = (declarations(records, paths) for paths in (control, focus))
    result["sources"].extend(
        digest([records[p]["sha256"] for p in paths if p.suffix == ".kt"])
        for paths in (control, focus)
    )
    result["removed"].extend(sorted(old.keys() - new.keys()))
    for k, row in new.items():
        require(k[:-2] not in result["methods"], "ambiguous JVM test method")
        result["methods"][k[:-2]] = [k]
        if k in old and old[k]["digest"] == row["digest"]:
            result["unchanged"].append(k)
        else:
            op = "modified" if k in old else "added"
            result["targets"][k] = op
            result["intent"][k] = dict(
                change=op,
                method_digest=row["digest"],
                before=[],
                after=[],
                calls_added=[],
            )
    result["status"] = "READY" if result["targets"] else "NO_CHANGED_TEST"
    result["kotlin"] = sorted(new)
    return result


def isolate(v, plan, files, root):
    """Remove only unrelated annotated functions and re-index the resulting Kotlin."""
    from .witness import isolate as java_slice

    source = {}
    keep = set(plan["targets"])
    kotlin_keys = set(plan["kotlin"])
    java_keys = keep - kotlin_keys
    if java_keys:
        source.update(
            java_slice(
                dict(plan, targets=java_keys), [p for p in files if p.suffix == ".java"]
            ).sources
        )
    for i, p in enumerate(files):
        if p.suffix != ".kt":
            continue
        methods = declarations(v.kotlin_index, [p])
        if not keep.intersection(methods):
            continue
        text = p.read_text().encode("utf-16-le")
        for k, row in sorted(
            methods.items(), key=lambda item: item[1]["start"], reverse=True
        ):
            lo, hi = row["start"] * 2, row["end"] * 2
            require(
                digest(text[lo:hi].decode("utf-16-le")) == row["digest"],
                "Kotlin source span mismatch",
            )
            if k not in keep:
                text = text[:lo] + text[hi:]
        source[f"{i}/{p.name}"] = text.decode("utf-16-le")
    from .testport import write_sources

    selected = write_sources(root / "tests", TestSources(source))
    records = index(v, selected, root / "kotlin")
    actual = declarations(records, selected)
    require(
        set(actual) == keep.intersection(kotlin_keys)
        and all(
            plan["intent"][k]["method_digest"] == row["digest"]
            for k, row in actual.items()
        ),
        "Kotlin target slice drift",
    )
    v.kotlin_index.update(records)
    return selected, digest(source)


def observed(declared, ids):
    """Require evidence for each annotated test, including backtick names."""
    missing = []
    for key in declared:
        stem = key[:-2]
        if not any(
            uid
            and (
                case == stem
                or case.startswith(stem + "(")
                or case.startswith(stem + "[")
            )
            for case, uid in ids.items()
        ):
            missing.append(key)
    return sorted(missing)


def project(v, plan):
    """Apply only changed test declarations to a matching historical Kotlin fixture."""
    old = declarations(v.kotlin_index, v.cfg["legacy"])
    previous = declarations(v.kotlin_index, v.cfg["control"])
    moves = {}
    for p in v.cfg["focus"]:
        for k, row in declarations(v.kotlin_index, [p]).items():
            if k not in plan["targets"]:
                continue
            text = (
                p.read_text()
                .encode("utf-16-le")[2 * row["start"] : 2 * row["end"]]
                .decode("utf-16-le")
            )
            require(
                digest(text) == plan["intent"][k]["method_digest"],
                "changed Kotlin target",
            )
            if k in old:
                require(
                    k in previous and previous[k]["digest"] == old[k]["digest"],
                    "divergent Kotlin fixture",
                )
            moves[k] = text
    sources = {}
    for i, p in enumerate(v.cfg["legacy"]):
        if p.suffix != ".kt":
            continue
        methods = declarations(v.kotlin_index, [p])
        owners = {k.split("#")[0]: r["close"] for k, r in methods.items()}
        edits = []
        for key in sorted(list(moves)):
            owner = key.split("#")[0]
            if owner not in owners:
                continue
            text = moves.pop(key)
            if key in methods:
                row = methods[key]
                edits.append((row["start"], row["end"], text))
            else:
                pos = owners[owner]
                edits.append((pos, pos, "\n" + text + "\n"))
        data = p.read_text().encode("utf-16-le")
        for start, end, text in sorted(edits, reverse=True):
            data = data[: 2 * start] + text.encode("utf-16-le") + data[2 * end :]
        sources[f"kotlin-{i}/{p.name}"] = data.decode("utf-16-le")
    require(not moves, "missing historical Kotlin fixture")
    return sources
