"""Prepare ordinary verification files. Never execute project code or approve a patch."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import BadZipFile, ZipFile, is_zipfile

from .delivery import select_release
from .evidence import AGENT_SHA256
from .model import Snapshot, read_sources, require
from .port import align
from .setup_tools import home, JUNIT_SHA
from .toolchain import JAPICMP_SHA, digest, japicmp_path, read_lock
from .verify import jdk, load, settings


def commands(sub):
    setup = sub.add_parser(
        "setup", help="install pinned verification tools in this Python environment"
    )
    source = setup.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--download", action="store_true", help="fetch missing tools from Maven Central"
    )
    source.add_argument(
        "--from-dir",
        type=Path,
        help="offline: directory with japicmp.jar and junit.jar",
    )
    setup.add_argument(
        "--coverage",
        action="store_true",
        help="also install JaCoCo agent and CLI for historical acceptance",
    )
    doctor = sub.add_parser(
        "doctor", help="check Git/JDK, optionally check verification inputs"
    )
    doctor.add_argument(
        "--verify",
        type=Path,
        nargs="?",
        const=True,
        metavar="CONFIG",
        help="require verification tools or check a specific environment JSON",
    )
    doctor.add_argument(
        "--target-coverage",
        type=Path,
        help="check a JaCoCo manifest and its locked dependencies",
    )
    init = sub.add_parser(
        "init", help="prepare verification JSON and a command without running any tests"
    )
    for role in ("before", "after", "target"):
        init.add_argument(
            "--" + role,
            type=Path,
            required=True,
            help="Java module or production source directory",
        )
    init.add_argument(
        "--classes",
        type=Path,
        help="old JAR or compiled classes (default: Maven or Gradle output)",
    )
    init.add_argument(
        "--dependency",
        type=Path,
        action="append",
        default=[],
        help="additional trusted classpath entry, repeatable",
    )
    init.add_argument(
        "--classpath-file",
        type=Path,
        help="one platform-separated classpath line, relative to its file",
    )
    init.add_argument(
        "--junit",
        type=Path,
        help="JUnit Console standalone (default: installed by setup)",
    )
    for key, label in (
        ("legacy", "old branch"),
        ("focus", "upstream after"),
        ("control", "upstream before"),
    ):
        init.add_argument(
            "--" + key,
            type=Path,
            action="append",
            help=label + " test Java file, repeatable",
        )
    init.add_argument(
        "--release",
        default="auto",
        help="Java release for production, default: auto from binaries",
    )
    init.add_argument("--config", type=Path, default=Path("environment.json"))
    init.add_argument(
        "--out",
        type=Path,
        default=Path("out/verified"),
        help="future port output, must be unused",
    )
    init.add_argument(
        "--historical-acceptance",
        action="store_true",
        help="prepare the stricter check with setup --coverage",
    )


def verify_coverage(path):
    require(
        path.is_file(),
        f"Missing coverage manifest: {path}. Run backportx setup --download --coverage.",
    )
    data = load(path)
    require(
        digest(path.parent / data["agent"]) == AGENT_SHA256,
        "Unexpected JaCoCo agent checksum",
    )
    read_lock(path.parent / data["jacoco"])


def check_tools(config=None, coverage=None):
    require(shutil.which("git"), "Install Git and put it on PATH.")
    print("JDK:", jdk())
    tool = config["japicmp"] if config else japicmp_path()
    require(
        tool.is_file() and digest(tool) == JAPICMP_SHA,
        f"Missing or unverified japicmp: {tool}. Run backportx setup --download and check BACKPORTX_JAPICMP or the config override.",
    )
    libs = config["classpath"] if config else [home() / "junit.jar"]
    launcher = "org/junit/platform/console/ConsoleLauncher.class"
    has_junit = False
    if config:
        require(config["focus"], "Supply upstream tests under focus.")
        require(
            config["legacy"] or config["sources"],
            "Supply legacy tests or a test source root.",
        )
        if not config["control"]:
            print(
                "Note: no control tests. Upstream before/after assertion attribution is limited."
            )
    for lib in libs:
        if lib == (home() / "junit.jar").resolve():
            require(
                lib.is_file() and digest(lib) == JUNIT_SHA,
                f"Missing or unverified JUnit: {lib}. Check the file or run backportx setup --download.",
            )
        if lib.is_dir():
            has_junit |= (lib / launcher).is_file()
        else:
            require(
                is_zipfile(lib),
                f"Missing or invalid classpath archive: {lib}. For JUnit, run backportx setup --download.",
            )
            with ZipFile(lib) as archive:
                has_junit |= launcher in archive.namelist()
    require(
        has_junit,
        "JUnit ConsoleLauncher missing from classpath. Add the JUnit Console standalone JAR.",
    )
    if coverage:
        verify_coverage(coverage)
    print("Tool and path checks passed. Project code and tests have not run.")


def module(path):
    main = path / "src/main/java"
    if main.is_dir():
        return main, path / "src/test/java"
    require(path.is_dir() and any(path.rglob("*.java")), f"No Java sources in {path}")
    require(
        not any(path.rglob("src/main/java")), f"Choose one Java module below {path}"
    )
    return path, None


def infer_tests(roots):
    require(
        all(roots),
        "For plain source directories supply --focus and --legacy, plus --control when available.",
    )
    before, after, old = roots
    files = [
        {p.relative_to(root): p for p in root.rglob("*.java")}
        for root in (before, after)
    ]
    left, right = files
    changed = sorted(
        key
        for key in left.keys() | right.keys()
        if key not in left
        or key not in right
        or left[key].read_bytes() != right[key].read_bytes()
    )
    require(
        len(changed) == 1,
        f"Found {len(changed)} changed test files. Select --focus, --legacy and --control explicitly.",
    )
    key = changed[0]
    require(
        key in left
        and key in right
        and (old / key).is_file()
        and key.stem.endswith(("Test", "Tests", "TestCase")),
        f"Cannot infer three matching test files for {key}. Specify --focus, --legacy and optionally --control.",
    )
    return [right[key]], [old / key], [left[key]]


def old_binary(args):
    if args.classes:
        return args.classes
    choices = [
        args.target / name for name in ("target/classes", "build/classes/java/main")
    ]
    found = [p for p in choices if p.is_dir() and any(p.rglob("*.class"))]
    require(
        len(found) == 1,
        "Specify --classes OLD.jar or an old classes directory. Expected exactly one built target/classes or build/classes/java/main.",
    )
    return found[0]


def prepare(args):
    modules = [module(p) for p in (args.before, args.after, args.target)]
    sources = [p for p, _ in modules]
    cfg = args.config
    require(not cfg.exists(), f"Choose a new --config path. {cfg} already exists.")
    require(
        not args.out.exists(),
        f"Choose a new --out directory. {args.out} already exists.",
    )
    for path in sources:
        for output in (cfg, args.out):
            require(
                not output.resolve().is_relative_to(path.resolve()),
                f"Keep {output} outside source tree {path}.",
            )
    require(
        not cfg.resolve().is_relative_to(args.out.resolve()),
        "Keep --config outside --out.",
    )
    if args.focus or args.legacy or args.control:
        require(
            args.focus and args.legacy,
            "Explicit selection requires both --focus and --legacy.",
        )
        focus, legacy, control = args.focus, args.legacy, args.control or []
    else:
        focus, legacy, control = infer_tests([tests for _, tests in modules])
    if args.historical_acceptance:
        require(
            control, "Historical acceptance requires --control, --focus and --legacy."
        )
    deps = list(args.dependency)
    if args.classpath_file:
        line = args.classpath_file.read_text().strip()
        require(
            len(line.splitlines()) == 1 and all(line.split(os.pathsep)),
            "Expected a single classpath without empty entries.",
        )
        deps.extend(
            args.classpath_file.parent / item for item in line.split(os.pathsep)
        )
    classes = old_binary(args)
    junit = args.junit or home() / "junit.jar"
    require(junit.exists(), "Run backportx setup --download or pass --junit JAR.")
    libs = list(dict.fromkeys(p.resolve() for p in [classes, *deps, junit]))
    require(len(libs) >= 2, "Supply old classes and a separate JUnit Console JAR.")

    def paths(items):
        return [os.path.relpath(p.resolve(), cfg.resolve().parent) for p in items]

    data = dict(
        release=args.release,
        classpath=paths(libs),
        focus=paths(focus),
        legacy=paths(legacy),
        control=paths(control),
    )
    coverage = home() / "coverage.json" if args.historical_acceptance else None
    config = settings(data, cfg.resolve().parent)
    check_tools(config, coverage)
    # Reuse the verifier's alignment and bytecode inspection before writing anything.
    pre, post, old = (read_sources(source) for source in sources)
    left, _, _ = align(pre, post, old)
    target = Snapshot({path: old[path] for path in left})
    detected = select_release({"release": "auto", "classpath": [classes]}, target)
    print(
        f"Old bytecode targets Java {detected}. Review {len(left)} changed source file(s)."
    )
    cfg.parent.mkdir(parents=True, exist_ok=True)
    with cfg.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(f"Created {cfg}. Old binary: {classes}. Only the selected tests will run.")
    for label in ("focus", "legacy", "control"):
        for file in data[label]:
            print(f"  {label}: {file}")
    cmd = [
        "backportx",
        "port",
        "--before",
        sources[0],
        "--after",
        sources[1],
        "--target",
        sources[2],
        "--out",
        args.out,
        "--verify",
        cfg,
        "--trust-tests",
        "--summary",
    ]
    if coverage:
        cmd.extend(["--historical-acceptance", "--target-coverage", coverage])
    print(
        "Review the config, classpath and test code. Only run trusted inputs in isolation:"
    )
    print(shlex.join(list(map(str, cmd))))


def run(args):
    try:
        if args.command == "setup":
            from .setup_tools import setup

            setup(args)
        elif args.command == "init":
            prepare(args)
        else:
            config = args.verify if isinstance(args.verify, Path) else None
            check_tools(
                settings(load(config), config.resolve().parent) if config else None,
                args.target_coverage,
            )
        return 0
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        BadZipFile,
        subprocess.TimeoutExpired,
    ) as error:
        print(f"{args.command}: {error}", file=sys.stderr)
        return 4
