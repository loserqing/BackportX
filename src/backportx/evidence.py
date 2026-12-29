"""Optional, non-promoting diagnostics on compiled candidate tests."""

from collections import Counter
from difflib import SequenceMatcher
from xml.etree import ElementTree as ET
import re

from .model import require
from .verify import command, save, load, cp, typename
from .toolchain import digest, read_lock

AGENT_SHA256 = "47e700ccb0fdb9e27c5241353f8161938f4e53c3561dd35e063c5fe88dc3349b"


def changed_lines(before, after):
    matcher = SequenceMatcher(
        None, before.splitlines(), after.splitlines(), autojunk=False
    )
    return {
        i + 1
        for tag, _, _, lo, hi in matcher.get_opcodes()
        if tag != "equal"
        for i in range(lo, hi)
    }


def coverage(xml, lines):
    found = {}
    for package in ET.parse(xml).findall("package"):
        for source in package.findall("sourcefile"):
            name = (package.get("name") + "/" + source.get("name")).lstrip("/")
            if name not in lines:
                continue
            counts = {
                int(x.get("nr")): int(x.get("ci")) for x in source.findall("line")
            }
            found[name] = dict(
                covered=sorted(n for n in lines[name] if counts.get(n, 0) > 0),
                missed=sorted(n for n in lines[name] if counts.get(n) == 0),
                unmapped=sorted(lines[name] - counts.keys()),
            )
    return dict(files=found, missing=sorted(lines.keys() - found.keys()))


def mutations(xml, lines):
    total = Counter()
    on_delta = Counter()
    for m in ET.parse(xml).findall("mutation"):
        total[m.get("status")] += 1
        package = m.findtext("mutatedClass").rpartition(".")[0].replace(".", "/")
        path = (package + "/" + m.findtext("sourceFile")).lstrip("/")
        if int(m.findtext("lineNumber")) in lines.get(path, ()):
            on_delta[m.get("status")] += 1
    return dict(total=dict(total), changed_lines=dict(on_delta))


def run_evidence(v, d, target, candidate, tools):
    cfg = load(tools)
    root = d / "evidence"
    root.mkdir()

    def paths(name):
        return read_lock((tools.parent / cfg[name]).resolve())

    agent = (tools.parent / cfg["agent"]).resolve()
    require(digest(agent) == AGENT_SHA256, "unexpected JaCoCo agent")
    cli = paths("jacoco")
    pit = paths("pit")
    jar = d / "overlay.jar"
    classes = d / "focus-classes"
    original = load(d / "result.json")
    if original["focus"]["status"] != "COMPLETE" or original["focus"]["exit"] != 0:
        return dict(status="SKIPPED", reason="green focus tests required")
    require(digest(jar) == original["artifact"], "changed candidate")
    require("rebuild" not in v.cfg, "evidence currently requires overlay mode")
    touched = {}
    names = []
    for key, source in candidate.sources.items():
        if source == target.sources.get(key):
            continue
        name = typename(d / "src" / key)
        names.append(name)
        touched[name.replace(".", "/") + ".java"] = changed_lines(
            target.sources.get(key, ""), source
        )
    require(
        names and all(re.fullmatch(r"[\w.$]+", n) for n in names),
        "unsupported coverage target",
    )
    java = v.bin / "java"
    libraries = [jar, *v.libs]
    xml = jacoco(v, root, d, agent, cli, names, jar, libraries, classes)
    result = dict(coverage=coverage(xml, touched), scope=names, status="PARTIAL")
    save(root / "summary.json", result)
    tests = [typename(p) for p in v.cfg["focus"]]
    inputs = [d / "classes", classes, *v.libs, *v.cfg["resources"]]
    require(all("," not in str(p) for p in inputs), "invalid PIT classpath")
    from zipfile import ZipFile

    junit = []
    for p in v.cfg["classpath"]:
        if p.is_file() and p.suffix == ".jar":
            with ZipFile(p) as z:
                if "org/junit/platform/console/ConsoleLauncher.class" in z.namelist():
                    junit.append(p)
    require(len(junit) == 1, "one JUnit standalone required")
    pitxml = root / "mutations.xml"
    rc, _ = command(
        root,
        "pit",
        [
            java,
            "-Xmx512m",
            "-Djava.io.tmpdir=" + str(root),
            "-cp",
            cp(pit + junit),
            "org.pitest.mutationtest.commandline.MutationCoverageReport",
            "--reportDir",
            root,
            "--targetClasses",
            ",".join(names),
            "--targetTests",
            ",".join(tests),
            "--sourceDirs",
            d / "src",
            "--classPath",
            ",".join(map(str, inputs)),
            "--mutableCodePaths",
            d / "classes",
            "--threads",
            "1",
            "--outputFormats",
            "XML",
            "--timestampedReports=false",
        ],
    )
    if rc or not pitxml.is_file():
        result["reason"] = "PIT incomplete, see pit.log"
    else:
        result["mutations"] = mutations(pitxml, touched)
        result["status"] = (
            "COMPLETE" if result["mutations"]["total"] else "NO_MUTATIONS"
        )
    save(root / "summary.json", result)
    return result


def jacoco(v, root, reference, agent, cli, names, jar, libraries, classes):
    """Replay identical JUnit binaries with the pinned agent and CLI."""
    java = v.bin / "java"
    execution = root / "jacoco.exec"
    require(all("," not in str(p) for p in (agent, execution)), "invalid agent path")
    status = v.suite(
        root,
        "focus",
        libraries,
        classes,
        coverage_agent=f"-javaagent:{agent}=destfile={execution},append=false,includes="
        + ":".join(n + "*" for n in names),
    )
    require(
        status["status"] == "COMPLETE"
        and load(root / "focus.json") == load(reference / "focus.json")
        and load(root / "focus-ids.json") == load(reference / "focus-ids.json"),
        "coverage replay differs",
    )
    return coverage_report(root, java, cli, execution, jar)


def coverage_report(root, java, cli, execution, jar):
    """Use the pinned JaCoCo CLI for either a complete suite or a single execution."""
    xml = root / "coverage.xml"
    rc, _ = command(
        root,
        "coverage",
        [
            java,
            "-Xmx512m",
            "-cp",
            cp(cli),
            "org.jacoco.cli.internal.Main",
            "report",
            execution,
            "--classfiles",
            jar,
            "--xml",
            xml,
        ],
    )
    require(not rc and xml.is_file(), "JaCoCo report unavailable")
    return xml
