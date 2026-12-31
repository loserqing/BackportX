"""Offline reconstruction for a single Java classpath module and its test selectors."""

from pathlib import Path
import re
from zipfile import ZipFile, BadZipFile

from .toolchain import class_release
from .model import Snapshot, require, txt, name, tokens


def top_level_classes(names):
    return {
        n
        for n in names
        if n.endswith(".class")
        and not n.startswith("META-INF/")
        and Path(n).name not in ("module-info.class", "package-info.class")
        and "$" not in n
    }


def history(raw, base, cfg):
    spec = raw["rebuild"]
    require(isinstance(spec, dict), "expected rebuild object")
    module = (base / spec["module"]).resolve()
    root = module / "src/main/java"
    reference = (base / spec["reference"]).resolve()
    require(
        root.is_dir() and reference in cfg["classpath"] and reference.is_file(),
        "need historic module and reference JAR on classpath",
    )
    deps = spec.get("compile_classpath", [])
    require(isinstance(deps, list), "expected compile_classpath list")
    deps = [(base / p).resolve() for p in deps]
    require(
        all(p in cfg["classpath"] and p != reference and p.is_file() for p in deps),
        "compile dependencies must be separate classpath JARs",
    )
    try:
        with ZipFile(reference) as jar:
            names = top_level_classes(jar.namelist())
            require(names, "empty reference module")
            require(
                len(jar.namelist()) == len(set(jar.namelist())),
                "duplicate reference entries",
            )
            releases = {}
            for n in sorted(names):
                with jar.open(n) as f:
                    releases[n] = class_release(f.read(8))
            versions = set(releases.values())
            require(
                versions <= {6, 7, 8, 11, 17, 21},
                "unsupported reference bytecode",
            )
            release = str(max(versions))
            require(
                raw.get("release", "auto") == "auto" or release == str(raw["release"]),
                "reference bytecode disagrees with release",
            )
            props = [
                n
                for n in jar.namelist()
                if n.startswith("META-INF/maven/") and n.endswith("/pom.properties")
            ]
            version = None
            if len(props) == 1:
                v = re.search(rb"^version=([\w.+-]+)\s*$", jar.read(props[0]), re.M)
                if v:
                    version = v[1].decode()
    except BadZipFile as exc:
        raise ValueError("invalid reference JAR") from exc
    cfg["release"] = release
    cfg["classpath"].remove(reference)
    cfg["rebuild"] = dict(
        module=module,
        root=root,
        reference=reference,
        version=version,
        expected=names,
        releases=releases,
        deps=deps,
    )
    # No target binaries are permitted to mask a missing source or a removed class.
    for dep in cfg["classpath"]:
        if dep.is_dir():
            clash = any((dep / n).is_file() for n in names)
        else:
            try:
                with ZipFile(dep) as jar:
                    clash = not names.isdisjoint(jar.namelist())
            except BadZipFile as exc:
                raise ValueError("invalid classpath JAR") from exc
        require(not clash, "target classes also present in " + dep.name)
    templates = root.with_name("java-templates")
    cfg["production"] += [reference, root] + ([templates] if templates.is_dir() else [])


def source_map(spec):
    root = spec["root"]
    units = {}
    skipped = []
    for directory in [root, root.with_name("java-templates")]:
        if not directory.is_dir():
            continue
        require(not directory.is_symlink(), "linked source root")
        for p in sorted(directory.rglob("*")):
            require(not p.is_symlink(), "linked source")
            if not p.is_file() or p.suffix != ".java":
                continue
            path = p.relative_to(directory).as_posix()
            if p.name == "module-info.java":
                skipped.append(path)
                continue
            require(path not in units, "duplicate Java unit " + path)
            text = p.read_bytes().decode()
            if directory != root:
                require(
                    spec["version"] and re.fullmatch(r"[\w.+-]+", spec["version"]),
                    "missing historical project version",
                )
                text = text.replace("${project.version}", spec["version"])
                require("${" not in text, "unresolved Java template")
            units[path] = text
    require(units, "empty module")
    return units, skipped


def materialize(spec, folder, target=None, candidate=None):
    data, skipped = source_map(spec)
    touched = {}
    if candidate:
        require(
            target and candidate.sources.keys() == target.sources.keys(),
            "candidate scope changed",
        )
        for path, content in candidate.sources.items():
            # Accept module-relative as well as repository-relative Java paths.
            key = path.split("src/main/java/")[-1]
            require(
                key in data
                and key not in touched
                and data[key] == target.sources[path],
                "target is not the historical source: " + path,
            )
            data[key] = content
            touched[key] = True
        require(touched, "no changed classes")
    files = []
    for key, content in data.items():
        f = folder / "production" / key
        f.parent.mkdir(exist_ok=True, parents=True)
        f.write_bytes(content.encode())
        files.append(f)
    return (
        files,
        [
            f
            for f in files
            if f.relative_to(folder / "production").as_posix() in touched
        ],
        skipped,
    )


def selectors(files, roots):
    """An abstract JUnit base contributes tests through its concrete direct subclasses."""
    selected = []
    units = list(files)

    def types(p):
        tree = Snapshot({p.name: p.read_text()})
        f = tree.files[p.name]
        for node in f["root"].named_children:
            if node.type == "class_declaration" and name(node) == p.stem:
                mods = next(
                    (x for x in node.named_children if x.type == "modifiers"), None
                )
                abstract = bool(mods and "abstract" in tokens(mods))
                return (
                    f["package"],
                    abstract,
                    txt(node.child_by_field_name("superclass")),
                )
        return f["package"], False, ""

    for p in files:
        pkg, abstract, _ = types(p)
        prefix = pkg + "." if pkg else ""
        if not abstract:
            selected.append(prefix + p.stem)
            continue
        children = {}
        for root in roots:
            for child in sorted((root / pkg.replace(".", "/")).glob("*.java")):
                if child.stem == p.stem or p.stem not in child.read_text():
                    continue
                subpkg, isabstract, parent = types(child)
                if (
                    subpkg == pkg
                    and not isabstract
                    and re.fullmatch(
                        r"extends\s+(?:"
                        + re.escape(prefix)
                        + r")?"
                        + re.escape(p.stem)
                        + r"(?:<.*>)?",
                        parent,
                    )
                ):
                    require(child.stem not in children, "ambiguous concrete test")
                    children[child.stem] = child
        require(children, "no concrete test subclass for " + p.stem)
        for stem, child in children.items():
            if stem not in {f.stem for f in files}:
                units.append(child)
            selected.append(prefix + stem)
    return list(dict.fromkeys(units)), list(dict.fromkeys(selected))


def compile_groups(spec, files, production):
    """Group by original class version. Never put the reference on javac's path."""
    releases = spec["releases"]
    groups = {}
    default = max(releases.values())
    for path in files:
        owner = path.relative_to(production).with_suffix(".class").as_posix()
        release = releases.get(owner, default)
        groups.setdefault(release, []).append(path)
    return sorted(groups.items())


def verify_releases(spec, classes):
    missing, wrong = [], {}
    for entry, expected in spec["releases"].items():
        path = classes / entry
        if not path.is_file():
            missing.append(entry)
            continue
        with path.open("rb") as f:
            actual = class_release(f.read(8))
        if expected != actual:
            wrong[entry] = dict(expected=expected, actual=actual)
    return sorted(missing), wrong
