"""Bounded differential checks against temporary overlays, never the submitted sources."""

import json
import hashlib
from pathlib import Path
from zipfile import ZipFile
from .omission import omit_method
from .contracts import exact_link, method_key, object_result, java_signature
from .model import COMMENT, TYPES

MAX_PROBES = 8


def _returns(node):
    if node.type in TYPES | {
        "lambda_expression",
        "class_body",
        "method_declaration",
        "constructor_declaration",
    }:
        return
    if node.type == "return_statement":
        yield from (c for c in node.named_children if c.type not in COMMENT)
    else:
        for c in node.named_children:
            yield from _returns(c)


def variant(member, desc, src, *, copy_control=False):
    """Change only the observed return expression. Keep its evaluation and side effects."""
    raw = src.encode()
    if member.body is None:
        return None
    result = desc.partition(")")[2]
    if result == "V":
        # A void method is observed via the state its caller asserts on.
        return (
            raw[: member.body.start_byte] + b"{}" + raw[member.body.end_byte :]
        ).decode()
    wrapper = {
        "Z": "!({})",
        "B": "(byte)(({}) ^ 1)",
        "S": "(short)(({}) ^ 1)",
        "C": "(char)(({}) ^ 1)",
        "I": "(({}) ^ 1)",
        "J": "(({}) ^ 1L)",
        "F": "(({}) + 1.0f)",
        "D": "(({}) + 1.0d)",
        "Ljava/lang/String;": '(({}) + "__bx_check__")',
        "Ljava/lang/Integer;": "(({}) ^ 1)",
        "Ljava/lang/Long;": "(({}) ^ 1L)",
        "Ljava/lang/Boolean;": "!({})",
    }.get(result)
    if object_result(desc):
        declared = (
            java_signature("Object#f()", desc).partition(" ")[0].replace("$", ".")
        )
        alter = "false" if copy_control else "true"
        wrapper = (
            "backportx.fixture.ValueProbe.copy(({}), "
            + declared
            + ".class, "
            + alter
            + ")"
        )
    if not wrapper:
        return None
    expressions = list(_returns(member.body))
    if not expressions:
        return None
    for expr in reversed(expressions):
        rewrite = wrapper.format(expr.text.decode()).encode()
        raw = raw[: expr.start_byte] + rewrite + raw[expr.end_byte :]
    return raw.decode()


def read(folder, what):
    return json.loads((folder / ("focus" + what + ".json")).read_bytes())


def stable(original, observed):
    return original.keys() == observed.keys() and all(
        (v == "SKIP") == (observed[k] == "SKIP") for k, v in original.items()
    )


def assertion_failures(original, observed, errors):
    """A crash or an unrelated changed result is never assertion evidence."""
    if not stable(original, observed):
        return set()
    hits = set()
    for test, prior in original.items():
        if prior == observed[test]:
            continue
        e = errors.get(test, {})
        if (
            prior != "PASS"
            or observed[test] != "FAIL"
            or not e.get("type", "").endswith(
                (
                    "AssertionError",
                    "AssertionFailedError",
                    "ComparisonFailure",
                    "ComparisonFailureWithFacts",
                    "MultipleFailuresError",
                )
            )
        ):
            return set()
        hits.add(test)
    return hits


def differential(v, folder, candidate, libs, proof, old, now, errors):
    """Pair exact linkage with an assertion-sensitive test for each unresolved overload."""
    todo = proof["unverified"]
    bound = proof["descriptors"]
    if (
        not todo
        or not proof["stable"]
        or len(todo) > MAX_PROBES
        or set(todo) - bound.keys()
    ):
        return {}
    classes = folder / "focus-classes"
    base = folder / "checks"
    base.mkdir()
    passed = {t for t, status in now.items() if status == "PASS"}
    originally_missing = {
        test
        for test in passed
        if old[test] == "ERROR"
        and any(exact_link(errors.get(test, {}), k, d) for k, d in bound.items())
    }
    records = {}
    if not originally_missing:
        return records

    def run(where, cp):
        status = v.suite(where, "focus", cp, classes)
        if status["status"] != "COMPLETE":
            return {}, {}
        return read(where, ""), read(where, "-errors")

    helper = base / "value-helper"
    helper_requested = any(object_result(bound[k]) for k in todo)
    helper_ok = False
    if helper_requested:
        helper_src = Path(__file__).with_name("ValueProbe.java")
        helper_ok = helper_src.is_file() and not v.compile(
            base, "value-helper", [helper_src], helper, [], helper=True
        )
    for index, key in enumerate(sorted(todo)):
        m = candidate.members[key]
        desc = bound[key]
        info = records[key] = {
            "descriptor": desc,
            "verified": [],
            "directory": "checks/" + str(index),
        }
        root = base / str(index)
        root.mkdir()

        object_check = object_result(desc)
        if object_check:
            info["mode"] = "value-copy"
            if not helper_ok:
                info["stop"] = "value helper unavailable"
                continue

        def experiment(stage, source):
            d = root / stage
            overlay = d / "classes"
            build_libs = [helper, *libs] if object_check and stage != "omit" else libs
            if stage == "omit":
                # The same owner can contain delegating or mutually recursive methods.
                # Removing Java source can change overload resolution in surviving callers.
                relative = m.owner.replace(".", "/") + ".class"
                with ZipFile(folder / "overlay.jar") as artifact:
                    original = artifact.read(relative)
                try:
                    missing = omit_method(
                        original, m.owner, m.symbol.partition("(")[0], desc
                    )
                except ValueError as e:
                    info["stop"] = str(e)
                    return {}, {}
                isolated = overlay / relative
                isolated.parent.mkdir(parents=True)
                isolated.write_bytes(missing)
                info["omission"] = dict(
                    kind="compiled-method",
                    original=hashlib.sha256(original).hexdigest(),
                    isolated=hashlib.sha256(missing).hexdigest(),
                )
            else:
                src = d / "src" / m.path
                src.parent.mkdir(parents=True)
                src.write_bytes(source.encode())
                if v.compile(d, "compile", [src], overlay, build_libs):
                    info["stop"] = stage + " compilation failed"
                    return {}, {}
            if not (overlay / (m.owner.replace(".", "/") + ".class")).is_file():
                info["stop"] = "class not rebuilt"
                return {}, {}
            cp = [overlay, *build_libs]
            signatures = v.signatures(d, "api", cp, [m.owner])
            expected = (key.partition("(")[0], desc)
            if not signatures or (
                (expected in {method_key(row) for row in signatures})
                != (stage != "omit")
            ):
                info["stop"] = "unexpected descriptor"
                return {}, {}
            if stage == "omit":
                full = v.signatures(d, "original-api", libs, [m.owner])
                if (
                    not full
                    or full - signatures
                    != {row for row in full if method_key(row) == expected}
                    or signatures - full
                    or not any(method_key(row) == expected for row in full)
                ):
                    info["stop"] = "omission changed additional signatures"
                    return {}, {}
            result = run(d, cp)
            if object_check and stage != "omit":
                log = d / "focus.log"
                lines = log.read_text().splitlines() if log.is_file() else []
                info[stage + "_observed"] = ("BackportX-ValueProbe " + stage) in lines
                if (
                    not info[stage + "_observed"]
                    or "BackportX-ValueProbe unsupported" in lines
                ):
                    info["stop"] = "no supported value or reconstruction failed"
                    return {}, {}
            return result

        src = candidate.sources[m.path]
        altered = variant(m, desc, src)
        if altered is None:
            info["stop"] = "unsupported return"
            continue
        if object_check:
            copied, copied_errors = experiment(
                "control", variant(m, desc, src, copy_control=True)
            )
            info["copy_stable"] = copied == now and copied_errors == read(
                folder, "-errors"
            )
            if not info["copy_stable"]:
                info.setdefault("stop", "unchanged copy affected tests")
                continue
        observed, failed = experiment("alter", altered)
        hits = assertion_failures(now, observed, failed) & originally_missing
        info["assertions"] = sorted(hits)
        if not hits:
            info.setdefault("stop", "no isolated assertion failure")
            continue
        linked = {t for t in hits if exact_link(errors.get(t, {}), key, desc)}
        info["linkage"] = "old-runtime"
        if not linked:
            # A prior missing call may have stopped this same test. Omit just this
            # declaration, retaining the rest of the candidate, then retry linkage.
            info["linkage"] = "isolated-omission"
            partial, missing = experiment("omit", None)
            if stable(now, partial) and all(
                state == partial[t]
                or (
                    state == "PASS"
                    and partial[t] == "ERROR"
                    and exact_link(missing.get(t, {}), key, desc)
                )
                for t, state in now.items()
            ):
                linked = {
                    t
                    for t in hits
                    if partial[t] == "ERROR"
                    and exact_link(missing.get(t, {}), key, desc)
                }
        if not linked:
            info.setdefault("stop", "no matching missing-method error")
        info["verified"] = sorted(linked)

    if any(info["verified"] for info in records.values()):
        clean = base / "control"
        clean.mkdir()
        replay, replayed_errors = run(clean, libs)
        consistent = replay == now and replayed_errors == read(folder, "-errors")
        for info in records.values():
            info["control_stable"] = consistent
            if not consistent:
                info.update(verified=[], stop="candidate control changed")
    return records
