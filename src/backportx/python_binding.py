"""Static Python bindings. No imports from the project and no execution of decorators."""

import ast
import symtable
from pathlib import Path

from .api_binding import canonical, only
from .model import require


def module(path):
    return ".".join(Path(path).with_suffix("").parts).removesuffix(".__init__")


def functions(tree):
    return [n for n in tree.body if isinstance(n, ast.FunctionDef)]


def imports(tree):
    result = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            require(all(a.name != "*" for a in node.names), "ambiguous wildcard import")
            for alias in node.names:
                key = alias.asname or alias.name
                require(key not in result, "ambiguous import alias")
                result[key] = None if node.level else f"{node.module}.{alias.name}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                key = alias.asname or alias.name.split(".")[0]
                require(key not in result, "ambiguous import alias")
                result[key] = alias.name if alias.asname else key
    return result


def calls(tree, fn):
    aliases = imports(tree)
    # The interpreter resolves scopes. Ignore calls in decorators, defaults and nested scopes.
    scopes = symtable.symtable(ast.unparse(tree), "<snapshot>", "exec")
    local = symtable.symtable(ast.unparse(fn), "<function>", "exec").get_children()[-1]
    body = ast.Module(body=fn.body, type_ignores=[])
    if any(
        isinstance(
            n,
            (
                ast.Lambda,
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.ClassDef,
                ast.comprehension,
            ),
        )
        for n in ast.walk(body)
    ):
        return
    for node in ast.walk(body):
        if not isinstance(node, ast.Call) or not isinstance(
            node.func, (ast.Name, ast.Attribute)
        ):
            continue
        head, sep, tail = ast.unparse(node.func).partition(".")
        if (
            aliases.get(head)
            and local.lookup(head).is_global()
            and not scopes.lookup(head).is_assigned()
        ):
            yield aliases[head] + sep + tail, node.lineno


def witness(tests, sources, target, control=None):
    """Allow direct use or one statically imported public wrapper."""
    for path, text in tests.items():
        if not (Path(path).name.startswith("test_") or path.endswith("_test.py")):
            continue
        tree = ast.parse(text)
        unchanged = set()
        if control and path in control:
            unchanged = {
                ast.dump(n)
                for n in ast.walk(ast.parse(control[path]))
                if isinstance(n, ast.FunctionDef)
            }
        candidates = functions(tree) + [
            fn
            for cls in tree.body
            if isinstance(cls, ast.ClassDef)
            for fn in functions(cls)
        ]
        for test in candidates:
            if not test.name.startswith("test") or ast.dump(test) in unchanged:
                continue
            for symbol, line in calls(tree, test):
                route = [
                    {"test": path, "function": test.name, "line": line, "call": symbol}
                ]
                if symbol == target:
                    return route
                owner, _, name = symbol.rpartition(".")
                wrapper = owner.replace(".", "/") + ".py"
                if wrapper not in sources:
                    continue
                src = ast.parse(sources[wrapper])
                for fn in functions(src):
                    if fn.name == name:
                        for called, site in calls(src, fn):
                            if called == target:
                                return route + [
                                    {"wrapper": wrapper, "line": site, "call": target}
                                ]
    raise ValueError("no statically traceable test call for " + target)


def discover(sources, proposal, folder, paths):
    import griffe

    before, after, old = (sources[k] for k in ("before", "after", "target"))
    requested = canonical(proposal["operation"].split(".")[-1])
    changed = []
    for path in sorted(before.keys() & after.keys() & old.keys()):
        if before[path] == after[path]:
            continue
        defs = [
            [
                n
                for n in functions(ast.parse(tree[path]))
                if canonical(n.name) == requested
            ]
            for tree in (before, after, old)
        ]
        if not any(defs):
            continue
        a, b, c = (only(group, "public Python definition") for group in defs)
        require(
            a.name == b.name == c.name and not b.name.startswith("_"),
            "unstable or private Python API",
        )
        if ast.dump(a) != ast.dump(b):
            changed.append((path, b.name))
    path, name = only(changed, "changed Python API")
    qualified = module(path) + "." + name
    signatures = []
    for tree in (before, after, old):
        mod = griffe.visit(module(path), filepath=Path(path), code=tree[path])
        fn = mod.functions.get(name)
        require(
            fn
            and fn.is_public
            and "async" not in fn.labels
            and not mod.overloads.get(name),
            "unsupported Python visibility, overload or async entry",
        )
        require(
            all(
                p.kind
                in (
                    griffe.ParameterKind.positional_only,
                    griffe.ParameterKind.positional_or_keyword,
                )
                for p in fn.parameters
            ),
            "variable or keyword-only parameters need review",
        )
        signatures.append([p.name for p in fn.parameters])
    args = signatures[0]
    require(
        all(x == args for x in signatures)
        and set(args) == proposal["obligations"][0]["inputs"].keys(),
        "Python argument names or order changed",
    )
    evidence = {
        "engine": "griffe+ast",
        "entry": qualified,
        "parameters": args,
        "focus": witness(sources["focus"], after, qualified, sources["control"]),
        "legacy": witness(sources["legacy"], old, qualified),
    }
    return {"call": qualified, "args": args}, evidence
