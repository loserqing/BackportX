"""Bounded three-way observations on trusted Java code. Never used to grant acceptance."""

import hashlib
import re
import shutil
from collections import Counter
from xml.etree import ElementTree as ET

from .conditions import index
from .effectiveness import is_assertion
from .evidence import AGENT_SHA256, changed_lines, coverage, coverage_report
from .migration import compile_trial
from .model import Snapshot, changed, digest, require, tokens, walk
from .precision import resolve
from .test_transfer import migrate
from .toolchain import read_lock
from .verify import command, cp, load, save, sha

SIDES = ("before", "after", "legacy")
LIMIT = 8


def methods(pre, post, old):
    """Map only unique, same-signature methods. Keep structural and behavioral facts separate."""
    result = {}
    keys = [
        k
        for k, op in changed(pre, post).items()
        if op == "modified"
        and all(
            k in s.members and s.members[k].kind == "method" and s.members[k].body
            for s in (pre, post, old)
        )
    ]
    left, right = (index(s, keys) for s in (pre, post))
    for k in keys:
        a, b, t = [s.members[k] for s in (pre, post, old)]

        def paths(table):
            exits = [
                f
                for f in table[k]["facts"]
                if f["category"] == "return" and f.get("when")
            ]
            counts = Counter(tuple(f["when"]) for f in exits)
            return {
                tuple(f["when"]): (f["value"], f["line"])
                for f in exits
                if counts[tuple(f["when"])] == 1
            }

        x, y = paths(left), paths(right)
        guards = [list(g) for g in sorted(x.keys() & y.keys()) if x[g][0] != y[g][0]]
        # A single unconditional return lacks a local guarded exit. A callee could
        # still implement equivalent behavior, so this fact alone cannot decide.
        nodes = [
            n
            for n in t.body.named_children
            if n.type not in ("line_comment", "block_comment")
        ]
        simple = (
            len(nodes) == 1
            and nodes[0].type == "return_statement"
            and not {"&&", "||"}.intersection(tokens(t.body))
            and not any(
                n.type
                in {
                    "ternary_expression",
                    "switch_expression",
                    "lambda_expression",
                    "class_body",
                }
                for n in walk(t.body)
            )
        )
        lines = changed_lines(pre.sources[a.path], post.sources[b.path])
        result[k] = dict(
            local_guard_absent=bool(simple and guards),
            changed_guards=guards,
            guarded_lines=sorted({y[tuple(g)][1] for g in guards}),
            different_body=tuple(tokens(t.body)) != tuple(tokens(b.body)),
            after_lines=sorted(
                i for i in lines if b.location()["start"] <= i <= b.location()["end"]
            ),
        )
    return result


def build(v, root, snap, history):
    """Compile a disposable overlay. Resolve missing peer types only from pinned base Git."""
    sources = dict(snap.sources)
    providers = {}
    root.mkdir()
    for i in range(3):
        label = f"build-{i}"
        trial = compile_trial(v, root, label, sources)
        folder = root / label
        if trial["compiled"]:
            return folder / "classes", providers
        if not history or i == 2:
            break
        current = Snapshot(sources)
        pending = set(trial["missing"])
        log = (folder / "javac.log").read_text()
        # javac reports a missing static receiver as "variable" at the call site.
        for path in current.files:
            for var in re.findall(
                re.escape(str(folder / "src" / path))
                + r":\d+: error: cannot find symbol\n[^\n]*\n[^\n]*\n\s*symbol:\s+variable\s+(\w+)",
                log,
            ):
                if re.search(r"\b" + re.escape(var) + r"\s*\.", sources[path]):
                    pending.add((path, var))
        count = len(providers)
        for path, symbol in sorted(pending):
            hit = history.locate(current, path, symbol)
            if not hit or hit[0] in sources or hit[0] in history.paths[history.old]:
                continue
            require(len(providers) < 6, "provider budget exceeded")
            src = history.read(history.base, hit[0])
            sources[hit[0]] = src
            providers[hit[0]] = digest(src)
        if len(providers) == count:
            break
    raise ValueError("production_compile_failed:" + root.name)


def summarise(xml, scope, snap):
    """Join the JaCoCo method descriptor and source line to the aligned declaration."""
    measured = {}
    for cls in ET.parse(xml).iter("class"):
        owner = cls.get("name").replace("/", ".")
        for k in scope:
            m = snap.members[k]
            if m.owner != owner:
                continue
            name = m.symbol.split("(", 1)[0]
            matches = [
                x
                for x in cls.findall("method")
                if x.get("name") == name
                and m.location()["start"]
                <= int(x.get("line", "0"))
                <= m.location()["end"]
            ]
            if len(matches) != 1:
                continue
            node = matches[0]
            ctr = node.find("counter[@type='INSTRUCTION']")
            if ctr is not None and int(ctr.get("covered")):
                measured[k] = node.get("desc")
    return measured


def invoke(v, d, classes, libs, selector, expected, caller, scope, agent=None):
    d.mkdir()
    if (v.baseline / "src/test/resources").exists():
        shutil.copytree(v.baseline / "src/test/resources", d / "src/test/resources")
    rc, _ = command(
        d,
        "junit",
        [
            v.bin / "java",
            *getattr(v, "replay_vm", ()),
            *(["-javaagent:" + str(v.cfg["agent"])] if v.cfg["agent"] else []),
            *([agent] if agent else []),
            "-Xmx448m",
            "-ea",
            "-Duser.language=en",
            "-Duser.country=US",
            "-Dfile.encoding=UTF-8",
            "-Djava.io.tmpdir=" + str(d),
            "-cp",
            cp([classes, *libs, *v.cfg["resources"]]),
            "org.junit.platform.console.ConsoleLauncher",
            "execute",
            "--details=summary",
            "--disable-ansi-colors",
            "--fail-if-no-tests",
            "--reports-dir=" + str(d / "xml"),
            "--select-method=" + selector,
        ],
    )
    rows = [
        r for f in (d / "xml").glob("TEST-*.xml") for r in ET.parse(f).iter("testcase")
    ]
    require(len(rows) == 1 and rc in (0, 1), "execution_count")
    r = rows[0]
    uid = re.search(r"(?m)^unique-id: (.+)$", r.findtext("system-out", ""))
    require(
        uid
        and uid[1].strip() == expected
        and r.get("classname") + "#" + r.get("name") == selector
        and r.find("skipped") is None,
        "execution_identity",
    )
    row = dict(status="PASS")
    for tag, kind in [("error", "ERROR"), ("failure", "FAIL")]:
        fail = r.find(tag)
        if fail is None:
            continue
        frames = set(re.findall(r"\bat ([\w.$]+)\(", fail.text or ""))
        row = dict(
            status=kind,
            type=fail.get("type", ""),
            message=hashlib.sha256(fail.get("message", "").encode()).hexdigest(),
            direct=caller.split("(")[0].replace("#", ".") in frames,
            production=sorted(
                k for k in scope if k.split("(")[0].replace("#", ".") in frames
            ),
        )
    require((rc == 0) == (row["status"] == "PASS"), "exit_disagrees")
    return row


def observe(v, folder, classes, libs, snap, key, uid, caller, scope, agent, cli):
    folder.mkdir()
    row = invoke(v, folder / "plain", classes, libs, key, uid, caller, scope)
    path = folder / "jacoco.exec"
    owners = sorted({snap.members[k].owner.split("$")[0] for k in scope})
    require(
        all(re.fullmatch(r"[\w.$]+", o) for o in owners)
        and "," not in str(path) + str(agent),
        "invalid_instrumentation",
    )
    flag = f"-javaagent:{agent}=destfile={path},append=false,includes=" + ":".join(
        n + "*" for n in owners
    )
    again = invoke(v, folder / "measured", classes, libs, key, uid, caller, scope, flag)
    require(again == row, "unstable_probe")
    xml = coverage_report(folder, v.bin / "java", cli, path, libs[0])
    row["hits"] = summarise(xml, scope, snap)
    if folder.parent.name == "after":
        requested = {}
        source_keys = {}
        for k in row["hits"]:
            member = snap.members[k]
            package = snap.files[member.path]["package"].replace(".", "/")
            rel = (package + "/" + member.path.split("/")[-1]).lstrip("/")
            source_keys[k] = rel
            requested.setdefault(rel, set()).update(scope[k]["after_lines"])
        files = coverage(xml, requested)["files"]
        row["covered_changes"] = {
            k: sorted(
                set(files.get(rel, {}).get("covered", []))
                & set(scope[k]["after_lines"])
            )
            for k, rel in source_keys.items()
        }
    return row


def failure(row, shared):
    if not row.get("direct"):
        return False
    if row["status"] == "FAIL":
        return is_assertion(row["type"])
    return (
        row["status"] == "ERROR"
        and row["type"].endswith("Exception")
        and bool(set(row["production"]) & shared)
    )


def compare(scope, observations, isolated):
    """A discriminating upstream test is mandatory, even for green legacy runs."""
    signals = []
    for key, versions in observations.items():
        a, b, t = [versions[s] for s in SIDES]
        shared = {
            k
            for k in scope
            if b.get("covered_changes", {}).get(k)
            and all(k in r["hits"] for r in (a, b, t))
            and a["hits"][k] == b["hits"][k] == t["hits"][k]
        }
        if a["status"] == b["status"] == t["status"] == "PASS":
            continue
        if not shared or b["status"] != "PASS" or not failure(a, shared):
            return "INCONCLUSIVE", signals
        if t["status"] == "PASS":
            kind = "POST_BEHAVIOR_OBSERVED"
        elif (
            failure(t, shared)
            and all(t[k] == a[k] for k in ("status", "type", "message"))
            and (
                t["status"] == "FAIL"
                or set(t["production"]) & set(a["production"]) & shared
            )
        ):
            kind = "BLOCKED_SUITE_REPRODUCED" if isolated else "SAME_FAILURE_OBSERVED"
        else:
            return "INCONCLUSIVE", signals
        signals.append(dict(test=key, finding=kind, methods=sorted(shared)))
    kinds = {s["finding"] for s in signals}
    if len(kinds) != 1:
        return "INCONCLUSIVE", signals
    kind = kinds.pop()
    if kind == "POST_BEHAVIOR_OBSERVED":
        hits = {k for s in signals for k in s["methods"]}
        if isolated or hits != set(scope):
            return "INCONCLUSIVE", signals
        guarded = {k for k in hits if scope[k]["local_guard_absent"]}
        if guarded and guarded != hits:
            return "INCONCLUSIVE", signals
        if guarded and all(
            any(
                set(scope[k]["guarded_lines"])
                & set(observations[r["test"]]["after"]["covered_changes"].get(k, []))
                for r in signals
                if k in r["methods"]
            )
            for k in hits
        ):
            kind = "LOCAL_GUARD_ABSENT"
        elif guarded or not all(scope[k]["different_body"] for k in hits):
            return "INCONCLUSIVE", signals
    return kind, signals


def inventory(folder):
    return {str(p.relative_to(folder)): sha(p) for p in sorted(folder.rglob("*.class"))}


def run(v, frozen, snapshots, history, tools):
    root = v.root / "semantics"
    root.mkdir()
    data = dict(
        status="INCONCLUSIVE",
        diagnostic_only=True,
        observations={},
        signals=[],
        source_ids=[s.id for s in snapshots],
        providers={},
    )
    pre, post, old = snapshots
    try:
        require(
            frozen["contract"]["kind"] == "REPAIR"
            and frozen["plan"].get("status") == "READY",
            "unsupported_contract",
        )
        scope = methods(*snapshots)
        data["methods"] = scope
        require(scope and len(scope) <= LIMIT, "no_bounded_method_scope")
        plan = frozen["plan"]
        entry = frozen["suites"]["focus"]
        isolated = entry["status"] != "STABLE"
        if isolated:
            require(
                entry["status"] == "TEST_COMPILE_ERROR", "unstable_or_missing_tests"
            )
            classes, rows, mode = migrate(
                v,
                root,
                plan,
                history,
                lambda: build(v, root / "compile-api", post, history),
            )
        else:
            classes, rows, mode = (
                v.baseline / "focus-classes",
                entry["rows"],
                "ORIGINAL",
            )
        data["isolated"] = isolated
        selected = {k: resolve(plan["methods"], k) for k in rows}
        selected = {k: m for k, m in selected.items() if m in plan["targets"]}
        require(
            set(selected.values()) == set(plan["targets"])
            and 0 < len(selected) <= LIMIT,
            "target_inventory",
        )
        require(
            all(
                re.fullmatch(r"[\w.$]+#[\w$]+(?:\(\))?", k)
                and rows[k][1] in ("PASS", "FAIL", "ERROR")
                and plan["intent"][m].get("after")
                for k, m in selected.items()
            ),
            "unsupported_target",
        )
        require(
            tools and sha(tools) == frozen["coverage_manifest"], "missing_coverage_lock"
        )
        cfg = load(tools)
        agent = (tools.parent / cfg["agent"]).resolve()
        require(sha(agent) == AGENT_SHA256, "agent_hash")
        cli = read_lock((tools.parent / cfg["jacoco"]).resolve())
        locked = inventory(classes)
        require(locked, "missing_tests")
        data["test_digest"] = digest(locked)
        data["probe"] = dict(
            mode=mode,
            removed=len(plan.get("removed", ())),
            classes=str(classes.relative_to(v.root)),
            inventory={k: row[0] for k, row in rows.items()},
            targets={k: rows[k][1] for k in selected},
        )
        require(not plan.get("removed"), "removed_test_methods")
        if mode == "COMPILE_ONLY_API":
            raise ValueError("compile_only_api")
        builds = {}
        for side, snap in zip(SIDES, snapshots):
            builds[side], data["providers"][side] = build(
                v, root / side, snap, history if side != "legacy" else None
            )
        require(
            data["providers"]["before"] == data["providers"]["after"], "provider_drift"
        )
        binaries = {side: inventory(d) for side, d in builds.items()}
        require(
            all(binaries.values())
            and not any(locked.keys() & z.keys() for z in binaries.values()),
            "class_shadowing",
        )
        data["class_digests"] = {k: digest(z) for k, z in binaries.items()}
        for i, (key, caller) in enumerate(sorted(selected.items())):
            obs = data["observations"][key] = {}
            for side, snap in zip(SIDES, snapshots):
                obs[side] = observe(
                    v,
                    root / side / ("test-" + str(i)),
                    classes,
                    [builds[side], *v.libs],
                    snap,
                    key,
                    rows[key][0],
                    caller,
                    scope,
                    agent,
                    cli,
                )
            prior = rows[key]
            t = obs["legacy"]
            require(
                prior[1] == t["status"]
                and (
                    prior[1] == "PASS"
                    or (
                        prior[2]["type"] == t["type"]
                        and prior[2]["full_message_sha256"] == t["message"]
                    )
                ),
                "legacy_replay_drift",
            )
        require(
            inventory(classes) == locked
            and binaries == {s: inventory(d) for s, d in builds.items()},
            "class_drift",
        )
        data["status"], data["signals"] = compare(scope, data["observations"], isolated)
    except (KeyError, ValueError, OSError, ET.ParseError) as exc:
        data["reason"] = str(exc)[:180]
        if frozen["suites"]["focus"]["status"] == "TEST_COMPILE_ERROR":
            data["status"] = "SUITE_BLOCKED_UNCONFIRMED"
    data["next_step"] = {
        "INCONCLUSIVE": "REVIEW_EVIDENCE",
        "SUITE_BLOCKED_UNCONFIRMED": "RESTORE_TESTS",
        "BLOCKED_SUITE_REPRODUCED": "RESTORE_TESTS_AND_REVIEW_BEHAVIOR",
        "SAME_FAILURE_OBSERVED": "REVIEW_BEHAVIOR_FOR_BACKPORT",
        "POST_BEHAVIOR_OBSERVED": "CHECK_UNTESTED_INPUTS",
        "LOCAL_GUARD_ABSENT": "CHECK_INDIRECT_PATHS",
    }[data["status"]]
    save(root / "observations.json", data)
    return data
