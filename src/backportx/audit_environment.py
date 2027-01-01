"""Offline reference-module rebuild for supplemental historical verification."""

from collections import Counter
from copy import copy, deepcopy
import re
from zipfile import ZipFile, BadZipFile

from .history import history, source_map, top_level_classes
from .model import Snapshot, require, walk, txt
from .port import package_owner
from .verify import save, sha, typename


def locate(v, target):
    owners = {package_owner(p, s): s for p, s in target.sources.items()}
    require(owners, "empty target")
    modules = set()
    for tests in v.cfg["sources"]:
        if tests.parts[-3:] not in (("src", "test", "java"), ("src", "test", "kotlin")):
            continue
        module = tests.parents[2]
        root = module / "src/main/java"
        files = [
            (root / (owner.replace(".", "/") + ".java"), body)
            for owner, body in owners.items()
        ]
        if all(
            p.is_file() and not p.is_symlink() and p.read_bytes() == s.encode()
            for p, s in files
        ):
            modules.add(module)
    require(
        len(modules) == 1, "no unique historical module matching all original sources"
    )
    names = {owner.replace(".", "/") + ".class" for owner in owners}
    jars = []
    for p in v.cfg["classpath"]:
        if p.is_file():
            with ZipFile(p) as jar:
                if names.issubset(jar.namelist()):
                    jars.append(p)
    require(len(jars) == 1, "missing or ambiguous reference archive")
    return modules.pop(), jars[0]


def reconstruct(v, target):
    """Use the configured historical builder on a *separate* verification context."""
    out = v.root / "historical-environment"
    out.mkdir()
    data = dict(status="UNAVAILABLE")
    v.reconstruction = None
    try:
        module, jar = locate(v, target)
        if "restored_module" in v.cfg:
            require(
                sha(jar) == v.source_check["reference_sha256"],
                "reference changed since source check",
            )
            module = v.cfg["restored_module"]
            data["restoration"] = v.source_check["restoration"]
        w = copy(v)
        w.cfg = deepcopy(v.cfg)
        history(
            dict(
                release=v.cfg["release"],
                rebuild=dict(
                    module=str(module),
                    reference=str(jar),
                    compile_classpath=[str(p) for p in v.cfg["classpath"] if p != jar],
                ),
            ),
            module,
            w.cfg,
        )
        w.lock = w.fingerprint()
        attempt = out
        if "native" in w.cfg:
            from .native_build import rebuild

            data["builder"] = w.cfg["native"]["tool"].name
            code, missing, _ = rebuild(w, out)
        else:
            code, missing, _ = w.rebuild(out)
            if code and "build_deps" in w.cfg:
                from .build_deps import recover

                attempt, code, missing = recover(w, out, code, missing, data)
        spec = w.cfg["rebuild"]
        classes = attempt / "classes"
        compiled = top_level_classes(
            p.relative_to(classes).as_posix() for p in classes.rglob("*.class")
        )
        data.update(
            reference=sha(jar),
            module=str(module),
            release=w.cfg["release"],
            expected=len(spec["expected"]),
            expected_by_release=dict(Counter(spec["releases"].values())),
            compiled=len(compiled),
            unmatched=sorted(compiled ^ spec["expected"]),
            exit=code,
        )
        require(
            not code,
            "historical compilation or class version check failed, see "
            + str((attempt / "rebuild.json").relative_to(out)),
        )
        require(
            not missing and compiled == spec["expected"],
            "reference class inventory differs",
        )
        require(w.fingerprint() == w.lock, "historical sources changed")
        v.reconstruction = (
            w,
            jar,
            classes,
            {p: sha(p) for p in classes.rglob("*.class")},
        )
        data["status"] = "REBUILT"
    except (KeyError, ValueError, OSError, BadZipFile) as exc:
        data["reason"] = str(exc)[:250]
    save(out / "environment.json", data)
    v.rebuild_info = data
    return data


def rebuilt_libraries(v, target):
    worker, jar, classes, locked = v.reconstruction
    require(
        worker.fingerprint() == worker.lock
        and locked == {p: sha(p) for p in classes.rglob("*.class")},
        "historical rebuild drift",
    )
    units, _ = source_map(worker.cfg["rebuild"])
    for path, body in target.sources.items():
        key = package_owner(path, body).replace(".", "/") + ".java"
        require(units.get(key) == body, "historical source mismatch for " + key)
    require(jar in v.libs, "missing historical reference")
    return [classes if lib == jar else lib for lib in v.libs]


def related(snapshot, roots, exclude):
    """Prefer historical naming conventions, else inspect same-package references."""
    from .testbridge import discover

    found = {}
    for path, source in sorted(snapshot.sources.items()):
        unit = Snapshot({path: source})
        owner = package_owner(path, source)
        if owner not in unit.classes:
            continue
        exact = discover(unit, roots, exclude)
        if exact:
            found[owner] = exact
            continue
        pkg, _, short = owner.rpartition(".")
        refs = {}
        for root in roots:
            folder = root / pkg.replace(".", "/")
            for f in sorted(folder.glob("*.java")):
                if not re.fullmatch(r"(?:Test.+|.+Tests?)", f.stem):
                    continue
                require(
                    not f.is_symlink() and f.resolve().is_relative_to(root.resolve()),
                    "test outside trusted root",
                )
                text = f.read_text()
                if short not in text:
                    continue
                probe = Snapshot({f.name: text})
                meta = probe.files[f.name]
                if meta["package"] != pkg or typename(f) not in probe.classes:
                    continue
                if any(
                    i.endswith("." + short + ";") and i != "import " + owner + ";"
                    for i in meta["imports"]
                ):
                    continue
                if any(
                    n.type in ("identifier", "type_identifier") and txt(n) == short
                    for m in probe.members.values()
                    if m.body
                    for n in walk(m.body)
                ):
                    require(
                        f.resolve() not in exclude and typename(f) not in refs,
                        "overlapping or ambiguous historical tests",
                    )
                    refs[typename(f)] = f
        found[owner] = list(refs.values())
    return found
