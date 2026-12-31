"""Identify uses of a renamed local definition separately from executable edits."""

import ast
import dis
import types
from .model import digest, require


def instructions(text, name, source, fresh):
    """Compare physical instructions modulo a single local slot split."""
    code = compile(text, "<scope>", "exec", dont_inherit=True)
    functions = [
        c for c in code.co_consts if isinstance(c, types.CodeType) and c.co_name == name
    ]
    require(len(functions) == 1, "ambiguous function")
    fn = functions[0]
    require(
        not fn.co_cellvars and not fn.co_freevars and not fn.co_exceptiontable,
        "indirect control flow",
    )
    active = False
    rows = []
    for ins in dis.get_instructions(fn):
        arg = ins.arg
        if ins.opcode in dis.haslocal:
            arg = ins.argval
            if arg == fresh:
                if ins.opname == "STORE_FAST" and not active:
                    active = True
                else:
                    require(active and ins.opname == "LOAD_FAST", "ambiguous local")
                arg = source
            elif arg == source:
                require(not active, "old binding still used")
        rows.append((ins.offset, ins.opname, arg, ins.starts_line))
    return fn.co_consts, fn.co_names, rows


def projection(old, new):
    """Construct a control from the parent alone plus a fresh local name.

    Restrict to one unconditional store. Every use that follows must be a load
    from that same definition. Other edits stay visible to coverage checks.
    """

    def index(text):
        fs = [f for f in ast.parse(text).body if isinstance(f, ast.FunctionDef)]
        require(len({f.name for f in fs}) == len(fs), "ambiguous definition")
        return {f.name: f for f in fs}

    left, right = index(old), index(new)
    require(left.keys() == right.keys(), "definition drift")
    changes = [
        (a, right[k]) for k, a in left.items() if ast.dump(a) != ast.dump(right[k])
    ]
    require(len(changes) == 1, "expected one modified function")
    a, b = changes[0]
    for fn in (a, b):
        for statement in fn.body:
            for node in ast.walk(statement):
                require(
                    not isinstance(
                        node,
                        (
                            ast.Lambda,
                            ast.ClassDef,
                            ast.FunctionDef,
                            ast.AsyncFunctionDef,
                            ast.comprehension,
                            ast.NamedExpr,
                            ast.Nonlocal,
                            ast.Global,
                            ast.Yield,
                            ast.YieldFrom,
                            ast.Try,
                            ast.Match,
                            ast.Import,
                            ast.ImportFrom,
                        ),
                    ),
                    "unsupported scope",
                )
                if isinstance(node, (ast.Name, ast.Attribute)):
                    require(
                        (node.id if isinstance(node, ast.Name) else node.attr)
                        not in {
                            "locals",
                            "eval",
                            "exec",
                            "globals",
                            "vars",
                            "dir",
                            "_getframe",
                            "currentframe",
                            "f_locals",
                        },
                        "reflective access",
                    )

    def stores(fn):
        return {
            s.lineno: s
            for s in fn.body
            if isinstance(s, ast.Assign)
            and s.lineno == s.end_lineno
            and len(s.targets) == 1
            and isinstance(s.targets[0], ast.Name)
        }

    x, y = stores(a), stores(b)
    anchors = [
        n
        for n in x.keys() & y.keys()
        if x[n].targets[0].id != y[n].targets[0].id
        and ast.dump(x[n].value) == ast.dump(y[n].value)
    ]
    require(len(anchors) == 1, "no unique store")
    anchor = anchors[0]
    source, fresh = x[anchor].targets[0].id, y[anchor].targets[0].id
    require(
        source.isascii() and fresh.isascii() and not fresh.startswith("__"),
        "ambiguous spelling",
    )
    require(
        all(
            not (
                isinstance(n, ast.Name)
                and n.id == fresh
                or isinstance(n, ast.arg)
                and n.arg == fresh
            )
            for n in ast.walk(a)
        ),
        "destination already used",
    )
    # A shared source line or a changed indent can hide an extra operation.
    for fn in (a, b):
        require(sum(n.lineno == anchor for n in fn.body) == 1, "shared assignment line")
    for n in ast.walk(b):
        if isinstance(n, ast.Name) and n.id in (source, fresh):
            require(
                n.lineno <= anchor or isinstance(n.ctx, ast.Load), "reassigned binding"
            )
    lines = old.splitlines(keepends=True)
    edits = []
    for n in ast.walk(a):
        if not isinstance(n, ast.Name) or n.id != source:
            continue
        if n.lineno <= anchor and n is not x[anchor].targets[0]:
            continue
        require(
            n is x[anchor].targets[0] or isinstance(n.ctx, ast.Load), "reassigned local"
        )
        edits.append((n.lineno, n.col_offset, n.end_col_offset))
    for line, i, j in sorted(edits, reverse=True):
        raw = lines[line - 1].encode()
        require(raw[i:j] == source.encode(), "spelling mismatch")
        lines[line - 1] = (raw[:i] + fresh.encode() + raw[j:]).decode()
    control = "".join(lines)
    require(
        instructions(old, a.name, source, fresh)
        == instructions(control, a.name, source, fresh),
        "instruction drift",
    )
    newlines = new.splitlines(keepends=True)
    require(len(lines) == len(newlines), "layout drift")
    delta = [i for i, (p, q) in enumerate(zip(lines, newlines), 1) if p != q]
    require(len(delta) == 1 and anchor < delta[0] <= a.end_lineno, "ambiguous residual")

    def expression(fn):
        nodes = [
            n for n in ast.walk(fn) if isinstance(n, ast.stmt) and n.lineno == delta[0]
        ]
        require(
            len(nodes) == 1 and isinstance(nodes[0], (ast.If, ast.Return)),
            "not an isolated expression",
        )
        node = nodes[0]
        expr = node.test if isinstance(node, ast.If) else node.value
        require(expr and expr.end_lineno == node.lineno, "multiline expression")
        return node.col_offset, type(node), expr

    col, kind, old_expr = expression(a)
    offset, new_kind, new_expr = expression(b)
    require(
        col == offset and kind == new_kind and ast.dump(old_expr) != ast.dump(new_expr),
        "statement drift",
    )
    require(
        any(isinstance(n, ast.Name) and n.id == fresh for n in ast.walk(new_expr)),
        "unrelated local",
    )
    # The original binding must never be silently substituted on a second path.
    require(
        all(
            n.lineno <= anchor or n.lineno in delta
            for n in ast.walk(b)
            if isinstance(n, ast.Name) and n.id == source
        ),
        "unmatched use",
    )
    return control, dict(
        function=a.name,
        source=source,
        fresh=fresh,
        store=anchor,
        uses=sorted({n for n, _, _ in edits} - {anchor, *delta}),
        behavior=delta[0],
        control_sha256=digest(control),
        residual=digest([lines[delta[0] - 1], newlines[delta[0] - 1]]),
    )


def validate(row, parent, result, path):
    focus = parent["results"]["focus"]
    failing = {k for k, v in focus.items() if v.startswith("ASSERT:")}
    require(failing, "no failing tests")
    old, new = (x["lines"][path] for x in (parent, result))
    for line in (row["store"], row["behavior"]):
        require(
            all(failing <= set(side[str(line)]) for side in (old, new)),
            "unexercised definition or behavior",
        )
    for line in row["uses"]:
        unchanged = {
            k
            for k, v in focus.items()
            if v == result["results"]["focus"].get(k) == "PASS"
        }
        old_hits = unchanged.intersection(old[str(line)])
        new_hits = unchanged.intersection(new[str(line)])
        require(old_hits and old_hits == new_hits, "renamed consumer coverage drift")
    return sorted(failing)


def plan(trees, changed):
    """Determine scope from source only, before consulting any coverage or verdict."""
    if len(changed) != 1:
        return {}, dict(status="UNRESOLVED", reason="multiple files")
    path = next(iter(changed))
    controls = {}
    rows = {}
    try:
        for left, right in (("before", "after"), ("target", "candidate")):
            control, row = projection(trees[left][path], trees[right][path])
            controls[left] = {**trees[left], path: control}
            rows[left] = row
        for k in ("function", "source", "fresh", "residual"):
            require(
                rows["before"][k] == rows["target"][k],
                "different upstream and candidate edits",
            )
        return controls, dict(status="PLANNED", path=path, pairs=rows)
    except (ValueError, SyntaxError, TypeError, KeyError, IndexError) as exc:
        return {}, dict(status="UNRESOLVED", reason=str(exc)[:160])


def measure(out, trees, changed, inputs, evidence, controls, scope, observe, gaps):
    """Keep all raw findings. A projection must reproduce failures AND coverage."""
    raw = gaps(trees, evidence, changed)
    result = dict(scope, raw_coverage_gaps=raw)
    probes = {}
    if not controls:
        return raw, result, probes
    if not raw:
        return raw, dict(result, status="NO_COVERAGE_GAPS"), probes
    try:
        # Never remove a gap for an unexecuted branch, assignment or real change.
        uses = {
            f"{stage}:{scope['path']}:{line}"
            for left, right in (("before", "after"), ("target", "candidate"))
            for stage in (left, right)
            for line in scope["pairs"][left]["uses"]
        }
        require(set(raw) <= uses, "gap outside proven local loads")
        for left, right in (("before", "after"), ("target", "candidate")):
            row = scope["pairs"][left]
            failing = validate(row, evidence[left], evidence[right], scope["path"])
            tests = {k: inputs[k] for k in evidence[left]["results"]}
            for attempt in ("first", "repeat"):
                label = "binding-" + left + "-" + attempt
                probe = observe(out, label, controls[left], tests, changed)
                probes[label] = probe
                require(
                    probe == evidence[left],
                    "renaming changed outcomes, identities, or coverage",
                )
            result.setdefault("assertions", {})[left] = failing
        require(
            result["assertions"]["before"] == result["assertions"]["target"],
            "different failing cases",
        )
        remaining = gaps({**trees, **controls}, evidence, changed)
        require(not remaining, "residual changes not exercised")
        result.update(
            status="LOCAL_BINDING_CONFIRMED", semantic_coverage_gaps=remaining
        )
        return remaining, result, probes
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        # Never grant credit for a partial probe.
        result.update(status="UNRESOLVED", reason=str(exc)[:160])
        return raw, result, probes
