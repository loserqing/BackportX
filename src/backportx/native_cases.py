"""Project-owned bindings. Only normalized data crosses the source boundary."""

import ast
import base64
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .model import require
from .toolchain import digest
from .verify import save


def symbol(name, dotted=False):
    pattern = r"[A-Za-z_][A-Za-z0-9_]*"
    if dotted:
        pattern += r"(?:\.[A-Za-z_][A-Za-z0-9_]*)*"
    require(
        isinstance(name, str) and re.fullmatch(pattern, name),
        "invalid native identifier",
    )
    return name


def scalar(value):
    require(
        value is None or type(value) in (str, bool, int),
        "expected scalar binding value",
    )
    if isinstance(value, str):
        require(len(value) <= 4096, "oversized string")
        value.encode("utf8")
    return value


def java_literal(value, kind=None):
    if value is None:
        return "(String) null" if kind == "string" else "null"
    if type(value) is str:
        # Avoid Java's pre-lexical Unicode escapes and any source interpolation.
        encoded = base64.b64encode(value.encode()).decode()
        return f'new String(java.util.Base64.getDecoder().decode("{encoded}"), java.nio.charset.StandardCharsets.UTF_8)'
    if type(value) is int:
        require(-(2**31) <= value < 2**31, "Java binding requires signed int32")
    return json.dumps(value)


@dataclass
class Binding:
    spec: dict
    proposal: dict
    language: str
    pins: dict
    binding_sha256: str
    ids: dict = field(default_factory=dict)
    discovery: tuple | None = None

    def check(self):
        if self.discovery:
            from .api_binding import inputs
            from .model import digest as snapshot_digest

            paths, expected = self.discovery
            require(
                {k: snapshot_digest(v) for k, v in inputs(paths, self.language).items()}
                == expected,
                "binding source or test drift",
            )
        require(
            all(digest(p) == h for p, h in self.pins.items()), "behavior input drift"
        )

    def cases(self):
        spec = self.spec
        arguments = spec["args"]
        init = spec.get("setup", {})
        state = spec.get("state", {})
        require(
            isinstance(arguments, list)
            and len(set(arguments)) == len(arguments)
            and not set(arguments) & init.keys(),
            "ambiguous argument mapping",
        )
        require(spec.get("factory") or not (init or state), "state needs a receiver")
        for rule in self.proposal["obligations"]:
            require(
                rule["kind"] in ("repair", "preserve"),
                "addition requires independent API evidence and is not supported",
            )
            require(
                set(arguments) | init.keys() == rule["inputs"].keys(),
                "binding input mismatch",
            )
            for case in rule["cases"]:
                expect = case["expect"]
                require(
                    expect.get("state", {}).keys() == state.keys(),
                    "state projection mismatch",
                )
                if "raises" in expect:
                    require(
                        expect["raises"] in spec.get("exceptions", {}), "unmapped error"
                    )
                elif spec.get("void"):
                    require(expect["returns"] is None, "void call requires null")
                for value in [
                    *case["given"].values(),
                    expect.get("returns"),
                    *expect.get("state", {}).values(),
                ]:
                    scalar(value)
                yield rule, case

    def render(self):
        spec = self.spec
        java = self.language == "java"
        obj = spec.get("factory")
        if "factory" in spec:
            symbol(obj, True)
        operation = symbol(spec["call"], not obj)
        if not obj:
            require("." in operation, "use a qualified static entry")
        result = {"focus": [], "legacy": []}
        for i, (rule, case) in enumerate(self.cases()):
            require(i < 256, "too many native cases")
            given, expected = case["given"], case["expect"]

            def literal(key, given=given):
                value = given[key]
                return (
                    java_literal(value, spec.get("null_types", {}).get(key))
                    if java
                    else repr(value)
                )

            statements = []
            if not java:
                path, _, member = (obj or operation).rpartition(".")
                require(path, "expected Python module")
                statements.append(f"from {path} import {member} as _entry")
            if obj:
                statements.append(
                    f"{obj} receiver = new {obj}();" if java else "receiver = _entry()"
                )
                for key, setup in spec.get("setup", {}).items():
                    require(
                        set(setup) <= {"method", "prefix"}
                        and isinstance(setup.get("prefix", []), list),
                        "invalid setup",
                    )
                    method = symbol(setup["method"])
                    if given[key] is None:
                        continue
                    prefix = [
                        java_literal(scalar(v)) if java else repr(scalar(v))
                        for v in setup.get("prefix", [])
                    ]
                    params = ", ".join([*prefix, literal(key)])
                    statements.append(
                        f"receiver.{method}({params})" + (";" if java else "")
                    )
            entry = (
                "receiver." + operation if obj else (operation if java else "_entry")
            )
            call = entry + "(" + ", ".join(literal(k) for k in spec["args"]) + ")"

            def compare(expression, value):
                if java:
                    literal_value = java_literal(value)
                    if value is None:
                        return [
                            f"org.junit.jupiter.api.Assertions.assertNull({expression});"
                        ]
                    return [
                        f"org.junit.jupiter.api.Assertions.assertEquals({literal_value}, {expression});"
                    ]
                return [
                    f"_actual = {expression}",
                    f"assert type(_actual) is type({value!r}) and _actual == {value!r}",
                ]

            if "raises" in expected:
                error = symbol(spec["exceptions"][expected["raises"]], True)
                if java:
                    statements.append(
                        f"org.junit.jupiter.api.Assertions.assertThrowsExactly({error}.class, () -> {call});"
                    )
                else:
                    if "." in error:
                        module, _, error = error.rpartition(".")
                        statements.append(f"from {module} import {error} as _error")
                    else:
                        statements.append(f"_error = {error}")
                    statements.extend(
                        [
                            "try:",
                            f"    {call}",
                            "except _error as exc:",
                            "    assert type(exc) is _error",
                            "else:",
                            "    assert False, 'expected exception'",
                        ]
                    )
            elif java and spec.get("void"):
                statements.append(call + ";")
            else:
                statements.extend(compare(call, expected["returns"]))
            for key, method in spec.get("state", {}).items():
                statements.extend(
                    compare(f"receiver.{symbol(method)}()", expected["state"][key])
                )
            name = ("backportxCase" if java else "test_backportx_case_") + str(i)
            body = "\n    ".join(statements)
            text = (
                f"@org.junit.jupiter.api.Test void {name}() {{\n    {body}\n}}"
                if java
                else f"def {name}():\n    {body}\n"
            )
            suite = "focus" if rule["kind"] == "repair" else "legacy"
            result[suite].append((rule["id"] + "/" + case["id"], name, text))
        return result


def read(args):
    try:
        from .behavior_proposal import plan, unique
    except ImportError as exc:
        raise ValueError("install backportx[behavior] for behavior contracts") from exc
    paths = (args.behavior.resolve(), args.binding.resolve())
    pins = {path: digest(path) for path in paths}
    spec = json.loads(paths[1].read_bytes(), object_pairs_hook=unique)
    proposal = plan(paths[0].read_bytes())
    allowed = {
        "operation",
        "language",
        "proposal_sha256",
        "call",
        "args",
        "factory",
        "exceptions",
        "state",
        "setup",
        "void",
        "null_types",
        "host",
    }
    require(
        isinstance(spec, dict)
        and spec.keys() <= allowed
        and spec["language"] == args.language
        and spec["operation"] == proposal["operation"]
        and spec["proposal_sha256"] == proposal["proposal_sha256"],
        "binding language, operation or approved digest mismatch",
    )
    require(
        type(spec.get("void", False)) is bool
        and all(
            isinstance(spec.get(k, {}), dict)
            for k in ("setup", "exceptions", "state", "null_types")
        ),
        "invalid binding options",
    )
    require(
        isinstance(spec["args"], list)
        and all(isinstance(a, str) for a in spec["args"]),
        "invalid argument list",
    )
    nulls = spec.get("null_types", {})
    require(
        all(kind == "string" for kind in nulls.values())
        and nulls.keys() <= set(spec["args"])
        and (args.language == "java" or not ({"host", "null_types"} & spec.keys())),
        "unsupported native binding options",
    )
    bound = Binding(spec, proposal, args.language, pins, pins[paths[1]])
    bound.check()
    bound.render()  # Fail before running any project code.
    return bound


def record(bound, folder, ids):
    require(
        len(ids) == sum(len(c["cases"]) for c in bound.proposal["obligations"]),
        "missing behavior cases",
    )
    bound.ids = ids
    save(folder / "bindings.json", ids)
    save(folder / "plan.json", bound.proposal)
    for file in folder.iterdir():
        bound.pins[file] = digest(file)


def python_tests(bound, inputs, root):
    """Add a new pytest module per suite without altering a project module."""
    folder = root / "behavior"
    folder.mkdir()
    ids = {}
    for suite, rows in bound.render().items():
        if not rows:
            continue
        name = f"test_backportx_{suite}.py"
        require(name not in inputs[suite], "pytest binding collision")
        text = "\n\n".join(body for _, _, body in rows)
        ast.parse(text)
        (folder / name).write_text(text)
        inputs[suite][name] = text
        for key, method, _ in rows:
            ids[key] = {"suite": suite, "test": f"{suite}/{name}::{method}"}
    record(bound, folder, ids)


def java_tests(bound, cfg, root):
    """Project focus methods into one existing historical owner using BackportX's AST."""
    from .model import changed, txt
    from .port import apply_edits, declarations
    from .testport import parse
    from .verify import typename

    folder = root / "behavior"
    folder.mkdir()

    def trees(suite):
        return parse([p for p in cfg[suite] if p.suffix == ".java"])

    current, control, old = map(trees, ("focus", "control", "legacy"))
    shared = declarations(current).keys() & declarations(old).keys()
    host = bound.spec.get("host")
    if host is None:
        owners = {
            current.members[k].owner
            for k in changed(control, current)
            if k in current.members and current.members[k].kind == "method"
        } & shared
        require(
            len(owners) == 1,
            "no unique historical JUnit host, specify host in trusted binding",
        )
        host = owners.pop()
    require(
        host in shared and "$" not in host, "expected a shared top-level JUnit host"
    )
    path, _, body = declarations(current)[host]
    package = host.rpartition(".")[0]
    ids = {}
    for suite, rows in bound.render().items():
        if not rows:
            continue
        block = "\n" + "\n".join(text for _, _, text in rows) + "\n"
        if suite == "focus":
            owner = host
            pos = body.end_byte - 1
            attached = apply_edits(current, [(path, pos, pos, block)])
            require(
                len(attached.members) == len(current.members) + len(rows)
                and all(
                    txt(attached.members[k].node) == txt(m.node)
                    for k, m in current.members.items()
                ),
                "native test collision or modified original declaration",
            )
            file = folder / Path(path).name
            file.write_text(attached.sources[path])
            index = [typename(p) for p in cfg[suite]].index(host)
            original = cfg[suite][index]
            bound.pins[original] = digest(original)
            cfg[suite][index] = file
        else:
            name = "BackportXPreservationTests"
            owner = (package + "." if package else "") + name
            require(owner not in declarations(old), "legacy test collision")
            file = folder / (name + ".java")
            prefix = f"package {package};\n" if package else ""
            file.write_text(prefix + "public class " + name + " {" + block + "}\n")
            cfg[suite].append(file)
        for key, method, _ in rows:
            ids[key] = {"suite": suite, "test": f"{owner}#{method}()"}
    record(bound, folder, ids)


def check_cases(bound, data, out):
    """Veto an apparent success if any witness vanished or lost its role."""
    java = bound.language == "java"
    fixed = set(data["precision"]["fixed"])
    if java:
        folder = out / "initial"

        def results(path):
            return json.loads((folder / path).read_bytes())

        intent = results("intent/result.json")["outcomes"]
        runs = {
            stage: {suite: results(path + "/" + suite + ".json") for suite in suites}
            for stage, path, suites in [
                ("target", "baseline", ["focus", "legacy"]),
                ("candidate", "candidate", ["focus", "legacy"]),
                ("rollback", "candidate/rollback", ["focus"]),
                ("repeat", "candidate/rollback-repeat", ["focus"]),
            ]
        }
    else:
        runs = data["runs"]
    for key, entry in bound.ids.items():
        test, suite = entry["test"], entry["suite"]

        def status(stage, suite=suite, test=test):
            return runs[stage][suite].get(test)

        ok = status("candidate") == "PASS"
        if suite == "legacy":
            ok = ok and status("target") == "PASS"
        else:
            ok = ok and test in fixed and status("target") == status("rollback")
            if java:
                ok = (
                    ok
                    and status("target") == status("repeat") == "FAIL"
                    and intent.get(test) == "FAIL -> PASS"
                )
            else:
                ok = (
                    ok
                    and status("after") == "PASS"
                    and all(
                        (status(s) or "").startswith("ASSERT:")
                        for s in ("before", "target")
                    )
                )
        require(ok, "unverified behavior case " + key)


def compare_inventory(bound, original, result, root):
    """Only the named generated tests may differ between the two runs."""
    for stage in ("target", "candidate"):
        for suite in ("focus", "legacy", "control"):
            if bound.language == "java":
                rel = (
                    Path("initial")
                    / ("baseline" if stage == "target" else stage)
                    / (suite + ".json")
                )
                old = json.loads((root / "original" / rel).read_bytes())
                new = json.loads((root / rel).read_bytes())
            else:
                old = original["runs"][stage][suite]
                new = result["runs"][stage][suite]
            extra = {row["test"] for row in bound.ids.values() if row["suite"] == suite}
            require(
                not extra.intersection(old)
                and new.keys() == old.keys() | extra
                and all(new[test] == status for test, status in old.items()),
                f"behavior suite changed original tests in {stage}/{suite}",
            )


def verify(submission, out, language, evaluate):
    """Preserve the original independent decision before measuring extra assertions."""
    from copy import deepcopy

    policy = submission.options.behavior_policy
    base = out / "original"
    base.mkdir()
    initial = deepcopy(submission)
    initial.options.out = base
    original = evaluate(initial, base, language)
    if original["accepted"]:
        require(
            digest(base / "observations.json") == original["observations_sha256"],
            "original observations changed",
        )
    save(base / "report.json", original)
    policy.check()
    original_digest = digest(base / "report.json")
    summary = {
        "proposal_sha256": policy.proposal["proposal_sha256"],
        "binding_sha256": policy.binding_sha256,
        "original": original["status"],
        "status": "NOT_RUN",
    }
    if not original["accepted"]:
        if (base / "observations.json").exists():
            (out / "observations.json").write_bytes(
                (base / "observations.json").read_bytes()
            )
        original["behavior"] = summary
        return original
    submission.options.native_cases = policy
    result = evaluate(submission, out, language)
    policy.check()
    if result["accepted"]:
        require(
            result["candidate"] == original["candidate"]
            and set(original["precision"]["fixed"])
            <= set(result["precision"]["fixed"]),
            "original candidate or repair evidence changed",
        )
        check_cases(policy, result, out)
        compare_inventory(policy, original, result, out)
        require(
            digest(base / "observations.json") == original["observations_sha256"]
            and digest(base / "report.json") == original_digest,
            "original behavior evidence changed",
        )
    summary.update(
        status="VERIFIED" if result["accepted"] else "HOLD", cases=len(policy.ids)
    )
    if policy.discovery:
        summary["mapping_sha256"] = policy.pins[out / "mapping" / "evidence.json"]
    summary["bindings"] = policy.ids
    summary["formal"] = {o["id"]: o["formal"] for o in policy.proposal["obligations"]}
    result["behavior"] = summary
    return result
