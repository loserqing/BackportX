"""Restore javac-resolved import dependencies inside a single copied Java body."""

from .model import require, tokens, txt, walk
from .port import apply_edits
from .toolchain import call_bindings
from .verify import command, save


def imports(snapshot, path):
    return {
        "".join(t for t in tokens(node) if t not in {"import", "static", ";"})
        for node in snapshot.files[path]["root"].named_children
        if node.type == "import_declaration"
    }


def references(v, folder, source):
    bound = call_bindings(
        folder,
        source,
        v.cfg["release"],
        v.cfg["classpath"],
        command,
        v.bin / "java",
        v.compiler,
        references=True,
    )
    require(bound["status"] == "OK", "unresolved rollback dependencies")
    return bound["references"]


def restore(v, root, label, donor, variant, key):
    """Qualify only references copied from the donor. Never modify file imports."""
    old, new = donor.members[key], variant.members[key]
    if not old.body or not new.body:
        return variant, []
    lost = imports(donor, old.path) - imports(variant, new.path)
    if not lost:
        return variant, []
    names = {i.rsplit(".", 1)[-1] for i in lost}
    if "*" not in names and not any(
        n.type in ("identifier", "type_identifier") and txt(n) in names
        for n in walk(old.body)
    ):
        return variant, []
    require(txt(old.body) == txt(new.body), "copied body drift")
    folder = root / (label + "-dependencies")
    folder.mkdir()
    original = references(v, folder / "donor", donor)
    edits = []
    for site, (qualified, identity) in original.items():
        path, begin, end = site.rsplit(":", 2)
        start, stop = int(begin), int(end)
        if (
            path != old.path
            or not old.body.start_byte <= start < stop <= old.body.end_byte
        ):
            continue
        owner, _, simple = qualified.rpartition(".")
        if qualified not in lost and owner + ".*" not in lost:
            continue
        offset = start - old.body.start_byte
        if old.body.text[offset : offset + stop - start] != simple.encode():
            continue
        require(owner and len(edits) < 128, "unsupported rollback reference")
        edits.append((new.body.start_byte + offset, qualified, identity))
    if not edits:
        return variant, []
    # Prefixing the actual identifier avoids rebinding other members in this file.
    changes, expected = [], {}
    shift = 0
    for pos, qualified, identity in sorted(edits):
        prefix = qualified.rpartition(".")[0] + "."
        changes.append((new.path, pos, pos, prefix))
        begin = pos + shift
        end = begin + len(qualified.encode())
        expected[f"{new.path}:{begin}:{end}"] = (qualified, identity)
        shift += len(prefix.encode())
    result = apply_edits(variant, changes)
    checked = references(v, folder / "projection", result)
    require(
        all(checked.get(k) == x for k, x in expected.items()), "rollback binding drift"
    )
    save(
        folder / "confirmed.json",
        dict(
            method=key,
            donor=donor.id,
            before=variant.id,
            after=result.id,
            bindings=expected,
        ),
    )
    return result, sorted({identity for _, identity in expected.values()})
