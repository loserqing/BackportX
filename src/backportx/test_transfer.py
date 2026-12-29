"""Rebuild a frozen JUnit slice for diagnostics without changing any acceptance inputs."""

from copy import copy
import re

from .behavior import repeated
from .fixture_recovery import independent
from .historical_audit import bytecode
from .migration import identifiers
from .model import digest, require, txt
from .port import apply_edits
from .testport import compile_helpers, write_sources
from .verify import save
from .witness import isolate


def prune(snap, paths, log):
    """Only remove explicit javac-rejected imports with no source use in the slice."""
    edits = []
    for path, file in zip(snap.sources, paths, strict=True):
        nodes = snap.files[path]["root"].named_children
        used = set()
        for n in nodes:
            if n.type != "import_declaration":
                used.update(identifiers(n))
        lines = set(
            re.findall("^" + re.escape(str(file)) + r":(\d+): error:", log, re.M)
        )
        for n in nodes:
            if n.type != "import_declaration" or str(n.start_point[0] + 1) not in lines:
                continue
            match = re.fullmatch(
                r"import\s+(?:static\s+)?(?:[\w$]+\.)+([\w$]+);", txt(n)
            )
            if match and match[1] not in used:
                edits.append((path, n.start_byte, n.end_byte, ""))
    return apply_edits(snap, edits), len(edits)


def migrate(v, root, plan, history, compile_api):
    sliced = isolate(plan, v.cfg["focus"])
    worker = copy(v)
    worker.cfg = dict(
        v.cfg,
        sources=list(v.cfg["sources"]),
        focus=write_sources(root / "sources", sliced),
    )
    diag = dict(original=sliced.id, diagnostic_only=True, removed_imports=0, helpers=[])
    save(root / "slice.json", dict(snapshot=sliced.id, methods=plan["intent"]))

    def compile_at(name, libs):
        d = root / name
        d.mkdir()
        worker.baseline = d
        classes = d / "focus-classes"
        if worker.compile(d, "focus-compile", worker.cfg["focus"], classes, libs, True):
            return None
        independent(classes, libs)
        return classes

    try:
        libs = list(v.libs)
        classes = compile_at("isolated", libs)
        if classes is None:
            sliced, count = prune(
                sliced,
                worker.cfg["focus"],
                (worker.baseline / "focus-compile.log").read_text(),
            )
            if count:
                diag["removed_imports"] = count
                worker.cfg["focus"] = write_sources(root / "trimmed", sliced)
                classes = compile_at("imports", libs)
        if classes is None and history:
            diag["helpers"] = compile_helpers(
                worker, history, worker.baseline, sliced, libs
            )
            if diag["helpers"]:
                classes = compile_at("helpers", libs)
        diag.update(snapshot=sliced.id, mode="NATIVE_SLICE")
        if classes is None:
            diag["mode"] = "COMPILE_ONLY_API"
            api, providers = compile_api()
            diag["providers"] = providers
            classes = compile_at("linked", [api, *libs])
        require(classes, "isolated_tests_unavailable")
        for key in plan["targets"]:
            require(
                digest(txt(sliced.members[key].node))
                == plan["intent"][key]["method_digest"],
                "target test changed",
            )
        independent(classes, libs)
        # Always run against the untouched legacy runtime. Never install these
        # classes on the verifier, or ship compile-only constants as evidence.
        locked = bytecode(classes)
        rows = repeated(v, root / "reference", "focus", libs, classes)
        require(locked == bytecode(classes), "test drift")
        diag["stable"] = True
        return classes, rows, diag["mode"]
    finally:
        save(root / "migration.json", diag)
