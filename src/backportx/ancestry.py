"""Resolve Java type introductions in a pinned, local Git interval."""

import os
import re
import subprocess

from .model import Snapshot, require, txt
from .port import declarations, package_owner


class History:
    def git(self, *args, stdin=None):
        proc = subprocess.run(
            ["git", "--no-replace-objects", "-C", self.repo, *args],
            input=stdin,
            capture_output=True,
            timeout=30,
            env={
                **{
                    k: os.environ[k]
                    for k in ("PATH", "HOME", "TMPDIR", "SystemRoot")
                    if k in os.environ
                },
                "GIT_ALLOW_PROTOCOL": "",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_LITERAL_PATHSPECS": "1",
            },
        )
        require(
            proc.returncode == 0,
            "local Git history incomplete or incompatible: " + args[0],
        )
        return proc.stdout.decode() if stdin is None else proc.stdout

    def __init__(self, repo, base, old, pre, target):
        self.repo = repo.resolve()
        self.cache = {}
        for rev in (base, old):
            require(
                re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", rev),
                "expected full Git commit IDs",
            )
            require(
                self.git("rev-parse", "--verify", rev + "^{commit}").strip() == rev,
                "wrong commit",
            )
        self.git("merge-base", "--is-ancestor", old, base)
        self.base, self.old = base, old
        self.paths = {}
        for rev, snap in ((base, pre), (old, target)):
            self.paths[rev] = set(
                self.git("ls-tree", "-r", "--name-only", "-z", rev).split("\0")
            )
            for path, source in snap.sources.items():
                require(
                    path in self.paths[rev] and self.read(rev, path) == source,
                    "history mismatch: " + path,
                )
        self.roots = set()
        for p, s in pre.sources.items():
            tail = package_owner(p, s).replace(".", "/") + ".java"
            require(p.endswith(tail), "source layout does not match package")
            self.roots.add(p[: -len(tail)])
        self.record = dict(base=base, target=old, providers=[], trials=[])

    def read(self, rev, path):
        key = rev, path
        if key not in self.cache:
            text = self.git("cat-file", "blob", rev + ":" + path)
            require(len(text) <= 2_000_000, "large history blob")
            self.cache[key] = text
        return self.cache[key]

    def find(self, owner):
        paths = [root + owner.replace(".", "/") + ".java" for root in self.roots]
        options = [p for p in paths if p in self.paths[self.base]]
        require(len(options) <= 1, "ambiguous provider: " + owner)
        return options[0] if options else None

    def locate(self, snapshot, path, symbol):
        """Resolve explicit imports, a peer type, or the nearest enclosing superclass."""

        def qualify(info, simple):
            if "." in simple:
                return simple
            imports = [
                i[7:-1]
                for i in info["imports"]
                if i.startswith("import ")
                and not i.startswith("import static ")
                and i.endswith("." + simple + ";")
            ]
            require(len(imports) <= 1, "ambiguous imports")
            return (
                imports[0]
                if imports
                else ".".join(filter(None, [info["package"], simple]))
            )

        peer = qualify(snapshot.files[path], symbol)
        source = self.find(peer)
        owner = package_owner(path, snapshot.sources[path])
        current = snapshot
        for _ in range(12):
            node = declarations(current)[owner][1]
            superclass = txt(node.child_by_field_name("superclass"))
            if not superclass:
                break
            owner = qualify(current.files[path], superclass.split("<")[0].split()[-1])
            path = self.find(owner)
            if not path:
                break
            current = Snapshot({path: self.read(self.base, path)})
            nested = owner + "$" + symbol
            if nested in current.classes:
                require(
                    not source, "ambiguous nested and top-level provider: " + symbol
                )
                return path, nested
        if source:
            return source, peer
        return None

    def introduction(self, path, owner, *, method=None):
        symbol = owner.split("$")[-1].split(".")[-1]
        require(re.fullmatch(r"\w+", symbol), "unsupported type name")
        pattern = (
            r"(class|interface|enum|record)[[:space:]]+" + symbol + "([^[:alnum:]_]|$)"
        )
        if method:
            require(
                re.fullmatch(r"\w+", method.symbol.split("(")[0]),
                "unsupported method name",
            )
            pattern = (
                r"static[[:space:]].*[[:space:]]"
                + method.symbol.split("(")[0]
                + "[[:space:]]*[(]"
            )
        changes = self.git(
            "log",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "-n",
            "65",
            "--format=%H",
            "-G",
            pattern,
            self.old + ".." + self.base,
            "--",
            path,
        ).splitlines()
        require(len(changes) < 65, "provider history budget exceeded")
        hits = []
        for rev in changes:
            parents = self.git("rev-list", "--parents", "-n", "1", rev).split()[1:]
            require(len(parents) == 1, "ambiguous or shallow provider history")
            parent = parents[0]
            if not self.git("ls-tree", rev, "--", path):
                continue
            post = Snapshot({path: self.read(rev, path)})
            pre = (
                Snapshot({path: self.read(parent, path)})
                if self.git("ls-tree", parent, "--", path)
                else None
            )
            if method:
                if method.key in post.members and (
                    not pre or method.key not in pre.members
                ):
                    hits.append((rev, pre, post))
            elif owner in post.classes and (not pre or owner not in pre.classes):
                hits.append((rev, pre, post))
        require(len(hits) == 1, "missing or ambiguous introduction: " + owner)
        self.git("merge-base", "--is-ancestor", self.old, hits[0][0])
        return hits[0]

    def exposure(self, path, owner, method):
        """Only a unique protected -> public modifier edit on an unchanged method."""
        from .model import changed, tokens
        from .port import apply_edits

        key = owner + "#" + method + "()"
        old = Snapshot({path: self.read(self.old, path)})
        require(key in old.members, "missing prior method: " + key)
        changes = self.git(
            "log",
            "--no-ext-diff",
            "--no-textconv",
            "-n",
            "33",
            "--format=%H",
            "-G",
            "public[[:space:]].*" + method + "[(]",
            self.old + ".." + self.base,
            "--",
            path,
        ).splitlines()
        require(len(changes) < 33, "access history budget exceeded")
        hits = []
        for rev in changes:
            parents = self.git("rev-list", "--parents", "-n", "1", rev).split()[1:]
            require(len(parents) == 1, "incomplete visibility history")
            if not self.git("ls-tree", parents[0], "--", path):
                continue
            a, b = [Snapshot({path: self.read(r, path)}) for r in (parents[0], rev)]
            if key not in a.members or key not in b.members:
                continue
            member = old.members[key]
            edits = [
                (path, c.start_byte, c.end_byte, "public")
                for n in member.node.children
                if n.type == "modifiers"
                for c in n.children
                if c.type == "protected"
            ]
            if len(edits) != 1 or list(tokens(member.node)) != list(
                tokens(a.members[key].node)
            ):
                continue
            projected = apply_edits(old, edits)
            if list(tokens(projected.members[key].node)) == list(
                tokens(b.members[key].node)
            ):
                hits.append(
                    (rev, projected.sources[path], sorted(set(changed(a, b)) - {key}))
                )
        require(len(hits) == 1, "unconfirmed visibility prerequisite: " + key)
        self.git("merge-base", "--is-ancestor", self.old, hits[0][0])
        return hits[0]
