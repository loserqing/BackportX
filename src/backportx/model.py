"""Read-only Java source index. All coordinates refer to UTF-8 bytes, lines are 1-based."""

import json
import re
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path, PurePosixPath

import tree_sitter as ts
import tree_sitter_java

LANG = ts.Language(tree_sitter_java.language())
TYPES = {
    "class_declaration",
    "interface_declaration",
    "record_declaration",
    "annotation_type_declaration",
    "enum_declaration",
}
METHODS = {
    "method_declaration",
    "constructor_declaration",
    "compact_constructor_declaration",
}
MEMBERS = METHODS | {
    "field_declaration",
    "constant_declaration",
    "static_initializer",
    "enum_constant",
    "annotation_type_element_declaration",
    "block",
}
COMMENT = {"line_comment", "block_comment"}


def require(check, reason):
    if not check:
        raise ValueError(reason)


def read_sources(path):
    p = Path(path)
    if p.is_file() and p.suffix == ".json":
        value = json.loads(p.read_bytes())
        require(
            isinstance(value, dict) and all(isinstance(v, str) for v in value.values()),
            "expected a path-to-source object",
        )
        return value
    require(p.is_dir(), "Provide a Java source directory or JSON path-to-source map")
    result = {}
    for file in sorted(p.rglob("*.java")):
        require(not file.is_symlink(), "Symlink not supported: " + str(file))
        result[file.relative_to(p).as_posix()] = file.read_bytes().decode()
    return result


def digest(item):
    raw = json.dumps(
        item, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()
    return sha256(raw).hexdigest()


def txt(node):
    return node.text.decode() if node else ""


def walk(node):
    yield node
    for child in node.named_children:
        yield from walk(child)


def tokens(node):
    if node.type in COMMENT:
        return
    if not node.child_count:
        yield txt(node)
    for c in node.children:
        yield from tokens(c)


def parts(node):
    return "".join(tokens(node)) if node else ""


def line(node):
    return node.start_point.row + 1


def name(node):
    return txt(node.child_by_field_name("name"))


def signature(node):
    params = node.child_by_field_name("parameters")
    args = []
    for p in params.named_children if params else ():
        if p.type in COMMENT or p.type == "receiver_parameter":
            continue
        if p.type == "spread_parameter":
            t = next(
                c for c in p.named_children if c.type not in COMMENT | {"modifiers"}
            )
            args.append(parts(t) + "...")
        else:
            args.append(
                parts(p.child_by_field_name("type"))
                + parts(p.child_by_field_name("dimensions"))
            )
    return "(" + ",".join(args) + ")"


@dataclass
class Member:
    path: str
    owner: str
    symbol: str
    node: object
    kind: str
    key: str
    body: object = None
    calls: set = field(default_factory=set)
    locks: set = field(default_factory=set)
    flags: set = field(default_factory=set)

    def location(self):
        return dict(
            path=self.path, start=line(self.node), end=self.node.end_point.row + 1
        )

    def header(self):
        if not self.body:
            return txt(self.node)
        return (
            self.node.text[: self.body.start_byte - self.node.start_byte]
            .decode()
            .strip()
        )

    def facts(self):
        return dict(
            **self.location(),
            kind=self.kind,
            signature=self.header()[:320],
            calls=sorted(self.calls),
            synchronization=sorted(self.locks),
        )


class Snapshot:
    def __init__(self, sources):
        require(isinstance(sources, dict) and sources, "Empty source snapshot")
        self.sources = dict(sources)
        self.id = digest(sources)
        self.members, self.classes, self.files = {}, {}, {}
        parser = ts.Parser(LANG)
        for path, source in sorted(sources.items()):
            p = PurePosixPath(path)
            require(
                isinstance(source, str)
                and path.endswith(".java")
                and not p.is_absolute()
                and ".." not in p.parts
                and path == str(p)
                and "\\" not in path
                and not re.search(r"[\x00-\x1f]", path),
                "Invalid source path",
            )
            root = parser.parse(source.encode()).root_node
            require(not root.has_error, "Invalid Java syntax: " + path)
            package, imports = "", []
            for c in root.named_children:
                if c.type == "package_declaration":
                    package = txt(c).split()[-1].rstrip(";")
                if c.type == "import_declaration":
                    imports.append(txt(c).strip())
            self.files[path] = dict(package=package, imports=sorted(imports), root=root)
            for c in root.named_children:
                if c.type in TYPES:
                    self._index(c, path, package, "")

    def _index(self, node, path, package, prefix):
        nested = prefix + name(node)
        owner = (package + "." if package else "") + nested
        require(owner not in self.classes, "Ambiguous type: " + owner)
        body = node.child_by_field_name("body")
        require(body is not None, "Missing class body")
        self.classes[owner] = dict(
            path=path,
            header=node.text[: body.start_byte - node.start_byte].decode().strip(),
            nested=nested,
            package=package,
            fields={},
            states=[],
            methods=[],
        )
        info = self.classes[owner]
        seq = 0
        children = []
        for x in body.named_children:
            children.extend(
                x.named_children if x.type == "enum_body_declarations" else [x]
            )
        for x in children:
            if x.type in TYPES:
                self._index(x, path, package, nested + "$")
                continue
            if x.type not in MEMBERS:
                continue
            if x.type in METHODS:
                member = name(x) + signature(x)
                kind = "method"
                info["methods"].append(member)
            elif x.type in ("constant_declaration", "field_declaration"):
                names = [
                    name(v) for v in x.named_children if v.type == "variable_declarator"
                ]
                for n in names:
                    info["fields"][n] = parts(x.child_by_field_name("type"))
                member, kind = ",".join(names), "field"
            elif x.type in ("static_initializer", "block"):
                seq += 1
                member, kind = "<initializer>" + str(seq), "initializer"
            else:
                member, kind = name(x), x.type
                if x.type == "enum_constant":
                    info["states"].append(member)
            key = owner + "#" + member
            require(key not in self.members, "Ambiguous member: " + key)
            m = Member(path, owner, member, x, kind, key, x.child_by_field_name("body"))
            for expr in walk(x):
                if expr.type == "method_invocation":
                    m.calls.add(
                        parts(expr.child_by_field_name("object")) + "." + name(expr)
                    )
                elif expr.type == "synchronized_statement":
                    m.locks.add(
                        "monitor:"
                        + parts(
                            next(
                                z
                                for z in expr.named_children
                                if z.type == "parenthesized_expression"
                            )
                        )
                    )
                elif expr.type == "modifiers" and expr.parent == x:
                    m.flags.update(
                        set(tokens(expr))
                        & {
                            "volatile",
                            "synchronized",
                            "static",
                            "final",
                            "public",
                            "private",
                            "protected",
                        }
                    )
                elif expr.type == "type_identifier" and re.search(
                    "Atomic|Lock$|Concurrent", txt(expr)
                ):
                    m.locks.add(txt(expr))
            m.locks.update(m.flags & {"volatile", "synchronized"})
            m.locks.update(
                c
                for c in m.calls
                if c.endswith((".compareAndSet", ".lock", ".unlock", ".getAndSet"))
            )
            self.members[key] = m

    def resolve(self, owner):
        if owner in self.classes:
            return owner
        matches = [
            k
            for k, v in self.classes.items()
            if v["nested"] == owner.rsplit(".", 1)[-1]
        ]
        return matches[0] if len(matches) == 1 else None


def changed(before, after):
    delta = {}
    for k in sorted(set(before.members) | set(after.members)):
        if k not in after.members:
            delta[k] = "removed"
        elif k not in before.members:
            delta[k] = "added"
        elif tuple(tokens(before.members[k].node)) != tuple(
            tokens(after.members[k].node)
        ):
            delta[k] = "modified"
    return delta
