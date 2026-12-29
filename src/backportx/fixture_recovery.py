"""Recover missing test fixtures natively. Keep foreign API probes out of acceptance."""

from collections import Counter
from copy import copy
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile

from . import fixture_methods as methods
from .behavior import repeated, missing_symbols
from .historical_audit import ERRORS, bytecode
from .model import require
from .testport import compile_helpers, parse
from .verify import save, sha, typename


def independent(classes, libs):
    names = {p.relative_to(classes).as_posix() for p in classes.rglob("*.class")}
    require(names, "empty test output")
    for p in libs:
        if p.is_dir():
            clash = any((p / n).exists() for n in names)
        else:
            with ZipFile(p) as jar:
                clash = not names.isdisjoint(jar.namelist())
        require(not clash, "test bytecode shadows " + p.name)


def native(v, history):
    """Try missing, test-only helpers before the real baseline, never change test bodies."""
    root = v.root / "fixture-probe"
    root.mkdir()
    locked = v.fingerprint()
    data = dict(base=history.base, suites={})
    roots = []
    v.native_helpers = {}
    upstream = None
    for label in ("legacy", "control", "focus"):
        files = v.cfg[label]
        if not files:
            continue
        d = root / label
        d.mkdir()
        w = copy(v)
        w.baseline = d
        w.cfg = dict(v.cfg, sources=[*v.cfg["sources"], *roots], focus=files)
        if not w.compile(
            d, "focus-compile", files, d / "original", v.libs, True, verbose=True
        ):
            continue
        entry = data["suites"][label] = dict(status="UNRESOLVED")
        try:
            entry["helpers"] = compile_helpers(w, history, d, parse(files), v.libs)
            if entry["helpers"] and not w.compile(
                d, "retry", files, d / "retry", v.libs, True, verbose=True
            ):
                independent(d / "retry", v.libs)
                roots.append(d / "helpers")
            else:
                # Keep a complete test-only closure even when an unrelated API
                # still blocks this suite. Never export partial roots to other suites.
                if entry["helpers"]:
                    units = sorted((d / "helpers").rglob("*.java"))
                    removed = missing_symbols(
                        d / "focus-compile.log"
                    ) - missing_symbols(d / "retry.log")
                    if removed.intersection(p.stem for p in units) and not w.compile(
                        d, "helper-check", units, d / "checked", v.libs, True
                    ):
                        independent(d / "checked", v.libs)
                        v.native_helpers[tuple(files)] = {p: sha(p) for p in units}
                        entry.update(
                            status="PARTIAL",
                            resolved=sorted(
                                removed.intersection(p.stem for p in units)
                            ),
                        )
                names = methods.missing(
                    d / ("retry.log" if entry["helpers"] else "focus-compile.log")
                )
                if not names:
                    continue
                if upstream is None:
                    _, upstream = materialize(history, None, root / "lookup")
                reader = copy(w)
                reader.cfg = dict(w.cfg, sources=[upstream])
                classes = d / "lookup-classes"
                require(
                    not reader.compile(d, "lookup", files, classes, v.libs, True),
                    "helper lookup requires newer symbols",
                )
                staged, info, plan = methods.prepare(
                    w, d, files, classes, upstream, v.libs, names
                )
                entry["methods"] = info
                projected = [*files, *methods.locked_files(staged)]
                # A newly selected helper body can introduce additional test-only classes.
                transitive = d / "transitive"
                transitive.mkdir()
                w.baseline = transitive
                w.cfg["focus"] = projected
                entry["transitive"] = compile_helpers(
                    w, history, transitive, parse(projected), v.libs
                )
                require(
                    not w.compile(
                        d,
                        "projected",
                        projected,
                        d / "projected",
                        v.libs,
                        True,
                    ),
                    "projected helpers require newer symbols",
                )
                independent(d / "projected", v.libs)
                methods.validate(w, d, plan, v.libs)
                v.native_helpers[tuple(files)] = staged
                if entry["transitive"]:
                    roots.append(transitive / "helpers")
                if entry["helpers"]:
                    roots.append(d / "helpers")
            entry["status"] = "NATIVE"
        except ERRORS as exc:
            entry["reason"] = str(exc)[:220]
    require(v.fingerprint() == locked, "fixture preflight drift")
    # The regular baseline, twice-run checks and frozen environment include these roots.
    v.cfg["sources"].extend(roots)
    for staged in v.native_helpers.values():
        v.cfg["production"].extend(methods.locked_files(staged))
    save(root / "report.json", data)


def materialize(history, post, root):
    """Read only pinned Java blobs. No checkout, filters, build scripts or symlinks."""
    require(len(history.roots) == 1, "ambiguous module")
    main = next(iter(history.roots))
    require(main.endswith("src/main/java/"), "unsupported module layout")
    tests = main[: -len("main/java/")] + "test/java/"

    def valid(p):
        path = PurePosixPath(p)
        return (
            not path.is_absolute()
            and ".." not in path.parts
            and str(path) == p
            and p.endswith(".java")
            and not p.endswith("/module-info.java")
        )

    records = {}
    total = 0
    paths = (main, tests) if post else (tests,)
    for item in history.git("ls-tree", "-rlz", history.base, "--", *paths).split("\0"):
        if not item:
            continue
        meta, p = item.split("\t", 1)
        if not p.startswith(paths) or not valid(p):
            continue
        mode, kind, oid, size = meta.split()
        require(
            mode in ("100644", "100755") and kind == "blob" and int(size) <= 2_000_000,
            "unsupported Java blob",
        )
        total += int(size)
        records[p] = (oid, int(size))
    require(
        0 < len(records) <= 10000 and total <= 96_000_000,
        "module outside recovery limits",
    )
    stream = BytesIO(
        history.git(
            "cat-file",
            "--batch",
            stdin="".join(oid + "\n" for oid, _ in records.values()).encode(),
        )
    )
    transcoded = []
    for p, (oid, size) in records.items():
        require(
            stream.readline() == f"{oid} blob {size}\n".encode(), "wrong Git object"
        )
        body = stream.read(size)
        require(stream.read(1) == b"\n", "incomplete Git object")
        if p.startswith(main) and p not in post.sources:
            try:
                body.decode()
            except UnicodeDecodeError:
                # Lossless byte mapping confined to the non-verdict symbol build.
                body = body.decode("latin-1").encode()
                transcoded.append(p)
        dest = root / p
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as f:
            f.write(body)
    if not post:
        return None, root / tests
    for p, text in post.sources.items():
        require(p.startswith(main) and valid(p), "foreign production path")
        dest = root / p
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(text.encode())
    save(root.parent / "encoding.json", {"latin1_diagnostic_only": transcoded})
    return root / main, root / tests


def build(v, history, post, root):
    require(v.reconstruction, "historical reference not identified")
    _, jar, _, _ = v.reconstruction
    main, tests = materialize(history, post, root / "git")
    if hasattr(v, "lifecycle_cache"):
        v.lifecycle_sources = {
            p.relative_to(root / "git").as_posix(): sha(p) for p in main.rglob("*.java")
        }
    api = root / "compiler-only"
    libs = [p for p in v.cfg["classpath"] if p != jar]
    w = copy(v)
    w.cfg = dict(v.cfg, sources=[])
    require(
        not w.compile(root, "api", sorted(main.rglob("*.java")), api, libs, True),
        "upstream API build failed",
    )
    w.cfg = dict(v.cfg, sources=[tests])
    return w, [api, *libs]


def freeze(v, history, post, baseline):
    labels = [
        s
        for s in ("legacy", "control", "focus")
        if baseline.get(s, {}).get("status") == "TEST_COMPILE_ERROR"
    ]
    if not labels:
        return
    root = v.root / "fixture-replay"
    root.mkdir()
    data = dict(mode="DIAGNOSTIC_ONLY", base=history.base, post=post.id, suites={})
    v.fixture_runs = {}
    v.diagnostic_helpers = {}
    v.fixture_manifest = root / "frozen.json"
    try:
        w, libs = build(v, history, post, root)
        v.api_symbols = bytecode(libs[0])
        for label in labels:
            row = data["suites"][label] = dict(status="UNAVAILABLE")
            try:
                d = root / label
                d.mkdir()
                files = v.cfg[label]
                classes = d / "classes"
                require(
                    not w.compile(d, "tests", files, classes, libs, True),
                    "full fixture compilation failed",
                )
                independent(classes, [*v.libs, libs[0]])
                require(
                    all(
                        (classes / (typename(f).replace(".", "/") + ".class")).is_file()
                        for f in files
                    ),
                    "missing test class",
                )
                locked = bytecode(classes)
                row.update(
                    status="COMPILED",
                    inputs={str(p): sha(p) for p in files},
                    classes={str(p.relative_to(classes)): h for p, h in locked.items()},
                )
                names = methods.missing(v.baseline / (label + "-compile.log"))
                if names:
                    try:
                        staged, info, plan = methods.prepare(
                            v, d, files, classes, w.cfg["sources"][0], libs, names
                        )
                        row["methods"] = info
                        v.diagnostic_helpers[label] = (staged, plan)
                    except ERRORS as exc:
                        row["method_review"] = str(exc)[:200]
                v.fixture_runs[label] = (classes, locked, None)
                rows = repeated(v, d / "old", label, v.libs, classes)
                require(locked == bytecode(classes), "test drift")
                row.update(status="REPLAYED", old=summary(rows))
                v.fixture_runs[label] = (classes, locked, rows)
            except ERRORS as exc:
                row["reason"] = str(exc)[:220]
                logs = [
                    d / "old" / step / (label + ".log") for step in ("run", "repeat")
                ]
                if all(
                    f.is_file() and "java.lang.NoClassDefFoundError:" in f.read_text()
                    for f in logs
                ):
                    row["discovery"] = "MISSING_RUNTIME_CLASS"
    except ERRORS as exc:
        data["reason"] = str(exc)[:220]
    save(v.fixture_manifest, data)
    v.fixture_stamp = sha(v.fixture_manifest)


def summary(rows):
    kinds = Counter()
    for _, status, err in rows.values():
        kind = (err or {}).get("type", "").split(".")[-1]
        if kind in {
            "NoSuchMethodError",
            "NoSuchFieldError",
            "NoClassDefFoundError",
            "IncompatibleClassChangeError",
            "IllegalAccessError",
            "AbstractMethodError",
            "UnsupportedClassVersionError",
            "VerifyError",
        }:
            kinds["LINKAGE"] += 1
        else:
            kinds[status] += 1
    return dict(kinds)


def compile_candidate(v, label, libs):
    # Compile unmodified files again, without foreign production classes.
    # Reuse only missing test helpers staged during preflight.
    d = v.root / "fixture-candidate" / label
    d.mkdir(parents=True, exist_ok=True)
    w = copy(v)
    roots = list(v.cfg["sources"])
    staged = v.baseline.parent / "fixture-probe" / label / "helpers"
    if staged.is_dir() and staged not in roots:
        roots.append(staged)
    w.cfg = dict(v.cfg, sources=roots)
    files = v.cfg[label]
    code = w.compile(d, "native", files, d / "native", libs, True)
    if not code:
        independent(d / "native", libs)
    data = dict(compiled=code == 0, missing=sorted(missing_symbols(d / "native.log")))
    helper = getattr(v, "diagnostic_helpers", {}).get(label)
    if code and helper:
        overlay, plan = helper
        added = methods.locked_files(overlay)
        rc = w.compile(d, "projected", [*files, *added], d / "projected", libs, True)
        remaining = missing_symbols(d / "projected.log")
        data["projection"] = row = dict(
            compiled=rc == 0,
            missing=sorted(remaining),
            resolved=sorted(set(data["missing"]) - remaining),
            introduced=sorted(remaining - set(data["missing"])),
        )
        if not rc:
            independent(d / "projected", libs)
            try:
                methods.validate(w, d, plan, libs)
                row["bindings"] = "STABLE"
            except ERRORS as exc:
                row.update(bindings="REVIEW", reason=str(exc)[:180])
        methods.locked_files(overlay)
    return data


def evaluate(v, report):
    runs = getattr(v, "fixture_runs", None)
    if runs is None:
        return
    require(sha(v.fixture_manifest) == v.fixture_stamp, "fixture manifest drift")
    data = dict(mode="DIAGNOSTIC_ONLY", frozen=v.fixture_stamp, suites={})
    for label, (classes, locked, old) in runs.items():
        row = data["suites"][label] = dict(
            status="UNAVAILABLE", old=summary(old) if old else None
        )
        try:
            jar = v.root / "candidate/overlay.jar"
            require(
                locked == bytecode(classes) and sha(jar) == report["artifact"],
                "probe input drift",
            )
            independent(classes, [jar])
            row["target_compile"] = compile_candidate(v, label, [jar, *v.libs])
            new = repeated(
                v, v.root / "fixture-candidate" / label, label, [jar, *v.libs], classes
            )
            require(locked == bytecode(classes), "test drift")
            if not old:
                row.update(status="NO_BASELINE", candidate=summary(new))
                continue
            require(
                old.keys() == new.keys() and all(old[k][0] == new[k][0] for k in old),
                "test inventory drift",
            )
            row.update(
                status="REPLAYED",
                candidate=summary(new),
                changes={
                    k: [old[k][1], new[k][1]] for k in sorted(old) if old[k] != new[k]
                },
            )
        except ERRORS as exc:
            row["reason"] = str(exc)[:220]
    require(
        sha(v.fixture_manifest) == v.fixture_stamp
        and sha(v.root / "candidate/overlay.jar") == report["artifact"]
        and v.fingerprint() == v.lock
        and all(sha(p) == h for p, h in v.test_lock.items()),
        "fixture replay drift",
    )
    save(v.root / "fixture-comparison.json", data)
    report["fixture_diagnostics"] = data
