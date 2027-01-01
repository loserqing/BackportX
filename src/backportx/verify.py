"""Compile trusted Java inputs. JUnit suites and test-support code run with user permissions."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import nullcontext
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

from .toolchain import (
    digest as sha,
    japicmp_path,
    JAPICMP_SHA,
    read_lock,
    compare,
    call_bindings,
)
from .model import require
from .reproducibility import diagnostic_rows, fingerprint, junit_noise
from .delivery import select_release, compiler_for, paired_evidence
from .probes import differential
from .contracts import missing_methods_only, SUCCESS, bindings, api_proof, api_verdict
from .history import history, materialize, selectors, compile_groups, verify_releases


def load(p):
    return json.loads(p.read_bytes())


def save(p, data):
    p.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def cp(paths):
    return os.pathsep.join(str(p) for p in paths)


def jdk():
    options = []
    if os.getenv("JAVA_HOME"):
        options.append(Path(os.environ["JAVA_HOME"]) / "bin")
    if shutil.which("javac"):
        options.append(Path(shutil.which("javac")).parent)
    options.extend(
        Path(home) / "bin"
        for home in ["/opt/homebrew/opt/openjdk@17", "/usr/local/opt/openjdk@17"]
    )
    for p in options:
        if not all((p / tool).is_file() for tool in ("javac", "java", "javap")):
            continue
        version = subprocess.run(
            [p / "javac", "-version"], capture_output=True, text=True, timeout=12
        )
        match = re.search(r"javac (\d+)", version.stdout + version.stderr)
        if version.returncode == 0 and match and int(match[1]) >= 17:
            return p.resolve()
    raise ValueError("JDK 17+ required. Set JAVA_HOME to a JDK.")


def command(directory, label, args):
    env = {
        k: os.environ[k]
        for k in ["HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "SystemRoot"]
        if k in os.environ
    }
    try:
        p = subprocess.run(
            args,
            cwd=directory,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=900 if label == "resolver" else 120,
        )
        text = p.stdout
        code = p.returncode
    except subprocess.TimeoutExpired:
        text = "TIMEOUT"
        code = 124
    (directory / (label + ".log")).write_text(text)
    return code, text


def typename(path):
    m = re.search(r"^\s*package\s+([\w.]+)\s*;", path.read_text(), re.MULTILINE)
    return (m[1] + "." if m else "") + path.stem


def settings(raw, base):
    result = {}
    for key in (
        "legacy",
        "focus",
        "control",
        "classpath",
        "sources",
        "resources",
        "support",
    ):
        value = raw.get(key, [])
        require(isinstance(value, list), "expected path list " + key)
        paths = [(base / p).resolve() for p in value]
        for p in paths:
            require(
                p.exists() and os.pathsep not in str(p),
                "invalid or missing path " + str(p),
            )
            if key in ("focus", "legacy", "support", "control"):
                require(
                    p.is_file() and p.suffix in (".java", ".kt"),
                    "expected Java file or Kotlin test",
                )
        result[key] = paths
    if raw.get("classpath_lock"):
        lock = (base / raw["classpath_lock"]).resolve()
        jars = read_lock(lock)
        result["classpath"] = list(dict.fromkeys([*jars, *result["classpath"]]))
        result["lockfile"] = lock
        if "rebuild" in raw:
            spec = dict(raw["rebuild"])
            reference = (base / spec["reference"]).resolve()
            if "compile_classpath" not in spec:
                spec["compile_classpath"] = [str(p) for p in jars if p != reference]
            raw = dict(raw, rebuild=spec)
    result["japicmp"] = (
        (base / raw["japicmp"]).resolve() if raw.get("japicmp") else japicmp_path()
    )
    result["target_jvm"] = raw.get("target_jvm")
    if result["target_jvm"] is not None:
        require(
            type(result["target_jvm"]) is int and 6 <= result["target_jvm"] <= 99,
            "invalid target_jvm",
        )
    require(
        result["classpath"],
        "classpath must include the target binaries and JUnit Console standalone",
    )
    result["agent"] = None
    if raw.get("byte_buddy_agent"):
        jar = (base / raw["byte_buddy_agent"]).resolve()
        require(
            jar in result["classpath"]
            and jar.name.startswith("byte-buddy-agent-")
            and jar.suffix == ".jar",
            "expected a classpath Byte Buddy test agent",
        )
        result["agent"] = jar
    result["production"] = []
    from . import kotlin

    kotlin.configure(raw, base, result)
    if raw.get("test_compiler"):
        from .testbridge import ECJ_SHA

        jar = (base / raw["test_compiler"]).resolve()
        require(jar.is_file() and sha(jar) == ECJ_SHA, "unverified ECJ jar")
        result["test_compiler"] = jar
        result["production"].append(jar)
    homes = raw.get("jdk_homes", [])
    require(isinstance(homes, list), "expected list of trusted local JDK homes")
    result["jdk_homes"] = [(base / p).resolve() for p in homes]
    if raw.get("toolchains"):
        result["toolchains"] = (base / raw["toolchains"]).resolve()
        result["production"].append(result["toolchains"])
    result["restore_fixtures"] = raw.get("restore_fixtures", False)
    require(type(result["restore_fixtures"]) is bool, "invalid restore_fixtures")
    result["paired_tests"] = raw.get("paired_tests", True)
    require(type(result["paired_tests"]) is bool, "invalid paired_tests")
    if "rebuild" in raw:
        history(raw, base, result)
        return result
    result["release"] = str(raw.get("release", result["target_jvm"] or "auto"))
    require(
        result["release"] in ("auto", "6", "7", "8", "11", "17", "21"),
        "unsupported Java release",
    )
    return result


class Verifier:
    def __init__(self, config, root):
        self.cfg = config
        self.observations = None  # populated only during external verification
        self.root = root.resolve()
        self.bin = jdk()
        self.compiler = self.bin / "javac"
        self.libs = list(config["classpath"])
        self.baseline = self.root / "baseline"
        self.support = list(config["support"])
        for resources in config["resources"]:
            service = (
                resources
                / "META-INF/services/org.junit.platform.launcher.TestExecutionListener"
            )
            if not service.is_file():
                continue
            for line in service.read_text().splitlines():
                impl = line.split("#")[0].strip()
                if not impl:
                    continue
                require(
                    re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", impl), "invalid listener name"
                )
                files = [
                    src / (impl.replace(".", "/") + ".java")
                    for src in config["sources"]
                ]
                found = [p for p in files if p.is_file()]
                require(len(found) <= 1, "ambiguous test listener " + impl)
                self.support.extend(found)

    def configure(self, snapshot):
        inferred = not self.cfg["legacy"] and bool(self.cfg["sources"])
        if inferred:
            from .testbridge import discover

            found = discover(snapshot, self.cfg["sources"], set(self.cfg["focus"]))
            save(
                self.root / "discovery.json",
                dict(legacy=list(map(str, found)), inferred=True),
            )
            self.cfg["legacy"] = found
        from . import kotlin

        self.kotlin_index = kotlin.index(
            self,
            [p for label in ("legacy", "control", "focus") for p in self.cfg[label]],
            self.root / "kotlin",
        )
        if inferred:
            for p, record in self.kotlin_index.items():
                if p not in self.cfg["legacy"]:
                    continue
                owners = {k.split("#")[0].split("$")[0] for k in record["tests"]}
                require(
                    any(
                        ".".join(p.relative_to(r).with_suffix("").parts) in owners
                        for r in self.cfg["sources"]
                        if p.is_relative_to(r)
                    ),
                    "Kotlin discovery requires an exact package and class match",
                )
        release = select_release(self.cfg, snapshot)
        self.compiler = compiler_for(self.bin, self.cfg, release)
        # Reproduce the reference's debugging attributes. Do not rewrite exceptions.
        from .runtime_contract import reference_debug

        self.debug_locals = reference_debug(self, snapshot)
        self.cfg["production"].append(self.compiler)
        if self.compiler.parent != self.bin.resolve():
            launcher = self.compiler.resolve().with_name("java")
            if launcher.is_file():
                self.cfg["production"].append(launcher)
            # Record the actual platform signature database when it is present.
            platform = self.compiler.parent.parent / "lib/ct.sym"
            if platform.is_file():
                self.cfg["production"].append(platform)
        save(
            self.root / "toolchain.json",
            dict(
                compiler=str(self.compiler),
                debug_locals=self.debug_locals,
                requested=self.cfg["release"],
                release=release,
                target_jvm=self.cfg.get("target_jvm"),
                test_jdk=str(self.bin),
            ),
        )
        self.cfg["release"] = release

    def compile(
        self,
        folder,
        label,
        files,
        out,
        libs,
        tests=False,
        *,
        helper=False,
        verbose=False,
        release=None,
    ):
        out.mkdir(exist_ok=release is not None)
        level = "17" if tests or helper else str(release or self.cfg["release"])
        paths = self.cfg["sources"] if tests else []
        if tests and any(p.suffix == ".kt" for p in files):
            from . import kotlin

            code = kotlin.compile_tests(self, folder, label, files, out, libs)
            files = [p for p in files if p.suffix != ".kt"]
            if code or not files:
                return code
            libs = [out, *libs]
        return command(
            folder,
            label,
            [
                self.bin / "javac" if tests or helper else self.compiler,
                "-J-Duser.language=en",
                "-J-Duser.country=US",
                "-J-Xmx448m",
                *(
                    ["-g"]
                    if not tests and not helper and getattr(self, "debug_locals", False)
                    else []
                ),
                *(["-Xdiags:verbose"] if verbose else []),
                "-proc:none",
                "-encoding",
                "UTF-8",
                *(["-parameters"] if int(level) >= 8 else []),
                "--release",
                level,
                "-d",
                out,
                "-sourcepath",
                cp(paths),
                "-classpath",
                cp(libs),
                *files,
            ],
        )[0]

    def suite(self, folder, label, libs, reuse=None, *, coverage_agent=None):
        files = self.cfg[label]
        if not files:
            return dict(status="NO_TESTS")
        kt_files = [p for p in files if p.suffix == ".kt"]
        files = [p for p in files if p.suffix != ".kt"]
        kt_cases = {}
        if "rebuild" in self.cfg or (
            self.cfg["sources"]
            and any(
                re.search(
                    r"\babstract\b[^{};]*\bclass\s+" + re.escape(f.stem) + r"\b",
                    f.read_text(),
                )
                for f in files
            )
        ):
            files, names = selectors(files, self.cfg["sources"])
            save(
                folder / (label + "-selectors.json"),
                dict(files=list(map(str, files)), classes=names),
            )
        else:
            names = [typename(f) for f in files]
        if kt_files:
            from . import kotlin

            kt_cases = kotlin.declarations(self.kotlin_index, kt_files)
            owners = sorted({k.split("#")[0].split("$")[0] for k in kt_cases})
            require(not set(names).intersection(owners), "conflicting JVM test classes")
            names = [*names, *owners]
            save(
                folder / (label + "-selectors.json"),
                dict(
                    files=list(map(str, files + kt_files)),
                    classes=names,
                    kotlin=sorted(kt_cases),
                ),
            )
        if files and self.cfg.get("restore_fixtures"):
            from .readiness import restore

            extras, staged = restore(
                folder, self.cfg["sources"], files, [typename(f) for f in files]
            )
            if extras or staged:
                save(
                    folder / (label + "-fixtures.json"),
                    dict(sources=list(map(str, extras)), staged=staged),
                )
            files = [*files, *extras]
        files = [*files, *kt_files]
        classes = reuse or folder / (label + "-classes")
        if not reuse:
            # Only add frozen sources to this exact suite. Never select helper classes as tests.
            staged = getattr(self, "native_helpers", {}).get(tuple(self.cfg[label]))
            if staged:
                from .fixture_methods import locked_files

                require(files == self.cfg[label], "helper selector drift")
                files = [*files, *locked_files(staged)]
            code = self.compile(folder, label + "-compile", files, classes, libs, True)
            if code:
                return dict(status="TEST_COMPILE_ERROR", exit=code)
        # Some legacy tests use literal paths instead of the class loader.
        if len(self.cfg["resources"]) == 1:
            resources = self.cfg["resources"][0]
            if resources.parts[-3:] == ("src", "test", "resources"):
                fixture = folder / "src/test/resources"
                if not fixture.exists():
                    require(
                        not any(p.is_symlink() for p in resources.rglob("*")),
                        "symlink in fixtures",
                    )
                    shutil.copytree(resources, fixture)

        def inventory():
            return {
                str(p.relative_to(classes)): sha(p)
                for p in sorted(classes.rglob("*.class"))
            }

        locked = inventory()
        report = folder / (label + "-xml")
        # Keep the output path length out of JVM temp filenames and avoid
        # sharing temporary files between independent test executions.
        independent = getattr(self, "observations", None) is not None
        workspace = (
            tempfile.TemporaryDirectory(prefix="bpx-")
            if independent
            else nullcontext(folder)
        )
        with workspace as work:
            temp_root = Path(work).resolve()
            status, log = command(
                folder,
                label,
                [
                    self.bin / "java",
                    *getattr(self, "replay_vm", ()),
                    *(
                        ["-javaagent:" + str(self.cfg["agent"])]
                        if self.cfg["agent"]
                        else []
                    ),
                    *([coverage_agent] if coverage_agent else []),
                    "-Xmx448m",
                    "-ea",
                    "-Duser.language=en",
                    "-Duser.country=US",
                    "-Djava.io.tmpdir=" + str(temp_root),
                    "-Dfile.encoding=UTF-8",
                    "-cp",
                    cp([classes, *libs, *self.cfg["resources"]]),
                    "org.junit.platform.console.ConsoleLauncher",
                    "execute",
                    "--details=summary",
                    "--disable-ansi-colors",
                    "--fail-if-no-tests",
                    "--reports-dir=" + str(report),
                    *["--select-class=" + n for n in names],
                ],
            )
        require(locked == inventory(), "test bytecode changed while executing " + label)
        cases = {}
        ids = {}
        errors = {}
        for xml in sorted(report.glob("TEST-*.xml")):
            for case in ET.parse(xml).iter("testcase"):
                key = case.get("classname") + "#" + case.get("name")
                if key in cases:
                    return dict(status="DUPLICATE_TEST_ID")
                unique = re.search(
                    r"(?m)^unique-id: (.+)$", case.findtext("system-out", "")
                )
                ids[key] = unique[1].strip() if unique else None
                cases[key] = "PASS"
                for typ in ("failure", "error", "skipped"):
                    elem = case.find(typ)
                    if elem is None:
                        continue
                    cases[key] = dict(failure="FAIL", error="ERROR", skipped="SKIP")[
                        typ
                    ]
                    if typ != "skipped":
                        message = elem.get("message", "")
                        errors[key] = dict(
                            type=elem.get("type", ""),
                            message=message[:400],
                            full_message_sha256=fingerprint(message),
                        )
                        if independent:
                            noise = junit_noise(
                                message, temp_root, case.get("classname")
                            )
                            if noise:
                                errors[key]["nonportable"] = noise
                    break
        if kt_cases:
            from .kotlin import observed

            missing = observed(kt_cases, ids)
            if missing:
                save(folder / (label + "-missing-kotlin.json"), missing)
                return dict(
                    status="TEST_LAUNCH_ERROR",
                    reason="unobserved Kotlin declarations",
                    missing=missing,
                )
        save(folder / (label + "-ids.json"), ids)
        save(folder / (label + ".json"), cases)
        save(folder / (label + "-errors.json"), errors)
        if independent and folder.is_relative_to(self.root):
            stage = folder.relative_to(self.root).as_posix()
            if stage in (
                "candidate",
                "candidate/rollback",
                "candidate/rollback-repeat",
                "acceptance/candidate",
                "acceptance/original",
            ):
                rows = {
                    k: (ids[k], outcome, errors.get(k)) for k, outcome in cases.items()
                }
                self.observations[stage + "/" + label] = diagnostic_rows(rows)
        counts = dict(Counter(cases.values()))
        complete = bool(cases) and status in (0, 1) and (status == 0) == (not errors)
        if not all(
            any(k.startswith(n + "#") or k.startswith(n + "$") for k in cases)
            for n in names
        ):
            complete = False
        return dict(
            status="COMPLETE" if complete else "TEST_LAUNCH_ERROR",
            exit=status,
            counts=counts,
        )

    def fingerprint(self):
        inputs = set()
        for key in (
            "classpath",
            "focus",
            "legacy",
            "support",
            "resources",
            "sources",
            "production",
            "control",
        ):
            for p in self.cfg[key]:
                if p.is_file():
                    inputs.add(p)
                else:
                    require(
                        not self.root.is_relative_to(p),
                        "output must not be inside test inputs",
                    )
                    inputs.update(f for f in p.rglob("*") if f.is_file())
        return {str(p): sha(p) for p in sorted(inputs)}

    def rebuild(self, folder, target=None, candidate=None):
        spec = self.cfg["rebuild"]
        files, touched, skipped = materialize(spec, folder, target, candidate)
        require(self.fingerprint() == self.lock, "production inputs changed")
        classes = folder / "classes"
        groups = compile_groups(spec, files, folder / "production")
        require(not classes.exists(), "historical output must be fresh")
        for i, (level, units) in enumerate(groups):
            label = "compile" if len(groups) == 1 else f"compile-{level}"
            libs = ([classes] if i else []) + spec["deps"]
            code = self.compile(folder, label, units, classes, libs, release=level)
            if code:
                break
        missing, wrong = verify_releases(spec, classes)
        if wrong and not code:
            code = 1
        save(
            folder / "rebuild.json",
            dict(
                units=len(files),
                release=self.cfg["release"],
                version=spec["version"],
                classpath=list(map(str, spec["deps"])),
                reference=sha(spec["reference"]),
                excluded=skipped,
                missing=missing,
                bytecode_mismatches=wrong,
                expected_by_release=dict(Counter(spec["releases"].values())),
                compile_groups={level: len(units) for level, units in groups},
                exit=code,
                source_sha={
                    f.relative_to(folder / "production").as_posix(): sha(f)
                    for f in files
                },
            ),
        )
        return code, missing, touched

    def bind(self, label, snapshot):
        result = call_bindings(
            self.root / label,
            snapshot,
            self.cfg["release"],
            self.libs,
            command,
            self.bin / "java",
            self.compiler,
            dispatch=getattr(self, "dispatch", False),
        )
        save(self.root / label / "bindings.json", result)
        return result

    def prepare(self):
        tool = self.cfg["japicmp"]
        require(
            tool.is_file() and sha(tool) == JAPICMP_SHA,
            "verified japicmp 0.23.1 fat JAR required, see tools/install_japicmp.py or BACKPORTX_JAPICMP",
        )
        self.cfg["production"].append(tool)
        if "lockfile" in self.cfg:
            self.cfg["production"].append(self.cfg["lockfile"])
        b = self.baseline
        b.mkdir()
        from .precision import plan

        pair = self.cfg["control"], self.cfg["focus"]
        if all(pair) and any(p.suffix == ".kt" for group in pair for p in group):
            from .kotlin import extend_plan

            self.target_tests = extend_plan(self.kotlin_index, *pair)
        else:
            self.target_tests = plan(*pair)
        save(b / "target-tests.json", self.target_tests)
        self.lock = self.fingerprint()
        if "rebuild" in self.cfg:
            code, missing, _ = self.rebuild(b)
            require(
                not code and not missing,
                "historical production rebuild failed, see baseline/rebuild.json and compile.log",
            )
            self.libs.insert(0, b / "classes")
        files = sorted(set(self.support))
        if files:
            code = self.compile(b, "support", files, b / "support", self.libs, True)
            require(code == 0, "test support compilation failed")
            self.libs.insert(0, b / "support")
        save(
            b / "environment.json",
            dict(
                jdk=str(self.bin),
                tool_hashes={k: sha(self.bin / k) for k in ("java", "javac", "javap")},
                release=self.cfg["release"],
                inputs=self.lock,
            ),
        )
        result = {
            label: self.suite(b, label, self.libs) for label in ("legacy", "focus")
        }
        if self.cfg["control"]:
            result["control"] = self.suite(b, "control", self.libs)
            result["comparison"] = compare_suites(b, result)
        if self.target_tests.get("status") == "READY" and all(
            result.get(label, {}).get("status") == "COMPLETE"
            for label in ("control", "focus")
        ):
            from .test_identity import bind
            from .precision import suite

            try:
                suites = {label: suite(b, label) for label in ("control", "focus")}
            except (ValueError, KeyError, OSError):
                self.target_tests["identity_unavailable"] = True
            else:
                self.target_tests = bind(
                    self.target_tests,
                    suites,
                    b,
                    b / "test-identities",
                    self.bin,
                    self.libs,
                )
            save(b / "target-tests.json", self.target_tests)
        require(self.fingerprint() == self.lock, "baseline modified test inputs")
        self.test_lock = {
            p: sha(p)
            for p in b.rglob("*")
            if p.is_file() and p.suffix in (".class", ".json")
        }
        save(b / "result.json", result)
        return result

    def signatures(self, d, label, libs, names):
        code, text = command(
            d,
            label,
            [self.bin / "javap", "-protected", "-s", "-classpath", cp(libs), *names],
        )
        if code:
            return None
        current = ""
        decl = ""
        out = set()
        for line in text.splitlines():
            if line.endswith("{"):
                current = line[:-1].strip()
                out.add((current, "", ""))
            elif line.strip().startswith("descriptor:"):
                out.add((current, decl, line.strip()))
            elif line.startswith("  ") and line.strip().endswith(";"):
                decl = line.strip()
        return out or None

    def prove_additions(
        self, folder, contract, target, candidate, before, after, focus, base, compiled
    ):
        bound = bindings(contract, target, candidate, before, after, compiled)
        probe = folder / "old-runtime"
        probe.mkdir()
        if focus["status"] != "COMPLETE" or not bound:
            return dict(
                complete=False,
                reason="missing test run or no unique new JVM method",
                descriptors=bound,
            )
        classes = folder / "focus-classes"

        def hashes():
            return {
                str(f.relative_to(classes)): sha(f)
                for f in sorted(classes.rglob("*.class"))
            }

        lock = hashes()
        old = self.suite(probe, "focus", self.libs, classes)
        require(bool(lock) and lock == hashes(), "changed focus bytecode")
        save(probe / "bytecode.json", lock)
        save(probe / "result.json", old)
        if old["status"] != "COMPLETE":
            return dict(
                complete=False,
                reason="old runtime could not execute identical focus tests",
                runtime=old,
            )
        was = load(probe / "focus.json")
        now = load(folder / "focus.json")
        errors = load(probe / "focus-errors.json")
        code = {}
        names = sorted(
            {test.split("#")[0] for test in errors if now.get(test) == "PASS"}
        )
        for i, n in enumerate(names):
            if not re.fullmatch(r"[\w.$]+", n):
                continue
            rc, text = command(
                probe,
                "calls-" + str(i),
                [self.bin / "javap", "-c", "-p", "-classpath", str(classes), n],
            )
            if not rc:
                code[n] = text
        proof = api_proof(contract["expected"], bound, was, now, errors, code)
        if proof["unverified"]:
            libs = [
                folder / "overlay.jar",
                *(p for p in self.libs if p != self.baseline / "classes"),
            ]
            records = differential(
                self, folder, candidate, libs, proof, was, now, errors
            )
            require(lock == hashes(), "changed test classes during differential checks")
            if records:
                proof = api_proof(
                    contract["expected"], bound, was, now, errors, code, records
                )
            else:
                proof["probe_status"] = (
                    "no eligible control, unresolved descriptor or probe limit"
                )
        if base["focus"]["status"] == "TEST_COMPILE_ERROR":
            log = (self.baseline / "focus-compile.log").read_text()
            proof["only_expected_missing_methods"] = missing_methods_only(
                log, contract["expected"]
            )
            if not proof["only_expected_missing_methods"]:
                proof.update(
                    complete=False, reason="unexpected baseline compiler diagnostics"
                )
        elif base["focus"]["status"] == "COMPLETE":
            previous = load(self.baseline / "focus.json")
            if previous.keys() != now.keys() or any(
                (v == "SKIP") != (now[k] == "SKIP") for k, v in previous.items()
            ):
                proof.update(complete=False, reason="baseline test population changed")
        proof["runtime"] = old
        proof["bytecode_sha256"] = sha(probe / "bytecode.json")
        failures = load(folder / "focus-errors.json")
        control = (
            load(self.baseline / "control-errors.json")
            if base.get("control", {}).get("status") == "COMPLETE"
            else {}
        )
        proof["drift"] = sorted(
            k
            for k, v in failures.items()
            if v == control.get(k) == errors.get(k) and was[k] == now[k]
        )
        proof["other_failures"] = sorted(failures.keys() - set(proof["drift"]))
        if base["focus"]["status"] not in ("COMPLETE", "TEST_COMPILE_ERROR"):
            proof.update(complete=False, reason="baseline test environment unavailable")
        return proof

    def evaluate(self, candidate, base, folder, target=None, contract=None):
        folder.mkdir()
        if contract is None:
            from .contracts import classify

            contract = (
                classify(target.sources, candidate.sources)
                if target is not None
                else {"kind": "UNCLASSIFIED", "expected": {}}
            )
        classes = folder / "classes"
        if "rebuild" in self.cfg:
            require(target is not None, "original target required for module rebuild")
            code, missing, files = self.rebuild(folder, target, candidate)
            if code:
                return dict(
                    status="COMPILE_ERROR",
                    compiled=False,
                    accepted=False,
                    contract=contract,
                    release=False,
                )
            if missing:
                return dict(
                    status="MISSING_CLASS",
                    compiled=False,
                    accepted=False,
                    contract=contract,
                    release=False,
                )
        else:
            files = []
            for path, text in candidate.sources.items():
                p = folder / "src" / path
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(text.encode())
                files.append(p)
            if self.compile(folder, "compile", files, classes, self.cfg["classpath"]):
                return dict(
                    status="COMPILE_ERROR",
                    compiled=False,
                    accepted=False,
                    contract=contract,
                    release=False,
                )
        names = [typename(p) for p in files]
        if not all(
            (classes / (n.replace(".", "/") + ".class")).exists() for n in names
        ):
            return dict(
                status="MISSING_CLASS",
                compiled=False,
                accepted=False,
                contract=contract,
                release=False,
            )
        jar = folder / "overlay.jar"
        with zipfile.ZipFile(jar, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for f in sorted(classes.rglob("*.class")):
                z.write(f, f.relative_to(classes))
        artifact = sha(jar)
        libs = [jar, *(p for p in self.libs if p != self.baseline / "classes")]
        evidence = compare(
            folder,
            self.libs,
            names,
            jar,
            self.cfg["japicmp"],
            self.cfg.get("target_jvm"),
            command,
            self.bin / "java",
            additions=getattr(self, "history_additions", ()),
        )
        save(folder / "compatibility.json", evidence)
        api = evidence["api"]
        from .intent import compare_bindings

        candidate_bindings = self.bind("candidate-javac", candidate)
        overloads = compare_bindings(
            target,
            candidate,
            getattr(self, "legacy_bindings", None),
            candidate_bindings,
        )
        save(folder / "overloads.json", overloads)
        compiled = candidate_bindings.get("methods", {})
        focus = self.suite(folder, "focus", libs)
        if focus.get("status") == "COMPLETE" and self.target_tests.get(
            "identity_classes"
        ):
            from .test_identity import intact

            require(
                intact(self.target_tests, folder / "focus-classes"),
                "inherited test bytecode changed",
            )
        proof = None
        if contract and contract["kind"] == "NEW_API":
            names = sorted(set(names) | {k.split("#")[0] for k in contract["expected"]})
            before = self.signatures(folder, "api-before", self.libs, names)
            after = self.signatures(folder, "api-after", libs, names)
            proof = self.prove_additions(
                folder,
                contract,
                target,
                candidate,
                before,
                after,
                focus,
                base,
                compiled,
            )
            save(folder / "api-proof.json", proof)
        elif contract and "mixed" in contract:
            from .mixed import check

            declarations = contract["mixed"]["declarations"]
            owners = sorted({k.partition("#")[0] for k in declarations})
            before = self.signatures(folder, "api-before", self.libs, owners)
            after = self.signatures(folder, "api-after", libs, owners)
            bound = bindings(
                {"expected": declarations}, target, candidate, before, after, compiled
            )
            proof = check(contract, bound, candidate_bindings, target, candidate)
            save(folder / "mixed-proof.json", proof)
        legacy = (
            self.suite(folder, "legacy", libs, self.baseline / "legacy-classes")
            if base["legacy"]["status"] == "COMPLETE"
            else dict(status="NO_BASELINE")
        )
        control = None
        if base.get("control", {}).get("status") == "COMPLETE":
            control = self.suite(
                folder, "control", libs, self.baseline / "control-classes"
            )
        require(
            self.fingerprint() == self.lock
            and sha(jar) == artifact
            and all(sha(p) == h for p, h in self.test_lock.items()),
            "verification inputs changed",
        )
        verdict = judge(
            self.baseline, folder, base, legacy, focus, api, contract, proof
        )
        if (
            self.cfg.get("paired_tests")
            and (contract["kind"] == "REPAIR" or "mixed" in contract)
            and focus["status"] == base["focus"]["status"] == "COMPLETE"
        ):
            probe = folder / "paired"
            probe.mkdir()
            replay = self.suite(probe, "focus", libs, self.baseline / "focus-classes")
            paired = (
                paired_evidence(self.baseline, folder, probe, verdict["checks"])
                if replay["status"] == "COMPLETE"
                else dict(status="INCOMPLETE")
            )
            verdict["paired"] = paired
            require(
                self.fingerprint() == self.lock
                and sha(jar) == artifact
                and all(sha(p) == h for p, h in self.test_lock.items()),
                "inputs changed during paired tests",
            )
            if paired["status"] != "MATCH" and verdict["accepted"]:
                verdict.update(
                    behavior=verdict["status"], status="PAIRED_REVIEW", accepted=False
                )
        verdict["overloads"] = overloads
        if overloads["changes"] and verdict["accepted"]:
            verdict.update(
                behavior=verdict["status"], status="BINDING_REVIEW", accepted=False
            )
        if evidence["bytecode"] != "OK" and verdict["accepted"]:
            verdict.update(
                behavior=verdict["status"], status=evidence["bytecode"], accepted=False
            )
        verdict.update(
            compatibility=evidence,
            compiled=True,
            legacy=legacy,
            focus=focus,
            api=api,
            artifact=sha(jar),
            candidate=candidate.id,
        )
        if (
            self.cfg.get("test_compiler")
            and focus["status"] == "TEST_COMPILE_ERROR"
            and "rebuild" not in self.cfg
        ):
            from .testbridge import probe

            verdict["test_diagnostic"] = probe(self, folder, libs)
            require(
                not verdict["accepted"]
                and self.fingerprint() == self.lock
                and sha(jar) == artifact
                and all(sha(p) == h for p, h in self.test_lock.items()),
                "diagnostic integrity failure",
            )
        if control:
            verdict["control"] = control
        from .precision import assess, confirm

        observation = assess(self.target_tests, self.baseline, folder, base, verdict)
        verdict["precision"] = confirm(self, folder, observation)
        if "rollback" in verdict["precision"]:
            require(
                self.fingerprint() == self.lock
                and sha(jar) == artifact
                and all(sha(p) == h for p, h in self.test_lock.items()),
                "inputs changed during rollback",
            )
            if not verdict["precision"]["rollback"] and verdict["accepted"]:
                verdict.update(
                    behavior=verdict["status"], status="ROLLBACK_REVIEW", accepted=False
                )

        save(folder / "result.json", verdict)
        return verdict


def judge(b, d, baseline, legacy, focus, api, contract=None, proof=None):
    from .mixed import methods_bound

    contract = contract or {"kind": "REPAIR"}
    checks = {}
    for label, new in [("legacy", legacy), ("focus", focus)]:
        state = {}
        checks[label] = state
        if new["status"] != "COMPLETE" or baseline[label]["status"] != "COMPLETE":
            continue
        old = load(b / (label + ".json"))
        now = load(d / (label + ".json"))
        state["stable"] = old.keys() == now.keys() and all(
            (old[k] == "SKIP") == (now[k] == "SKIP") for k in old
        )
        for tag, first, last in [
            ("fixed", "FAIL", "PASS"),
            ("recovered", "ERROR", "PASS"),
            ("regressions", "PASS", "FAIL"),
            ("exceptions", "PASS", "ERROR"),
        ]:
            state[tag] = sorted(
                k for k, v in old.items() if v == first and now.get(k) == last
            )
        state["persisting"] = sorted(
            k
            for k, v in old.items()
            if v in ("ERROR", "FAIL") and now.get(k) in ("ERROR", "FAIL")
        )
        for key in state["regressions"] + state["exceptions"]:
            state.setdefault("conflicts", {})[key] = load(d / (label + "-errors.json"))[
                key
            ]

    def passed(row):
        return (
            row["status"] == "COMPLETE"
            and row["counts"].get("PASS", 0) > 0
            and not (set(row["counts"]) - {"PASS", "SKIP"})
        )

    old = baseline["legacy"]
    a = checks["legacy"]
    f = checks["focus"]
    if api != "OK":
        status = "API_REVIEW"
    elif not passed(old):
        status = "LEGACY_BASELINE_UNAVAILABLE"
    elif legacy["status"] != "COMPLETE" or not a.get("stable"):
        status = "LEGACY_UNVERIFIED"
    elif not passed(legacy):
        status = "LEGACY_CONFLICT"
    elif focus["status"] != "COMPLETE":
        status = "FOCUS_UNVERIFIED"
    elif contract["kind"] == "NEW_API":
        status = api_verdict(proof, passed(focus))
    elif contract["kind"] != "REPAIR" and (
        not methods_bound(contract, proof) or contract["mixed"].get("state")
    ):
        status = "CONTRACT_REVIEW"
    elif not passed(focus):
        status = "FOCUS_FAILED"
    elif baseline["focus"]["status"] == "TEST_COMPILE_ERROR":
        status = "BASELINE_NOT_COMPILABLE"
    elif not f.get("stable"):
        status = "FOCUS_NOT_COMPARABLE"
    elif f["recovered"]:
        status = "RUNTIME_DELTA"
    elif f["fixed"]:
        status = "FIX_EVIDENCE"
    else:
        status = "NO_DELTA"
    if proof is not None:
        checks["mixed" if "mixed" in contract else "new_api"] = proof
    return dict(
        status=status,
        checks=checks,
        release=False,
        contract=contract,
        accepted=status in SUCCESS,
    )


def preflight(baseline):
    """A green focus cannot demonstrate a repair. Missing tests are never green."""

    def green(label):
        row = baseline[label]
        return (
            row["status"] == "COMPLETE"
            and row["counts"].get("PASS", 0) > 0
            and not set(row["counts"]) - {"PASS", "SKIP"}
        )

    if not green("legacy"):
        return "LEGACY_BASELINE_UNAVAILABLE"
    if green("focus") and not baseline["focus"]["counts"].get("SKIP"):
        return "NO_DELTA"
    return None


def compare_suites(folder, base):
    """Diagnostic only. Compare upstream tests before and after on the same old code."""
    if any(base[k]["status"] != "COMPLETE" for k in ("control", "focus")):
        return {"status": "NOT_COMPARABLE"}
    old = load(folder / "control.json")
    new = load(folder / "focus.json")
    e0, e1 = (load(folder / (k + "-errors.json")) for k in ("control", "focus"))
    failing = {k for k, v in new.items() if v in {"ERROR", "FAIL"}}
    matched = {
        k
        for k in failing
        if k in e0 and k in e1 and old.get(k) == new[k] and e0[k] == e1[k]
    }
    return dict(
        status="OBSERVED",
        same_failure_signature=sorted(matched),
        other_failures=sorted(failing - matched),
        added=sorted(new.keys() - old.keys()),
        removed=sorted(old.keys() - new.keys()),
    )
