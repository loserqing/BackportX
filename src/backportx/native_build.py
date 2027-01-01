"""Opt-in offline reactor builds of a trusted, unmodified historical checkout."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile

from .history import verify_releases, top_level_classes
from .model import digest, require
from .verify import load, save, sha


def inventory(root):
    """Bind file contents and internal links, excluding only repository metadata."""
    entries = {}
    for base, dirs, files in os.walk(root):
        if ".git" in dirs:
            dirs.remove(".git")
        for name in dirs + files:
            p = Path(base) / name
            key = p.relative_to(root).as_posix()
            if p.is_symlink():
                link = os.readlink(p)
                require(
                    not os.path.isabs(link)
                    and p.resolve(strict=True).is_relative_to(root),
                    f"external project link: {key}",
                )
                entries[key] = ["link", link]
            elif p.is_file():
                entries[key] = [p.stat().st_mode & 0o111, sha(p)]
            else:
                require(p.is_dir(), f"unsupported input: {key}")
    return entries


def configure(path, out):
    path = path.resolve()
    raw = load(path)
    required = {"root", "module", "tool", "cache"}
    require(
        isinstance(raw, dict)
        and required <= raw.keys() <= required | {"artifact"}
        and all(isinstance(x, str) and x for x in raw.values()),
        "invalid native build manifest",
    )
    root, tool, cache = (
        (path.parent / raw[k]).resolve(strict=True) for k in ("root", "tool", "cache")
    )
    module = (root / raw["module"]).resolve(strict=True)
    return from_paths(root, module, tool, cache, out, raw.get("artifact"))


def from_paths(root, module, tool, cache, out, artifact=None):
    require(
        root.is_dir()
        and cache.is_dir()
        and module.is_relative_to(root)
        and (module / "src/main/java").is_dir(),
        "expected a Java module within the checkout",
    )
    require(
        tool.name in ("mvn", "gradle") and tool.is_file() and os.access(tool, os.X_OK),
        "expected an installed Maven or Gradle executable",
    )
    require(
        not out.resolve().is_relative_to(root)
        and not cache.is_relative_to(root)
        and not root.is_relative_to(cache),
        "separate checkout, output and dependency cache",
    )
    if artifact:
        require(
            Path(artifact).name == artifact and artifact.endswith(".jar"),
            "expected a JAR filename",
        )
    return dict(
        root=root,
        module=module.relative_to(root),
        tool=tool,
        cache=cache,
        artifact=artifact,
        source_hash=digest(inventory(root)),
    )


def command(spec):
    tool, cache, module = (spec[k] for k in ("tool", "cache", "module"))
    if tool.name == "mvn":
        selector = ["-pl", "./" + module.as_posix(), "-am"] if module.parts else []
        return [
            str(tool),
            "-o",
            "-B",
            "-ntp",
            f"-Dmaven.repo.local={cache}",
            *selector,
            "clean",
            "package",
        ], "target"
    return [
        str(tool),
        "--offline",
        "--no-daemon",
        "--no-scan",
        "--no-build-cache",
        "--no-configuration-cache",
        "--rerun-tasks",
        "--max-workers=3",
        "--console=plain",
        "--gradle-user-home",
        str(cache),
        "-p",
        str(module),
        "clean",
        "jar",
    ], "build/libs"


def select_jar(output, requested, expected):
    # Multi-module builds may also emit repackaged dependencies and sources.
    choices = [output / requested] if requested else sorted(output.glob("*.jar"))
    matches = []
    for candidate in choices:
        require(
            candidate.is_file() and not candidate.is_symlink(),
            "missing or linked build artifact",
        )
        with ZipFile(candidate) as jar:
            if top_level_classes(jar.namelist()) == expected:
                matches.append(candidate)
    require(
        len(matches) == 1,
        "expected one native JAR matching the reference class inventory",
    )
    return matches[0]


def unpack(artifact, classes, feature):
    with ZipFile(artifact) as jar:
        names = jar.namelist()
        require(len(names) == len(set(names)), "duplicate native artifact entry")
        classes.mkdir()
        for name in names:
            if not name.endswith(".class"):
                continue
            require(
                "\\" not in name
                and not Path(name).is_absolute()
                and ".." not in Path(name).parts
                and str(Path(name)) == name,
                "invalid class path",
            )
            if name.startswith("META-INF/"):
                # Ignore only overlays that the running JVM cannot select.
                parts = name.split("/")
                if name.startswith("META-INF/versions/"):
                    require(
                        int(parts[2]) > feature,
                        "active multi-release override requires review",
                    )
                continue
            dest = classes / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with jar.open(name) as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)


def rebuild(worker, out):
    native = worker.cfg["native"]
    spec = worker.cfg["rebuild"]
    project = native["root"]
    module = native["module"]
    args, directory = command(native)
    record = dict(
        command=args,
        source_sha256=native["source_hash"],
        tool_sha256=sha(native["tool"]),
    )
    save(out / "rebuild.json", record)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        work = Path(tmp) / "checkout"
        shutil.copytree(
            project, work, symlinks=True, ignore=shutil.ignore_patterns(".git")
        )
        require(
            digest(inventory(work)) == native["source_hash"],
            "historical checkout changed",
        )
        source = work / module / "src/main"
        require(
            inventory(source) == inventory(spec["module"] / "src/main"),
            "native module differs from historical production tree",
        )
        output = work / module / directory
        require(not output.exists(), "provide a clean checkout without build output")
        env = {
            k: os.environ[k]
            for k in ("LANG", "PATH", "TMPDIR", "SystemRoot")
            if k in os.environ
        }
        env.update(
            HOME=tmp,
            TMPDIR=tmp,
            JAVA_HOME=str((worker.bin / "java").resolve().parent.parent),
            JAVA_TOOL_OPTIONS=f'-Djava.io.tmpdir="{tmp}" -Duser.home="{tmp}"',
        )
        with (out / "native.log").open("wb") as log:
            try:
                process = subprocess.run(
                    args,
                    cwd=work,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=360,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise ValueError("native build timed out") from exc
        record.update(exit=process.returncode)
        save(out / "rebuild.json", record)
        require(process.returncode == 0, "native build failed, see native.log")
        require(
            output.resolve().is_relative_to(work)
            and inventory(source) == inventory(spec["module"] / "src/main"),
            "native build changed source or output location",
        )
        artifact = select_jar(output, native["artifact"], spec["expected"])
        record.update(artifact=artifact.name, artifact_sha256=sha(artifact))
        release = (worker.bin / "java").resolve().parent.parent / "release"
        version = next(
            (
                s.split('"')[1]
                for s in release.read_text().splitlines()
                if s.startswith('JAVA_VERSION="')
            ),
            None,
        )
        require(version, "missing runtime Java version")
        unpack(artifact, out / "classes", int(version.split(".")[0]))
    missing, wrong = verify_releases(spec, out / "classes")
    record.update(missing=missing, bytecode_mismatches=wrong)
    save(out / "rebuild.json", record)
    require(not wrong, "native class versions differ from reference")
    return 0, missing, []
