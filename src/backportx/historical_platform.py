"""Separate build API from bytecode target for a diagnostic historical replay."""

from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .audit_environment import locate
from .behavior import repeated
from .historical_audit import bytecode, ERRORS
from .model import require
from .precision import suite
from .toolchain import class_release, compare, read_lock
from .verify import command, cp, load, save, sha


def build_api(manifest, target):
    # Only the main manifest section describes the whole build.
    levels = set()
    for line in manifest.splitlines():
        if not line:
            break
        m = re.fullmatch(
            r"Build-Jdk(?:-Spec)?:\s*(?:1\.)?(\d+)(?:[._+\-][\w.+\-]+)?", line, re.I
        )
        if m:
            levels.add(int(m[1]))
    require(len(levels) == 1, "absent or conflicting build JDK metadata")
    api = levels.pop()
    require(6 <= target < api <= 8, "unsupported historical profile")
    return api


def platform_jar(db, api, dest):
    """Use JDK-supplied signatures only, never host runtime or application classes."""
    seen = set()
    with ZipFile(db) as src, ZipFile(dest, "x") as out:
        for path in sorted(src.namelist()):
            versions, _, item = path.partition("/")
            if str(api) not in versions or not item.endswith(".sig"):
                continue
            # Recent JDKs group signatures by module, earlier ones by package.
            if "." in item.split("/")[0]:
                item = item.partition("/")[2]
            if item == "module-info.sig":
                continue
            name = item[:-4] + ".class"
            require(
                name not in seen and ".." not in name and not name.startswith("/"),
                "ambiguous platform signature",
            )
            seen.add(name)
            out.writestr(name, src.read(path))
    require("java/lang/Object.class" in seen, "build platform unavailable")


def missing_packages(text):
    return set(re.findall(r"error: package ([\w.]+) does not exist", text)) | {
        n.rpartition(".")[0]
        for n in re.findall(r"class file for ([\w.$]+) not found", text)
    }


def additional(reference, packages, lock, used):
    """Intersect javac gaps with declared Maven dependencies and a trusted lock."""
    if not lock or not packages:
        return []
    with ZipFile(reference) as z:
        poms = [
            p
            for p in z.namelist()
            if p.startswith("META-INF/maven/") and p.endswith("/pom.xml")
        ]
        require(len(poms) == 1, "ambiguous embedded build metadata")
        pom = ET.fromstring(z.read(poms[0]))
    declared = {}
    for dep in pom.findall("./{*}dependencies/{*}dependency"):
        if dep.findtext("{*}scope", "compile") not in ("compile", "provided"):
            continue
        coord = (dep.findtext("{*}groupId"), dep.findtext("{*}artifactId"))
        require(coord not in declared, "duplicate declared dependency")
        declared[coord] = dep.findtext("{*}version")
    matches = {}
    for item, path in zip(load(lock)["artifacts"], read_lock(lock), strict=True):
        parts = item["coordinate"].split(":")
        coord = tuple(parts[:2])
        if (
            coord not in declared
            or path in used
            or len(parts) != 4
            or parts[2] != "jar"
        ):
            continue
        version = declared[coord]
        if version and not version.startswith("${") and version != parts[-1]:
            continue
        with ZipFile(path) as z:
            provided = {
                p.rpartition("/")[0].replace("/", ".")
                for p in z.namelist()
                if p.endswith(".class")
            }
        for package in packages & provided:
            require(package not in matches, "ambiguous locked package: " + package)
            matches[package] = path
    selected = sorted(set(matches.values()))
    with ZipFile(reference) as z:
        names = {p for p in z.namelist() if p.endswith(".class")}
    for path in selected:
        with ZipFile(path) as z:
            require(
                names.isdisjoint(z.namelist()), "compile dependency shadows reference"
            )
    return selected


def inventory(reference, classes):
    with ZipFile(reference) as z:
        expected = {
            p: class_release(z.read(p))
            for p in z.namelist()
            if p.endswith(".class") and not p.startswith("META-INF/")
        }
    actual = {
        f.relative_to(classes).as_posix(): class_release(f.read_bytes())
        for f in classes.rglob("*.class")
    }
    require(
        expected and expected == actual, "class or bytecode-version inventory drift"
    )
    return sorted(actual)


def diagnose(v, target, lock):
    source = v.root / "historical-environment"
    if not (source / "rebuild.json").is_file() or v.reconstruction is not None:
        return
    root = v.root / "platform-replay"
    root.mkdir()
    data = dict(status="BLOCKED", diagnostic_only=True, accepted=False)
    try:
        _, reference = locate(v, target)
        spec = load(source / "rebuild.json")
        release = int(spec["release"])
        with ZipFile(reference) as jar:
            api = build_api(jar.read("META-INF/MANIFEST.MF").decode(), release)
        db = v.compiler.resolve().parent.parent / "lib/ct.sym"
        require(
            sha(reference) == v.rebuild_info["reference"] and db in v.cfg["production"],
            "unlocked build inputs",
        )
        data.update(
            target=release, build_api=api, platform=sha(db), reference=sha(reference)
        )
        boot = root / "signatures.jar"
        platform_jar(db, api, boot)
        files = sorted((source / "production").rglob("*.java"))

        def unchanged():
            return {
                f.relative_to(source / "production").as_posix(): sha(f) for f in files
            } == spec["source_sha"]

        require(files and unchanged(), "source drift")
        deps = [Path(p) for p in spec["classpath"]]
        require(
            deps == [p for p in v.cfg["classpath"] if p != reference], "classpath drift"
        )
        gaps = missing_packages((source / "compile.log").read_text())
        if lock and gaps:
            data["dependency_lock"] = sha(lock)
        extra = additional(reference, gaps, lock, deps)
        if lock and gaps:
            require(sha(lock) == data["dependency_lock"], "dependency lock drift")
        data["compile_only"] = {str(p): sha(p) for p in extra}
        data["missing_before"] = sorted(gaps)
        classes = root / "classes"
        classes.mkdir()
        rc, log = command(
            root,
            "compile",
            [
                v.compiler,
                "-J-Duser.language=en",
                "-J-Duser.country=US",
                "-J-Xmx448m",
                "-proc:none",
                "-encoding",
                "UTF-8",
                "-source",
                str(release),
                "-target",
                str(release),
                "-bootclasspath",
                boot,
                "-sourcepath",
                "",
                "-classpath",
                cp([*deps, *extra]),
                "-d",
                classes,
                *files,
            ],
        )
        data.update(exit=rc, missing_after=sorted(missing_packages(log)))
        require(not rc, "historical platform compile failed")
        names = inventory(reference, classes)
        data["classes"] = len(names)
        artifact = root / "module.jar"
        with ZipFile(artifact, "x") as z:
            for name in names:
                z.write(classes / name, name)
        owners = [
            p[:-6].replace("/", ".")
            for p in names
            if "$" not in p
            and not p.endswith(("package-info.class", "module-info.class"))
        ]
        check = data["compatibility"] = compare(
            root,
            [reference, *deps, *extra],
            owners,
            artifact,
            v.cfg["japicmp"],
            release,
            command,
            v.bin / "java",
        )
        require(check["api"] == check["bytecode"] == "OK", "API comparison incomplete")
        libs = [classes if p == reference else p for p in v.libs]
        require(classes in libs, "reference missing from runtime")
        locked = bytecode(classes)
        suites = data["suites"] = {}
        baseline = load(v.baseline / "result.json")
        for label in ("legacy", "control", "focus"):
            tests = v.baseline / (label + "-classes")
            if baseline.get(label, {}).get("status") != "COMPLETE":
                suites[label] = "UNAVAILABLE"
                continue
            original = suite(v.baseline, label)
            prior = bytecode(tests)
            require(
                original == suite(v.root / "acceptance/original", label),
                "unstable reference",
            )
            observed = repeated(v, root / label, label, libs, tests)
            require(
                observed == original and bytecode(tests) == prior,
                "historical behavior drift: " + label,
            )
            suites[label] = len(original)
        require(
            unchanged()
            and bytecode(classes) == locked
            and all(sha(p) == data["compile_only"][str(p)] for p in extra),
            "rebuild drift",
        )
        require(isinstance(suites["legacy"], int), "missing legacy comparison")
        data["status"] = (
            "REPLAYED" if "UNAVAILABLE" not in suites.values() else "PARTIAL"
        )
    except ERRORS + (TypeError,) as exc:
        data["reason"] = str(exc)[:220]
    require(v.fingerprint() == v.lock, "historical input drift")
    save(root / "report.json", data)
    return data
