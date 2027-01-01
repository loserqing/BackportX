"""Independent JVM exception contract. Never manufacture a failed assertion."""

import re
from xml.etree import ElementTree as ET
from .model import changed, require, digest, tokens
from .verify import command, cp, save, sha
from .precision import suite
from .java_attribution import probe, swap
from .semantic_assessment import inventory
from .acceptance import replay, fixture_runner


def reference_debug(v, target):
    """Use the target JAR's debug profile, never infer it from a failed test."""
    names = sorted(k for k in target.classes if "$" not in k)
    if not names or not v.libs or len(names) > 40:
        return False
    rc, output = command(
        v.root,
        "reference-debug",
        [v.bin / "javap", "-p", "-l", "-classpath", cp(v.libs), *names],
    )
    return not rc and bool(re.search(r"(?m)^\s+LocalVariableTable:", output))


def origin(folder, cases, member):
    """Bind the JVM throw site to a production method and a direct test frame."""
    origin = member.owner + "." + member.symbol.split("(")[0]
    found = {}
    for xml in (folder / "focus-xml").glob("TEST-*.xml"):
        for test in ET.parse(xml).iter("testcase"):
            key = test.get("classname") + "#" + test.get("name")
            if key not in cases:
                continue
            error = test.find("error")
            require(
                error is not None and key not in found, "missing or duplicate error"
            )
            text = error.text or ""
            frames = re.findall(
                r"(?m)^\s*at (?:[^/\s]+/)?([^\s(]+)\([^()\n]+:(\d+)\)", text
            )
            require(
                frames
                and frames[0][0] == origin
                and any(n == key.split("(")[0].replace("#", ".") for n, _ in frames)
                and "Caused by:" not in text
                and "Suppressed:" not in text,
                "exception origin outside changed method or test",
            )
            line = int(frames[0][1]) - 1
            require(
                member.node.start_point.row <= line <= member.node.end_point.row,
                "throw site outside changed overload",
            )
            found[key] = line - member.node.start_point.row
    require(found.keys() == cases, "unobserved exception")
    return found


def partition(rows, targets):
    errors = {k for k, (_, s, _) in rows.items() if s == "ERROR"}
    require(
        errors
        and errors == set(targets)
        and all(v[1] == "PASS" for k, v in rows.items() if k not in errors),
        "need one stable runtime outcome per changed test",
    )
    for k in errors:
        e = rows[k][2] or {}
        require(
            e.get("type", "").endswith("Exception")
            and re.fullmatch("[a-f0-9]{64}", e.get("full_message_sha256", "")),
            "incomplete exception fingerprint",
        )
    return errors


def compare(rows, expected, cases, *, projected=False):
    require(
        cases <= rows.keys() and (projected or rows.keys() == expected.keys()),
        "runtime inventory drift",
    )
    for k, row in rows.items():
        if not projected or k in cases:
            require(row == expected[k], "runtime outcome or identity drift")
        else:
            require(row[1] == "PASS", "historical fixture conflict")


ERRORS = (ValueError, OSError, KeyError, TypeError, ET.ParseError)


def freeze(v, pre, post, target, contract, lock):
    focus = lock[0]["suites"]["focus"]
    if not any(r[1] == "ERROR" for r in focus.get("rows", {}).values()):
        return None
    root = v.root / "runtime-contract"
    root.mkdir()
    try:
        require(
            contract["kind"] == "REPAIR" and focus["status"] == "STABLE",
            "unstable or mixed baseline",
        )
        before = focus["rows"]
        cases = partition(before, v.target_tests["targets"])
        delta = changed(pre, post)
        require(
            len(delta) == 1 and list(delta.values()) == ["modified"],
            "requires one aligned production method",
        )
        key = next(iter(delta))
        prior = target.members[key]
        require(
            prior.node.type == "method_declaration"
            and prior.body
            and list(tokens(prior.node)) == list(tokens(pre.members[key].node)),
            "ambiguous historical method",
        )
        sites = origin(v.baseline, cases, prior)
        require(
            origin(v.root / "acceptance/original", cases, prior) == sites,
            "unstable throw site",
        )
        # Freshly compile both upstream snapshots, with two JUnit forks per variant.
        expected = {k: (row[0], "PASS", None) for k, row in before.items()}
        stamps = {}
        for tag, src, want in (("before", pre, before), ("after", post, expected)):
            _, stamps[tag] = probe(v, root, src)
            for label in ("first", "repeat"):
                folder = root / src.id / label
                compare(suite(folder, "focus"), want, cases)
                if tag == "before":
                    require(
                        origin(folder, cases, pre.members[key]) == sites,
                        "upstream origin drift",
                    )
        data = dict(
            status="FROZEN",
            method=key,
            tests=sorted(cases),
            sites=sites,
            upstream=[pre.id, post.id],
            compiled=stamps,
            baseline=digest(before),
            expected=digest(expected),
            projection=swap(target, post, key).id,
        )
    except ERRORS as exc:
        data = dict(status="INCONCLUSIVE", reason=str(exc)[:200])
    save(root / "frozen.json", data)
    return data, sha(root / "frozen.json")


def evaluate(v, spec, target, candidate, result):
    data, stamp = spec
    root = v.root / "runtime-contract"
    require(sha(root / "frozen.json") == stamp, "runtime contract drift")
    if data["status"] != "FROZEN":
        return data
    key = data["method"]
    cases = set(data["tests"])
    try:
        p = result["precision"]
        require(
            candidate.id == data["projection"],
            "candidate differs from the isolated upstream edit",
        )
        require(
            result["status"] == "RUNTIME_DELTA"
            and p["status"] == "TARGET_RUNTIME_RECOVERY"
            and p["rollback"] is True
            and p["rollback_evidence"]["status"] == "EXACT"
            and set(p["recovered"]) == cases
            and result["paired"]["status"] == "MATCH",
            "unconfirmed full rollback or target mismatch",
        )
        require(
            result["historical_audit"]["status"] == "MATCH"
            and not (
                set(result["historical_acceptance"]["blockers"])
                - {"change_not_proven", "full_rollback_unverified"}
            )
            and not result["historical_acceptance"]["conflicts"],
            "historical or compatibility conflict",
        )
        intent = result["intent"]
        check = intent["body_checks"][key]
        require(
            check["status"] == "TARGET_RUNTIME_DELTA"
            and intent["effectiveness"]["methods"][key]["execution"] == "EXECUTED"
            and intent["test_migration"]["status"] == "TARGETS_AND_LEGACY_PASS",
            "missing execution, isolated rollback or historical fixture",
        )
        original = suite(v.baseline, "focus")
        current = suite(v.root / "candidate", "focus")
        require(
            digest(original) == data["baseline"]
            and digest(current) == data["expected"],
            "candidate disagrees with upstream replay",
        )
        body = v.root / "intent" / check["folder"]
        port = v.root / "intent/migration"
        clean = suite(port / "original", "focus")
        projected = {k: (row[0], "PASS", None) for k, row in clean.items()}
        for stage in ("candidate", "repeat"):
            rows = suite(port / stage, "focus")
            compare(rows, current, cases, projected=True)
            require(rows == projected, "projected identity or outcome drift")
        classes = (body / "classes", port / "candidate/focus-classes")
        locked = [inventory(p) for p in classes]
        require(all(locked), "missing rollback bytecode")
        runner = fixture_runner(v, port)
        for trial in ("first", "repeat"):
            rows = replay(
                runner,
                root / trial,
                "focus",
                [body / "classes", *v.libs],
                port / "candidate/focus-classes",
            )
            require(rows and rows == clean, "historical method rollback drift")
        for folder in [
            body,
            body / "repeat",
            port / "original",
            root / "first",
            root / "repeat",
            v.root / "candidate/rollback",
            v.root / "candidate/rollback-repeat",
            v.root / "audit/focus/rebuilt/run",
            v.root / "audit/focus/rebuilt/repeat",
        ]:
            rows = suite(folder, "focus")
            if folder in (body, body / "repeat"):
                require(rows.keys() == cases, "isolated rollback inventory drift")
                compare(rows, original, cases, projected=True)
            elif folder in (port / "original", root / "first", root / "repeat"):
                require(rows == clean, "projected rollback inventory drift")
                compare(rows, original, cases, projected=True)
            else:
                compare(rows, original, cases)
            require(
                origin(folder, cases, target.members[key]) == data["sites"],
                "runtime rollback origin drift",
            )
        require(
            locked == [inventory(p) for p in classes]
            and sha(root / "frozen.json") == stamp,
            "changed rollback inputs",
        )
        return dict(
            data,
            status="VERIFIED",
            frozen_sha256=stamp,
            scope="exception_recovery_only",
        )
    except ERRORS as exc:
        return dict(
            data, status="INCONCLUSIVE", reason=str(exc)[:200], frozen_sha256=stamp
        )
