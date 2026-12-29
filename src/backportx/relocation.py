"""Use library hints to locate old declarations. Require exact, isolated body edits."""

from pathlib import Path
import re
from .graph import same
from .port import apply_edits
from .model import Snapshot, changed, txt, require
from .toolchain import read_lock
from .verify import save, jdk, command, cp


def relocate(before, after, old, events):
    left, right = dict(before), dict(after)
    replacements = {}
    for path in sorted((before.keys() & after.keys()) - old.keys()):
        if before[path] == after[path]:
            continue
        pre, post = Snapshot({path: before[path]}), Snapshot({path: after[path]})
        ops = changed(pre, post)
        if not ops or any(
            op != "modified" or pre.members[k].kind != "method" for k, op in ops.items()
        ):
            continue
        owners = {pre.members[k].owner for k in ops}
        if (
            len(owners) != 1
            or pre.files[path]["imports"] != post.files[path]["imports"]
        ):
            continue
        owner = next(iter(owners))
        if pre.classes[owner]["header"] != post.classes[owner]["header"]:
            continue
        choices = {
            (e["file"], e["class"])
            for e in events
            if e["from"] == path
            and e["owner"] == owner
            and e["kind"]
            in {
                "MOVE_CLASS",
                "RENAME_CLASS",
                "MOVE_RENAME_CLASS",
                "MOVE_AND_RENAME_CLASS",
                "MOVE_INNER_CLASS",
            }
        }
        if len(choices) != 1:
            continue
        dest, oldname = choices.pop()
        if dest not in old or dest in left:
            continue
        t = Snapshot({dest: old[dest]})
        matches = [
            key
            for key in t.classes
            if key.replace("$", ".") == oldname
            and t.classes[key]["package"] == pre.files[path]["package"]
        ]
        if len(matches) != 1:
            continue
        edits = []
        for key in ops:
            a, b = pre.members[key], post.members[key]
            member = t.members.get(matches[0] + "#" + a.symbol)
            if not (a.body and b.body and same(a, member) and a.header() == b.header()):
                break
            if re.search(r"\b" + re.escape(owner.split(".")[-1]) + r"\b", txt(b.body)):
                break
            edits.append(
                (dest, member.body.start_byte, member.body.end_byte, txt(b.body))
            )
        if len(edits) != len(ops):
            continue
        # Reject mixed edits outside the bodies, including class metadata.
        source_edits = [
            (
                path,
                pre.members[k].body.start_byte,
                pre.members[k].body.end_byte,
                txt(post.members[k].body),
            )
            for k in ops
        ]
        if apply_edits(pre, source_edits).sources != post.sources:
            continue
        left.pop(path)
        right.pop(path)
        left[dest] = old[dest]
        right[dest] = apply_edits(t, edits).sources[dest]
        replacements[path] = dest
    return left, right, replacements


def mine(before, after, old, lock, folder):
    upstream = Snapshot(before)
    Snapshot(after)
    folder.mkdir()
    paths = read_lock(lock)
    # Avoid handing the tool unrelated modules from a large legacy checkout.
    names = {Path(p).stem for p in before}
    packs = {info["package"] for info in upstream.files.values()}

    def relevant(path, text):
        return (
            Path(path).stem in names
            or any(n in text for n in names)
            or any("package " + p + ";" in text for p in packs)
        )

    subset = {k: v for k, v in old.items() if relevant(k, v)}
    if not subset:
        save(folder / "moves.json", dict(status="NO_CONTEXT", events=[], applied={}))
        return before, after, {}
    require(len(subset) <= 500, "narrow refactoring scope to at most 500 sources")
    for key in subset:
        require(
            not Path(key).is_absolute() and ".." not in Path(key).parts,
            "invalid legacy path",
        )
    for label, data in [("upstream", before), ("legacy", subset)]:
        for path, source in data.items():
            f = folder / label / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(source)
    rc, log = command(
        folder,
        "miner",
        [
            jdk() / "java",
            "-Xmx768m",
            "-Djava.io.tmpdir=" + str(folder),
            "-cp",
            cp(paths),
            Path(__file__).with_name("Moves.java"),
            folder / "upstream",
            folder / "legacy",
        ],
    )
    require(
        rc == 0 and "DONE" in log.splitlines(), "RefactoringMiner failed, see miner.log"
    )
    events = []
    for line in log.splitlines():
        parts = line.split("\t")
        if len(parts) == 6 and parts[0] == "MOVE":
            _, kind, path, owner, dest, new = parts
            if path in before and dest in subset:
                events.append(
                    dict(
                        kind=kind,
                        **{"from": path},
                        owner=owner,
                        file=dest,
                        **{"class": new},
                    )
                )
    left, right, mapping = relocate(before, after, old, events)
    save(
        folder / "moves.json",
        dict(status="COMPLETE", events=events, applied=mapping, scope=len(subset)),
    )
    return left, right, mapping
