"""Adapters to the JDK, japicmp and a frozen Maven Resolver classpath."""

import hashlib
import os
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .model import require

JAPICMP_SHA = "f2300a8531b68e25b678247874a1eae13a07d6842a4a1236845481fc90c5c6c7"


def japicmp_path():
    return Path(
        os.getenv("BACKPORTX_JAPICMP")
        or Path(sys.prefix) / "share/backportx/japicmp.jar"
    ).resolve()


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def class_release(data):
    require(
        len(data) >= 8 and data[:4] == bytes.fromhex("cafebabe"), "invalid class header"
    )
    return int.from_bytes(data[6:8], "big") - 44


def read_lock(path):
    import json

    data = json.loads(path.read_bytes())
    require(
        isinstance(data, dict) and isinstance(data.get("artifacts"), list),
        "invalid Maven lock",
    )
    require(
        data.get("format") == "backportx-maven-1" and data.get("artifacts"),
        "invalid Maven lock",
    )
    paths = []
    for item in data["artifacts"]:
        jar = (path.parent / item["path"]).resolve()
        require(
            jar.is_file()
            and jar.suffix == ".jar"
            and os.pathsep not in str(jar)
            and digest(jar) == item["sha256"],
            "classpath lock mismatch: " + jar.name,
        )
        paths.append(jar)
    require(len(set(paths)) == len(paths), "duplicate locked artifact")
    return paths


def call_bindings(
    folder,
    snapshot,
    release,
    libs,
    run,
    java,
    compiler=None,
    *,
    fixture_roots=None,
    dispatch=False,
    references=False,
):
    folder.mkdir()
    src = folder / "source"
    for path, text in snapshot.sources.items():
        f = src / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(text.encode())
    if compiler and compiler.resolve() != java.with_name("javac").resolve():
        # Preserve native diagnostics and collect symbols in the very same JDK.
        # The host compiler might lack the target release or resolve different APIs.
        classes = folder / "check"
        classes.mkdir()
        rc, log = run(
            folder,
            "javac",
            [
                compiler,
                "-J-Duser.language=en",
                "-proc:none",
                "-XDrawDiagnostics",
                "--release",
                release,
                "-d",
                classes,
                "-sourcepath",
                "",
                "-encoding",
                "UTF-8",
                "-classpath",
                os.pathsep.join(map(str, libs)),
                *sorted(src.rglob("*.java")),
            ],
        )
        errors = []
        for line in log.splitlines():
            if "compiler.err." in line:
                key = line.split("compiler.err.", 1)[1].split(":")[0]
                errors.append("ERROR\t-\tcompiler.err." + key + "\t" + line)
        if rc:
            return dict(status="UNRESOLVED", errors=errors[:30])
        java = compiler.resolve().with_name("java")
        if not java.is_file() or not os.access(java, os.X_OK):
            return dict(status="COMPILED_WITHOUT_BINDINGS", errors=[])
        probe_log = "bindings"
    else:
        probe_log = "javac"
    rc, log = run(
        folder,
        probe_log,
        [
            java,
            "-Xmx512m",
            *(["-Dbackportx.dispatch=true"] if dispatch else []),
            *(["-Dbackportx.references=true"] if references else []),
            Path(__file__).with_name("Calls.java"),
            release,
            os.pathsep.join(map(str, libs)),
            src,
            *(
                [os.pathsep.join(map(str, fixture_roots))]
                if fixture_roots is not None
                else []
            ),
        ],
    )
    rows = log.splitlines()
    if rc or not rows or rows[-1] != "OK":
        return dict(
            status="UNRESOLVED" if not rc else "TOOL_ERROR",
            errors=[line for line in rows if line.startswith("ERROR\t")][:30],
        )
    declarations = {
        f"{m.path}:{m.node.start_byte}": key for key, m in snapshot.members.items()
    }
    bindings = {}
    methods = {}
    constructors = {}
    extra = {"inherited": {}, "overrides": {}} if dispatch else {}
    if references:
        extra["references"] = {}
    for line in rows:
        if references and line.startswith("REF\t"):
            _, site, qualified, identity = line.split("\t")
            extra["references"][site] = (qualified, identity)
            continue
        if dispatch and line.startswith(("INHERITED\t", "OVERRIDES\t")):
            kind, signature, owner = line.split("\t")
            origins = extra[kind.lower()].setdefault(signature, [])
            if owner not in origins:
                origins.append(owner)
            continue
        if line.startswith(("METHOD\t", "CTOR\t")):
            _, where, desc = line.split("\t")
            if where in declarations:
                dest = constructors if line.startswith("CTOR\t") else methods
                dest[declarations[where]] = desc
            continue
        if fixture_roots is not None and line.startswith("FIELD\t"):
            _, site, key, kind = line.split("\t", 3)
            bindings[site] = dict(
                declaration=key if key in snapshot.members else None,
                signature=key + ":" + kind,
            )
            continue
        if not line.startswith("CALL\t"):
            continue
        _, site, where, signature = line.split("\t", 3)
        bindings[site] = dict(declaration=declarations.get(where), signature=signature)
    return dict(
        status="OK", calls=bindings, methods=methods, constructors=constructors, **extra
    )


def owner(n, roots):
    stem = n[:-6]
    while stem not in roots:
        if "$" not in stem:
            return None
        stem = stem.rsplit("$", 1)[0]
    return stem


def old_classes(libs, names, *, additions=()):
    """Take the exact affected top-level classes and their nested classes, in classpath order."""
    wanted = {name.replace(".", "/") for name in names}
    found = {}
    for lib in libs:
        if not wanted:
            break
        if lib.is_dir():
            for name in list(wanted):
                file = lib / (name + ".class")
                if not file.is_file():
                    continue
                for f in [file, *sorted(file.parent.glob(file.stem + "$*.class"))]:
                    found[f.relative_to(lib).as_posix()] = f.read_bytes()
                wanted.remove(name)
        else:
            with zipfile.ZipFile(lib) as jar:
                paths = set(jar.namelist())
                owned = {name for name in wanted if name + ".class" in paths}
                for entry in paths:
                    if entry.startswith("META-INF/versions/") and entry.endswith(
                        ".class"
                    ):
                        require(
                            owner(entry.split("/", 3)[-1], owned) is None,
                            "multi-release target needs review",
                        )
                for n in sorted(paths):
                    if n.endswith(".class") and owner(n, owned) is not None:
                        found[n] = jar.read(n)
                wanted -= owned
    expected = {n.replace(".", "/") for n in additions}
    require(expected <= wanted, "new source shadows existing bytecode")
    wanted -= expected
    require(not wanted, "missing original class: " + ", ".join(sorted(wanted)))
    return found


def compare(folder, libs, names, jar, tool, jvm, run, java, *, additions=()):
    """The comparator sees two matching slices, never a full JAR vs a partial overlay."""
    original = old_classes(libs, names, additions=additions)
    prefix = {n.replace(".", "/") for n in names}
    with zipfile.ZipFile(jar) as z:
        current = {n: z.read(n) for n in z.namelist() if n.endswith(".class")}
    old = folder / "original.jar"
    new = folder / "comparison.jar"
    with zipfile.ZipFile(old, "w") as z:
        for n, data in original.items():
            z.writestr(n, data)
    with zipfile.ZipFile(new, "w") as z:
        for n, data in current.items():
            if owner(n, prefix) is not None:
                z.writestr(n, data)
    changes = []
    for n, data in current.items():
        was = original.get(n, original.get((owner(n, prefix) or "") + ".class"))
        earlier = class_release(was) if was else None
        now = class_release(data)
        if (jvm and now > jvm) or (earlier and now > earlier):
            changes.append(dict(file=n, before=earlier, after=now))
    status = "OK"
    if jvm and any(x["after"] > jvm for x in changes):
        status = "JVM_INCOMPATIBLE"
    elif not jvm and changes:
        status = "JVM_REVIEW"
    xml = folder / "japicmp.xml"
    cp = os.pathsep.join(map(str, libs))
    rc, _ = run(
        folder,
        "japicmp",
        [
            java,
            "-Xmx512m",
            "-jar",
            tool,
            "-o",
            old,
            "-n",
            new,
            "-a",
            "protected",
            "-m",
            "--old-classpath",
            cp,
            "--new-classpath",
            cp,
            "--xml-file",
            xml,
            "--error-on-source-incompatibility",
            "--error-on-binary-incompatibility",
        ],
    )
    incompatible = []
    api = "UNKNOWN"
    if xml.is_file():
        doc = ET.parse(xml)
        for item in doc.findall("./classes/class"):
            if "false" in (item.get("binaryCompatible"), item.get("sourceCompatible")):
                incompatible.append(item.get("fullyQualifiedName"))
        if incompatible:
            api = "CHANGED"
        elif rc == 0 and doc.getroot().tag == "japicmp":
            api = "OK"
    return dict(
        api=api,
        exit=rc,
        changed=incompatible,
        bytecode=status,
        target_jvm=jvm,
        versions=changes,
    )


def resolve_maven(args, folder, bin_dir, run):
    import re

    home = args.maven_home.resolve()
    repo = args.repository.resolve()
    lib = home / "lib"
    require(
        list(lib.glob("maven-resolver-api-1.9.*.jar"))
        and list(lib.glob("maven-core-3.9.*.jar")),
        "expected Maven 3.9.x with Resolver 1.9.x",
    )
    for gav in args.coordinates:
        require(
            re.fullmatch(r"[\w-]+(?:\.[\w-]+)*:[\w-][\w.-]*:[\w][\w.+-]*", gav)
            and ".." not in gav
            and not gav.endswith(("-SNAPSHOT", ":LATEST", ":RELEASE")),
            "expected fixed group:artifact:version",
        )
    require(args.online or repo.is_dir(), "offline Maven cache missing")
    require(
        os.pathsep not in str(repo) and os.pathsep not in str(lib),
        "invalid repository or Maven path",
    )
    rc, log = run(
        folder,
        "resolver",
        [
            bin_dir / "java",
            "-Xmx512m",
            "-Doffline=" + str(not args.online).lower(),
            "-cp",
            lib / "*",
            Path(__file__).with_name("Resolve.java"),
            repo,
            *args.coordinates,
        ],
    )
    require(rc == 0, "Maven resolution failed, see resolver.log")
    items = []
    for line in log.splitlines():
        if not line.startswith("ARTIFACT\t"):
            continue
        _, gav, file = line.split("\t", 2)
        jar = Path(file).resolve()
        require(
            jar.is_relative_to(repo) and jar.is_file() and jar.suffix == ".jar",
            "unexpected artifact",
        )
        items.append(dict(coordinate=gav, path=str(jar), sha256=digest(jar)))
    require(items, "empty Maven resolution")
    return dict(
        format="backportx-maven-1",
        scope="runtime",
        roots=args.coordinates,
        artifacts=items,
    )
