"""Separate measured execution, discriminating assertions and missing evidence."""

import re
from xml.etree import ElementTree as ET

from .contracts import exact_link
from .evidence import AGENT_SHA256, jacoco
from .model import name, require
from .precision import resolve, suite
from .toolchain import digest, read_lock
from .verify import load, save


def methods(xml, descriptors, candidate, keys):
    table = {}
    for cls in ET.parse(xml).iter("class"):
        owner = cls.get("name").replace("/", ".")
        for m in cls.findall("method"):
            count = m.find("counter[@type='INSTRUCTION']")
            if count is not None:
                table[owner, m.get("name"), m.get("desc")] = int(count.get("covered"))
    result = {}
    for key in keys:
        member = candidate.members.get(key)
        if member and key in descriptors:
            covered = table.get((member.owner, name(member.node), descriptors[key]))
            if covered is not None:
                result[key] = "EXECUTED" if covered > 0 else "NOT_EXECUTED"
    return result


def trace(v, root, tools, candidate, keys):
    cfg = load(tools)
    agent = (tools.parent / cfg["agent"]).resolve()
    require(digest(agent) == AGENT_SHA256, "unexpected JaCoCo agent")
    cli = read_lock((tools.parent / cfg["jacoco"]).resolve())
    d = root / "coverage"
    d.mkdir()
    jar = v.root / "candidate/overlay.jar"
    classes = root / "full/focus-classes"
    owners = sorted({k.split("#")[0].split("$")[0] for k in keys})
    require(
        owners and all(re.fullmatch(r"[\w.$]+", n) for n in owners),
        "unsupported coverage target",
    )
    xml = jacoco(v, d, root / "full", agent, cli, owners, jar, [jar, *v.libs], classes)
    require(
        suite(d, "focus") == suite(root / "full", "focus"), "unstable JaCoCo replay"
    )
    desc = load(v.root / "candidate-javac/bindings.json")["methods"]
    return methods(xml, desc, candidate, keys)


def is_assertion(kind):
    return kind.endswith(
        (
            "AssertionError",
            "AssertionFailedError",
            "AssertionErrorWithFacts",
            "ComparisonFailure",
            "ComparisonFailureWithFacts",
            "MultipleFailuresError",
        )
    )


def direct_failures(folder, plan):
    """Do not count a fixture failure as a discriminating target assertion."""
    found = set()
    for xml in (folder / "focus-xml").glob("TEST-*.xml"):
        for case in ET.parse(xml).iter("testcase"):
            failure = case.find("failure")
            if failure is None or not is_assertion(failure.get("type", "")):
                continue
            key = case.get("classname") + "#" + case.get("name")
            method = resolve(plan["methods"], key)
            if method not in plan["targets"]:
                continue
            caller = (
                method[:-2]
                if method in plan.get("kotlin", [])
                else method.split("(")[0]
            ).replace("#", ".")
            if re.search(r"\bat " + re.escape(caller) + r"\(", failure.text or ""):
                found.add(key)
    return found


def classify(row, execution, direct):
    status = row.get("status", "UNAVAILABLE")
    if status == "TARGET_ASSERTION_DELTA" and direct:
        return (
            "EVIDENCE_CONFLICT"
            if execution == "NOT_EXECUTED"
            else "ASSERTION_SENSITIVE"
        )
    if status == "TARGET_ASSERTION_DELTA":
        return "UNATTRIBUTED_FAILURE"
    if status == "TARGET_RUNTIME_DELTA":
        return "RUNTIME_ONLY"
    if status != "NO_TARGET_DELTA":
        return status
    return {"NOT_EXECUTED": "NOT_EXERCISED", "EXECUTED": "EXECUTED_NO_DIFFERENCE"}.get(
        execution, "NO_DELTA_COVERAGE_UNKNOWN"
    )


def test_outcomes(observation, methods, errors, expected):
    """Attribute individual parameterized invocations, never every case in a test."""
    rows = {}
    for case, delta in sorted(observation.get("outcomes", {}).items()):
        supported = sorted(
            key
            for key, m in methods.items()
            if case in m["assertions"] and m["status"] == "ASSERTION_SENSITIVE"
        )
        linked = sorted(
            k
            for k, d in expected.items()
            if d and delta == "ERROR -> PASS" and exact_link(errors.get(case, {}), k, d)
        )
        if observation["status"] not in (
            "TARGET_ASSERTION_DELTA",
            "TARGET_RUNTIME_DELTA",
            "NO_TARGET_DELTA",
        ):
            state = "INCONCLUSIVE"
        elif supported:
            state = "ASSERTION_SENSITIVE"
        elif linked:
            state = "API_LINK_ONLY"
        elif delta == "PASS -> PASS":
            state = "NO_OBSERVED_DIFFERENCE"
        elif delta == "ERROR -> PASS":
            state = "RUNTIME_ONLY"
        else:
            state = "UNATTRIBUTED_FAILURE"
        rows[case] = dict(status=state, methods=supported, linked=linked)
    return rows


def evaluate(v, root, tools, candidate, contract, plan, observation):
    checks = observation.get("body_checks", {})
    from .mixed import obligations

    keys = sorted(set(obligations(contract)) | set(contract.get("expected", {})))
    evidence = dict(coverage="NOT_REQUESTED", methods={}, diagnostic_only=True)
    desc = load(v.root / "candidate-javac/bindings.json").get("methods", {})
    expected = {k: desc.get(k) for k in contract.get("expected", {})}
    data = {}
    if (
        tools
        and keys
        and observation.get("status")
        in ("TARGET_ASSERTION_DELTA", "TARGET_RUNTIME_DELTA", "NO_TARGET_DELTA")
    ):
        try:
            data = trace(v, root, tools, candidate, keys)
            evidence["coverage"] = "COMPLETE" if set(data) == set(keys) else "PARTIAL"
        except (OSError, KeyError, TypeError, ValueError, ET.ParseError) as exc:
            evidence.update(coverage="UNAVAILABLE", reason=str(exc)[:180])
    for k in keys:
        row = checks.get(k, {"status": checks.get("status", "UNAVAILABLE")})
        execution = data.get(k, "UNKNOWN")
        direct = set()
        if row.get("folder"):
            d = root / row["folder"]
            direct = direct_failures(d, plan) & direct_failures(d / "repeat", plan)
            direct = {
                case
                for case in direct
                if row.get("outcomes", {}).get(case) == "FAIL -> PASS"
            }
        state = classify(row, execution, direct)
        if k in contract.get("expected", {}) and k not in contract.get("mixed", {}).get(
            "inherited", {}
        ):
            state = "NEW_API_NO_BODY_CONTROL"
        evidence["methods"][k] = dict(
            execution=execution, status=state, assertions=sorted(direct)
        )
    errors = (
        load(root / "without-main/focus-errors.json")
        if observation.get("outcomes")
        else {}
    )
    evidence["tests"] = test_outcomes(
        observation, evidence["methods"], errors, expected
    )
    actions = {
        "NOT_EXERCISED": "ADD_EXERCISING_CASE",
        "EXECUTED_NO_DIFFERENCE": "CHECK_INPUT_AND_EXPECTATION",
        "EVIDENCE_CONFLICT": "REVIEW_INSTRUMENTATION",
        "NEW_API_NO_BODY_CONTROL": "CHECK_API_BEHAVIOR",
        "UNATTRIBUTED_FAILURE": "CHECK_FIXTURE",
        "RUNTIME_ONLY": "CHECK_RUNTIME_FAILURE",
        "NO_DELTA_COVERAGE_UNKNOWN": "COLLECT_COVERAGE",
    }
    evidence["review"] = [
        dict(method=k, action=actions[m["status"]])
        for k, m in evidence["methods"].items()
        if m["status"] in actions
    ]
    save(root / "effectiveness.json", evidence)
    return evidence
