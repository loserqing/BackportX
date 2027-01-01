"""Experimental pure-Python snapshot adapter for external verification."""

import ast
import difflib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from importlib import metadata
from pathlib import Path

from . import external
from .model import require
from .reproducibility import assertion_signature
from .verification_matrix import evaluate
from .verify import save

TREES = ("before", "after", "target")
SUITES = ("focus", "control", "legacy")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def tree_id(files):
    return sha(json.dumps(files, sort_keys=True).encode())


def read_tree(root, production):
    require(root.is_dir(), f"missing input directory: {root}")
    files = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        require(not path.is_symlink(), f"symlink in input: {rel}")
        if path.is_dir() or "__pycache__" in rel.parts:
            continue
        require(path.is_file(), f"not a regular file: {rel}")
        if path.suffix != ".py":
            require(
                path.name == "py.typed" or path.suffix == ".pyi",
                f"provide a Python-only snapshot: {rel}",
            )
            continue
        if production:
            require(".git" not in rel.parts, f"invalid production path: {rel}")
        files[rel.as_posix()] = path.read_bytes().decode("utf8")
    require(files, f"empty Python input: {root}")
    return files


def write_tree(root, sources):
    for name, text in sources.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf8"))


def reference(cfg, base, original):
    if "reference" not in cfg:
        return None, None
    wheel = base / cfg["reference"]
    data = wheel.read_bytes()
    require(sha(data) == cfg["reference_sha256"], "historical wheel digest mismatch")

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        headers = [n for n in names if n.endswith(".dist-info/WHEEL")]
        require(
            len(headers) == 1
            and len(set(names)) == len(names)
            and b"root-is-purelib: true" in z.read(headers[0]).lower().splitlines()
            and not any(n.endswith((".so", ".pyd", ".pyc", ".pth")) for n in names),
            "expected a pure Python reference wheel",
        )
        # Never extract archive paths or install the wheel. Only materialize
        # the adapter's known production paths after a byte-for-byte match.
        names = {n for n in names if n.endswith(".py")}
        if names != original.keys() or any(
            z.read(n) != original[n].encode() for n in names
        ):
            return None, "HISTORICAL_SOURCES_DIFFER"
        return {n: z.read(n).decode() for n in names}, None


def check_api(old, new, changed):
    import griffe

    changes = []
    for name in sorted(changed):
        module = ".".join(Path(name).with_suffix("").parts).removesuffix(".__init__")
        modules = [
            griffe.visit(module, filepath=Path(name), code=source[name])
            for source in (old, new)
        ]
        changes.extend(
            f"{name}: {c.obj.path}: {c}" for c in griffe.find_breaking_changes(*modules)
        )
    return changes


def observe(folder, stage, sources, tests, changed):
    # Test commands only run in disposable copies. Each stage starts with an
    # empty HOME and fresh interpreter; this is not an OS security sandbox.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        write_tree(root / "src", sources)
        for name, files in tests.items():
            write_tree(root / name, files)
        (root / "pytest.ini").write_text("[pytest]\n")
        save(root / "changed.json", sorted(changed))
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
        env.update(HOME=str(root), TMPDIR=str(root), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
        cmd = [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).with_name("pytest_worker.py")),
            *tests,
        ]
        log = folder / (stage + ".log")
        with log.open("wb") as stream:
            result = subprocess.run(
                cmd,
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                timeout=120,
                check=False,
            )
        output = root / "observed.json"
        require(
            result.returncode in (0, 1) and output.is_file(),
            f"{stage}: pytest did not complete, see {log.name}",
        )
        data = json.loads(output.read_bytes())
        messages = data.pop("assertions")
        for cases in data["results"].values():
            for node, status in cases.items():
                if status.startswith("ASSERT:"):
                    signature = assertion_signature(messages[node], root)
                    cases[node] = (
                        status + ":" + signature
                        if signature is not None
                        else "NON_PORTABLE:" + status
                    )
        if messages:
            save(folder / (stage + "-assertions.json"), messages)
        save(folder / (stage + ".json"), data)
        require(
            data["exit"] == result.returncode and not data["invalid"],
            f"{stage}: incomplete or invalid pytest execution, see {stage}.json",
        )
        require(
            read_tree(root / "src", True) == sources
            and all(
                read_tree(root / name, False) == files for name, files in tests.items()
            ),
            f"{stage}: source or test drift",
        )
        require(
            data["results"].keys() == tests.keys() and all(data["results"].values()),
            f"{stage}: empty suite",
        )
        failed = any(v != "PASS" for g in data["results"].values() for v in g.values())
        require(
            bool(result.returncode) == failed, f"{stage}: inconsistent pytest outcome"
        )
        return data


def coverage_gaps(trees, evidence, changed):
    """Require changed statements to run in the actual paired regression cases."""
    gaps = []
    for stage, data in evidence.items():
        for group, cases in data["results"].items():
            if not set(cases).intersection(data["hits"]):
                gaps.append(f"{stage}:{group}:no production coverage")
    for left, right in (("before", "after"), ("target", "candidate")):
        focus = evidence[left]["results"]["focus"]
        failing = {key for key, v in focus.items() if v.startswith("ASSERT:")}
        if not failing:
            continue  # The independent gate vetoes an already-green baseline.
        touched = set()
        for name in sorted(changed):
            lines = [trees[k][name].splitlines() for k in (left, right)]
            delta = difflib.SequenceMatcher(None, *lines, autojunk=False)
            exercised = set()
            for op, i, j, a, b in delta.get_opcodes():
                if op == "equal":
                    continue
                for stage, start, end in ((left, i, j), (right, a, b)):
                    statements = evidence[stage]["lines"][name]
                    for line in map(str, range(start + 1, end + 1)):
                        if line not in statements:
                            continue
                        hits = failing.intersection(statements[line])
                        if not hits:
                            gaps.append(f"{stage}:{name}:{line}")
                        exercised.update(hits)
            if not exercised:
                gaps.append(f"{right}:{name}:no changed statement exercised")
            touched.update(exercised)
        gaps.extend(f"{right}:{k}" for k in sorted(failing - touched))
    return gaps


def body_changes(old, new, changed):
    """Index existing functions only. Flag ambiguous or module-level edits for review."""

    def index(text):
        tree = ast.parse(text)
        bodies = {}
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Module, ast.ClassDef)):
                continue
            functions = [
                f
                for f in node.body
                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            counts = Counter(f.name for f in functions)
            # Leave overloads, property pairs and other ambiguous definitions
            # in the compared tree. Any edit to them still vetoes acceptance.
            for fn in functions:
                if counts[fn.name] == 1:
                    key = (
                        node.name + "." if isinstance(node, ast.ClassDef) else ""
                    ) + fn.name
                    if key in bodies:
                        return None, {}
                    bodies[key] = (fn.lineno - 1, fn.end_lineno, ast.dump(fn))
                    fn.body = []
        return ast.dump(tree), bodies

    changes = {}
    for path in sorted(changed):
        left, before = index(old[path])
        right, after = index(new[path])
        if not left or left != right or before.keys() != after.keys():
            return {}
        for key, (i, j, body) in before.items():
            a, b, update = after[key]
            if body != update:
                changes[(path, key)] = (i, j, a, b)
    return changes


def confirm_changes(out, trees, tests, evidence, changed):
    old, new = trees["target"], trees["candidate"]
    upstream = body_changes(trees["before"], trees["after"], changed)
    edits = body_changes(old, new, changed)
    if not upstream or upstream.keys() != edits.keys():
        return {"scope": "UNCONFIRMED"}
    baseline = evidence["target"]["results"]
    confirmed = {}
    for n, ((path, key), (i, j, a, b)) in enumerate(edits.items()):
        # With one changed function the exact reverse patch is already the probe.
        probe = evidence["rollback"]
        if len(edits) > 1:
            lines = new[path].splitlines(keepends=True)
            lines[a:b] = old[path].splitlines(keepends=True)[i:j]
            sources = {**new, path: "".join(lines)}
            probe = observe(out, f"restore-{n}", sources, tests, changed)
        outcomes = probe["results"]
        failures = {k: v for k, v in outcomes["focus"].items() if v != "PASS"}
        matched = (
            failures
            and all(
                v.startswith("ASSERT:") and baseline["focus"].get(k) == v
                for k, v in failures.items()
            )
            and baseline["focus"].keys() == outcomes["focus"].keys()
            and all(outcomes[k] == baseline[k] for k in ("control", "legacy"))
        )
        confirmed[f"{path}:{key}"] = "CONFIRMED" if matched else "UNCONFIRMED"
    return confirmed


def configure(args, cfg, port):
    require(
        args.upstream is None and args.target is None,
        "Python currently needs snapshot directories",
    )
    keys = set(TREES + SUITES)
    require(
        isinstance(cfg, dict)
        and set(cfg) in (keys, keys | {"reference", "reference_sha256"})
        and all(isinstance(v, str) and v.strip() for v in cfg.values()),
        "expected before, after, target, focus, control, legacy paths and optional reference + reference_sha256",
    )
    paths = {k: (args.config.resolve().parent / cfg[k]).resolve() for k in keys}
    require(
        len({paths[k] for k in SUITES}) == len(SUITES),
        "expected distinct focus, control and legacy directories",
    )
    require(
        all(
            not paths[k].is_relative_to(paths[n])
            and not paths[n].is_relative_to(paths[k])
            for k in SUITES
            for n in TREES
        ),
        "keep tests separate from production snapshots",
    )
    args.inputs = paths
    return args


def prepare(submission, out):
    args = submission.options
    cfg, paths = submission.cfg, args.inputs
    versions = {p: metadata.version(p) for p in ("pytest", "coverage", "griffe")}
    inputs = {k: read_tree(paths[k], k in TREES) for k in (*TREES, *SUITES)}
    originals = inputs
    if getattr(args, "native_cases", None):
        from .native_cases import python_tests

        inputs = {k: dict(v) for k, v in originals.items()}
        python_tests(args.native_cases, inputs, out)
    trees = {k: inputs[k] for k in TREES}
    before, after, old = (trees[k] for k in TREES)
    require(
        before.keys() == after.keys(),
        "only existing upstream Python files are supported",
    )
    changed = {n for n in before if before[n] != after[n]}
    require(changed and changed <= old.keys(), "missing aligned production change")
    for name in changed:
        rel = Path(name)
        require(
            not ({"test", "tests"} & set(rel.parts))
            and not rel.name.startswith("test_")
            and rel.name != "conftest.py"
            and not rel.name.endswith("_test.py"),
            f"test path in patch scope: {rel}",
        )
    reference_tree, mismatch = reference(cfg, args.config.resolve().parent, old)
    frozen = {
        "language": "python",
        "python": sys.version,
        "tools": versions,
        "snapshots": {k: tree_id(v) for k, v in inputs.items()},
        "patch_sha256": submission.patch_sha256,
        "reference_sha256": cfg.get("reference_sha256"),
    }
    save(out / "frozen.json", frozen)
    (out / "candidate.patch").write_bytes(submission.submitted)
    scope = {n: old[n] for n in changed}

    def measure(applied, restored):
        candidate = trees["candidate"] = {**old, **applied}
        trees["rollback"] = {**old, **restored}
        if reference_tree is not None:
            trees["reference"] = reference_tree
        for name, text in candidate.items():
            compile(text.encode(), name, "exec", dont_inherit=True)
        api_breaks = check_api(old, candidate, changed)
        from . import python_attribution

        controls, scope_info = python_attribution.plan(trees, changed)
        save(out / "attribution-plan.json", scope_info)
        evidence = {}
        for stage, sources in trees.items():
            groups = SUITES[:2] if stage in ("before", "after") else SUITES
            tests = {k: inputs[k] for k in groups}
            evidence[stage] = observe(out, stage, sources, tests, changed)
        tests = {k: inputs[k] for k in SUITES}
        confirmation = confirm_changes(out, trees, tests, evidence, changed)
        replay = observe(out, "repeat", candidate, tests, changed)
        uncovered, attribution, probes = python_attribution.measure(
            out,
            trees,
            changed,
            inputs,
            evidence,
            controls,
            scope_info,
            observe,
            coverage_gaps,
        )
        save(out / "attribution.json", attribution)
        audit = [mismatch] if mismatch else []
        if replay != evidence["candidate"]:
            audit.append("UNSTABLE_CANDIDATE")
        if "UNCONFIRMED" in confirmation.values():
            audit.append("CHANGE_NOT_PROVEN")
        if "reference" in cfg:
            require(
                sha((args.config.resolve().parent / cfg["reference"]).read_bytes())
                == cfg["reference_sha256"],
                "historical wheel drift",
            )
        require(
            json.loads((out / "repeat.json").read_bytes()) == replay
            and (out / "candidate.patch").read_bytes() == submission.submitted
            and json.loads((out / "frozen.json").read_bytes()) == frozen
            and all(read_tree(paths[k], k in TREES) == v for k, v in originals.items())
            and all(
                json.loads((out / (k + ".json")).read_bytes()) == v
                for k, v in {**evidence, **probes}.items()
            )
            and json.loads((out / "attribution-plan.json").read_bytes()) == scope_info,
            "frozen input or evidence drift",
        )
        decision = evaluate(
            {k: v["results"] for k, v in evidence.items()},
            api_breaks=api_breaks,
            uncovered=uncovered,
            audit_blockers=audit,
        )
        if not decision["accepted"]:
            decision["reason"] = ", ".join(
                decision["historical_acceptance"]["blockers"]
                + decision["historical_audit"]["blockers"]
            )
        decision["next_step"] = (
            "Review the selected evidence and run full project CI."
            if decision["accepted"]
            else "Inspect the blockers and per-stage logs."
        )
        decision.update(
            attribution=attribution,
            observations={
                **evidence,
                **probes,
                "attribution": attribution,
                "repeat": replay,
                "confirmed": confirmation,
            },
            body_replay=confirmation,
            compiled=True,
            candidate=tree_id(candidate),
            patch_sha256=submission.patch_sha256,
            model_calls=0,
            snapshot_ids={k: tree_id(v) for k, v in trees.items()},
        )
        return decision

    return external.Plan(scope, measure)
