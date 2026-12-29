"""Bind observed execution IDs to source declarations before freezing the gate."""

from pathlib import Path
import re

from .model import require
from .precision import resolve
from .toolchain import digest as sha


def simple(case, uid):
    match = re.fullmatch(r"([\w$]+(?:\.[\w$]+)*)#([\w$]+)(\(\))?", case)
    if not match or not isinstance(uid, str):
        return None
    owner, method, params = match.groups()
    expected = (
        f"[engine:junit-jupiter]/[class:{owner}]/[method:{method}()]"
        if params
        else f"[engine:junit-vintage]/[runner:{owner}]/[test:{method}({owner})]"
    )
    return owner + "#" + method if uid == expected else None


def inspect_classes(jdk, cp, root, classes, label, keys):
    from .verify import command, cp as classpath

    if not keys or not classes.is_dir():
        return {}
    data = root / (label + ".txt")
    data.write_text("\n".join(sorted(keys)) + "\n")
    rc, text = command(
        root,
        label,
        [
            jdk / "java",
            "-cp",
            classpath([root, classes, *cp]),
            "InheritedTests",
            classes,
            data,
        ],
    )
    require(not rc, "test declaration lookup failed")
    result = {}
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 3 or fields[0] not in keys:
            continue
        key, method, path = fields
        chain = path.split(",")
        require(
            key not in result
            and all(re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", n) for n in chain)
            and chain[0] == key.split("#")[0]
            and method == chain[-1] + "#" + key.split("#")[1] + "()"
            and len(set(chain)) == len(chain) >= 1,
            "invalid declaration proof",
        )
        result[key] = (method, chain)
    return result


def bind(plan, suites, baseline, work, jdk, libs):
    """Only attach exact aliases. Unknown, overridden and generated cases stay unresolved."""
    from .verify import command

    methods = plan.get("methods", {})
    if plan.get("status") != "READY":
        return plan
    focus = suites.get("focus", {})
    control = suites.get("control", {})
    wanted = {
        k: stem
        for k, row in focus.items()
        if not resolve(methods, k)
        and (stem := simple(k, row[0]))
        and (k not in control or control[k][0] == row[0])
    }
    if not wanted:
        return plan
    work.mkdir(parents=True, exist_ok=False)
    try:
        code, _ = command(
            work,
            "compile",
            [
                jdk / "javac",
                "-proc:none",
                "-d",
                work,
                Path(__file__).with_name("InheritedTests.java"),
            ],
        )
        require(not code, "test declaration helper unavailable")

        # Work is separate from the class trees, including during archived replay.
        def inspect(label, keys):
            return inspect_classes(
                jdk, libs, work, baseline / (label + "-classes"), label, keys
            )

        declared = inspect("focus", set(wanted.values()))
        controls = inspect("control", {v for k, v in wanted.items() if k in control})
        aliases = {}
        locks = {}
        for k, stem in sorted(wanted.items()):
            if stem not in declared:
                continue
            key, chain = declared[stem]
            if methods.get(key[:-2]) != [key]:
                continue
            if k in control and controls.get(stem) != declared[stem]:
                continue
            for cls in chain:
                path = cls.replace(".", "/") + ".class"
                if path not in locks:
                    locks[path] = sha(baseline / "focus-classes" / path)
            aliases[k] = key
        if not aliases:
            return plan
        # A concrete fixture may also contribute its own tests. Only accept a
        # non-overriding peer with the same execution ID, owner and exact class
        # bytes in both baseline suites. Never guess a target from its name.
        children = {k.split("#")[0] for k in aliases}
        names = {k.split("#", 1)[1] for k in methods if "#" in k}
        peers = {}
        for k, stem in sorted(wanted.items()):
            owner, symbol = stem.split("#")
            if owner not in children or symbol in names or k not in control:
                continue
            binding = (stem + "()", [owner])
            if declared.get(stem) != binding or controls.get(stem) != binding:
                continue
            rel = owner.replace(".", "/") + ".class"
            if sha(baseline / "control-classes" / rel) == locks[rel]:
                peers[k] = binding[0]
        return dict(
            plan,
            methods={**methods, **{"@" + k: [v] for k, v in (aliases | peers).items()}},
            inherited=aliases,
            unchanged=sorted(set(plan.get("unchanged", [])) | set(peers.values())),
            verified_peers=peers,
            identity_classes=locks,
        )
    except (ValueError, OSError):
        return dict(plan, identity_unavailable=True)


def intact(plan, classes):
    try:
        return all(
            sha(classes / path) == stamp
            for path, stamp in plan.get("identity_classes", {}).items()
        )
    except OSError:
        return False
