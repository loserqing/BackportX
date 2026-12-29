"""Separate contracts for upstream Java method additions and existing behavior."""

import re

from .model import Snapshot, TYPES, changed, digest, tokens

SUCCESS = {"FIX_EVIDENCE", "API_EVIDENCE"}


def visible(m):
    if m.kind != "method" or m.node.type != "method_declaration":
        return False
    node = m.node.parent
    containers = []
    while node is not None:
        if node.type in TYPES:
            containers.append(node)
        node = node.parent
    if not containers or "private" in m.flags:
        return False
    if (
        not m.flags.intersection({"public", "protected"})
        and containers[0].type != "interface_declaration"
    ):
        return False
    for i, owner in enumerate(containers):
        mods = next((c for c in owner.named_children if c.type == "modifiers"), None)
        if mods and set(tokens(mods)) & {"public", "protected"}:
            continue
        if (
            i + 1 < len(containers)
            and containers[i + 1].type == "interface_declaration"
        ):
            continue
        return False
    return True


def classify(left, right):
    """Use only upstream input. Never reclassify a failure based on test outcomes."""
    a, b = Snapshot(left), Snapshot(right)
    delta = changed(a, b)
    additions = {
        k: digest(list(tokens(b.members[k].node)))
        for k, v in delta.items()
        if v == "added" and visible(b.members[k])
    }
    changed_existing = [k for k, v in delta.items() if v != "added"]
    kind = "REPAIR"
    if additions:
        kind = "MIXED" if changed_existing else "NEW_API"
    elif not changed_existing:
        kind = "UNCLASSIFIED"
    return dict(
        kind=kind, expected=additions, existing=changed_existing, upstream=[a.id, b.id]
    )


def method_key(item):
    owner, decl, descriptor = item
    cls = re.search(r"\b(?:class|interface|enum|record)\s+([\w.$]+)", owner)
    method = re.search(r"([\w$]+)\(", decl)
    if cls and method and descriptor.startswith("descriptor: ("):
        return cls[1] + "#" + method[1], descriptor.split()[-1]


def bindings(contract, target, candidate, before, after, compiled):
    """Require agreement between javac source bindings and the actual classfile delta."""
    if target is None or not before or not after:
        return {}
    previous = {v for row in before if (v := method_key(row))}
    gained = {v for row in after if (v := method_key(row))} - previous
    groups = {}
    for key in contract["expected"]:
        groups.setdefault(key.partition("(")[0], []).append(key)
    result = {}
    for base, keys in groups.items():
        actual = {d for owner, d in gained if owner == base}
        if len(actual) != len(keys) or actual != {compiled.get(k) for k in keys}:
            continue
        if all(
            k in candidate.members
            and k not in target.members
            and digest(list(tokens(candidate.members[k].node)))
            == contract["expected"][k]
            for k in keys
        ):
            result.update({k: compiled[k] for k in keys})
    return result


def java_signature(key, descriptor):
    """Human-readable JVM missing-method error including return and parameter types."""
    primitive = dict(
        B="byte",
        C="char",
        D="double",
        F="float",
        I="int",
        J="long",
        S="short",
        Z="boolean",
        V="void",
    )

    def readable(t):
        n = len(t) - len(t.lstrip("["))
        t = t[n:]
        return (
            t[1:-1].replace("/", ".") if t.startswith("L") else primitive[t]
        ) + "[]" * n

    args, result = descriptor[1:].split(")")
    params = ", ".join(
        readable(s) for s in re.findall(r"\[*(?:L[^;]+;|[BCDFIJSZ])", args)
    )
    return (
        readable(result)
        + " "
        + key.split("(")[0].replace("#", ".")
        + "("
        + params
        + ")"
    )


def simple_assertion(call, disassembly):
    """Limit the fast path to terminal JUnit calls with no optional message."""
    symbol, sep, desc = call.partition(":")
    owner, _, symbol = symbol.rpartition(".")
    if not sep or not desc.endswith(")V"):
        return False
    if owner not in {
        "org/junit/jupiter/api/Assertions",
        "org/junit/Assert",
        "junit/framework/Assert",
        "junit/framework/TestCase",
    }:
        if owner or " extends junit.framework.TestCase " not in disassembly:
            return False
        if re.search(r"(?m)^  .*\b" + re.escape(symbol) + r"\(", disassembly):
            return False
    unary = {"assertTrue", "assertFalse", "assertNull", "assertNotNull"}
    binary = {
        "assertEquals",
        "assertNotEquals",
        "assertSame",
        "assertNotSame",
        "assertArrayEquals",
    }
    args = re.findall(r"\[*(?:L[^;]+;|[BCDFIJSZ])", desc.partition(")")[0])
    return (symbol in unary and len(args) == 1) or (symbol in binary and len(args) == 2)


def object_result(descriptor):
    result = descriptor.partition(")")[2]
    return result.startswith(("[", "L")) and result not in {
        "Ljava/lang/String;",
        "Ljava/lang/Integer;",
        "Ljava/lang/Long;",
        "Ljava/lang/Boolean;",
    }


def direct_assertion(disassembly, test, key, descriptor):
    """Conservative pattern: test invokes this method, then immediately asserts its return."""
    if descriptor.endswith(")V") or object_result(descriptor):
        return False
    test_name = test.split("#", 1)[1].split("(")[0]
    ref = key.split("(")[0].replace(".", "/").replace("#", ".") + ":" + descriptor
    active = False
    prev = False
    for line in disassembly.splitlines():
        if (
            line.startswith("  ")
            and not line.startswith("   ")
            and "(" in line
            and line.endswith(";")
        ):
            active = bool(re.search(r"\b" + re.escape(test_name) + r"\(\)", line))
            prev = False
        if not active or not re.match(r"^\s*\d+: ", line):
            continue
        invoke = re.search(r"\binvoke\w+\s+.*// (?:Interface)?Method (\S+)", line)
        call = invoke[1] if invoke else ""
        if prev and simple_assertion(call, disassembly):
            return True
        prev = call == ref
    return False


def exact_link(error, key, descriptor):
    return error.get("type") == "java.lang.NoSuchMethodError" and error.get(
        "message", ""
    ).strip("'") == java_signature(key, descriptor)


def api_proof(expected, bound, old, now, errors, code, probes=None):
    """The identical test must hit the exact missing method on old binaries and pass on new."""
    stable = (
        bool(old)
        and old.keys() == now.keys()
        and all((old[k] == "SKIP") == (now[k] == "SKIP") for k in old)
    )
    witnessed = {}
    unmatched = []
    for test, state in old.items():
        if state not in ("ERROR", "FAIL") or now.get(test) != "PASS":
            continue
        err = errors.get(test, {})
        matched = False
        for key, descriptor in bound.items():
            if (
                state == "ERROR"
                and exact_link(err, key, descriptor)
                and direct_assertion(
                    code.get(test.partition("#")[0], ""), test, key, descriptor
                )
            ):
                witnessed.setdefault(key, []).append(test)
                matched = True
        if not matched:
            unmatched.append(test)
    for key, evidence in (probes or {}).items():
        if key not in bound or evidence.get("descriptor") != bound[key]:
            continue
        for test in evidence.get("verified", []):
            if (
                now.get(test) != "PASS"
                or old.get(test) != "ERROR"
                or not evidence.get("control_stable")
            ):
                continue
            witnessed.setdefault(key, []).append(test)
            if test in unmatched and exact_link(errors.get(test, {}), key, bound[key]):
                unmatched.remove(test)
    missing = sorted(set(expected) - witnessed.keys())
    return dict(
        complete=bool(expected) and stable and not missing and not unmatched,
        descriptors=bound,
        probes=probes or {},
        stable=stable,
        witnessed=witnessed,
        unverified=missing,
        other_recoveries=sorted(unmatched),
    )


def api_verdict(proof, focus_passed):
    if not proof or not proof.get("complete"):
        return "API_UNVERIFIED"
    if focus_passed:
        return "API_EVIDENCE"
    if proof.get("drift") and not proof.get("other_failures"):
        return "API_DRIFT_REVIEW"
    return "FOCUS_FAILED"


def missing_methods_only(log, expected):
    """Permit only compiler diagnostics about expected missing method names."""
    names = {key.split("#")[1].partition("(")[0] for key in expected}
    chunks = re.split(r"(?m)^.*?\berror:\s*", log)[1:]
    if not chunks or "only showing the first" in log:
        return False
    for diagnostic in chunks:
        overload = re.match(
            r"(?:no suitable method found for |method )([\w$]+)(?:\(| in class )",
            diagnostic,
        )
        if (
            overload
            and overload[1] in names
            and (
                "cannot be applied" in diagnostic
                or diagnostic.startswith("no suitable method")
            )
        ):
            continue
        m = re.search(r"(?m)^\s*symbol:\s+method\s+([\w$]+)\(", diagnostic)
        if (
            not diagnostic.startswith("cannot find symbol")
            or not m
            or m[1] not in names
        ):
            return False
    return True
