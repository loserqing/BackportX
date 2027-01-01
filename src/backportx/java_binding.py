"""Resolve the actual calls in the upstream and maintenance JUnit fixtures."""

import json

from . import precision
from .api_binding import canonical, only
from .lineage import arguments, bound_key, formals, index_methods
from .model import Snapshot, changed, name, parts, require, txt, walk
from .toolchain import call_bindings
from .verify import command, compiler_for, jdk, load, select_release, settings


def compile_calls(folder, production, fixtures, cfg, release):
    require(
        not production.keys() & fixtures.keys(), "test path collides with production"
    )
    tree = Snapshot({**production, **fixtures})
    result = call_bindings(
        folder,
        tree,
        release,
        cfg["classpath"],
        command,
        jdk() / "java",
        compiler_for(jdk(), cfg, release),
    )
    require(result["status"] == "OK", "javac could not resolve the test fixture")
    return tree, result


def invocations(method):
    return (n for n in walk(method.body) if n.type == "method_invocation")


def uses(tree, bindings, key, fixtures):
    for test in tree.members.values():
        if test.path not in fixtures or not test.body or test.kind != "method":
            continue
        if not precision.is_test(test):
            continue
        for call in invocations(test):
            if bound_key(bindings["calls"], test, call) == key:
                yield test, call


def asserted_error(test, call, bindings):
    # Include only an assertion expression enclosing this precise call site.
    expr = call
    while expr.parent and expr.type not in ("expression_statement", "block"):
        expr = expr.parent
    for n in walk(expr):
        if n.type != "method_invocation":
            continue
        signature = (
            bindings["calls"]
            .get(f"{test.path}:{n.start_byte}:{n.end_byte}", {})
            .get("signature", "")
        )
        method = name(n)
        if (
            signature.startswith("org.assertj.core.api.")
            and method.startswith("assertThat")
            and method.endswith("Exception")
            and not arguments(n)
        ):
            yield method.removeprefix("assertThat")
        if signature.startswith(
            "org.junit.jupiter.api.Assertions#assertThrows"
        ) and arguments(n):
            arg = arguments(n)[0]
            if arg.type == "class_literal":
                yield parts(arg).removesuffix(".class")


def setup(tree, binding, entry, getter):
    """A keyed property needs a distinct writer sharing the getter's constant key."""
    reads = {
        parts(arguments(n)[0]) for n in invocations(getter) if len(arguments(n)) == 1
    }
    choices = []
    for n in invocations(entry):
        args = arguments(n)
        if (
            len(args) != 2
            or parts(args[0]) not in reads
            or parts(args[1]) not in formals(entry)
        ):
            continue
        writer = tree.members.get(bound_key(binding["calls"], entry, n))
        key = tree.members.get(entry.owner + "#" + parts(args[0]))
        if not (
            writer
            and writer.owner == entry.owner
            and "public" in writer.flags
            and "static" not in writer.flags
            and key
            and {"static", "final"} <= key.flags
        ):
            continue
        keys = [
            v.child_by_field_name("value")
            for v in key.node.named_children
            if v.type == "variable_declarator"
        ]
        if len(keys) == 1 and keys[0] and keys[0].type == "string_literal":
            choices.append(
                {"method": name(writer.node), "prefix": [json.loads(txt(keys[0]))]}
            )
    return only(choices, "independently supported state initializer")


def discover(sources, proposal, folder, paths):
    pre, post, old = (Snapshot(sources[k]) for k in ("before", "after", "target"))
    requested = canonical(proposal["operation"].split(".")[-1])
    key = only(
        (
            k
            for k, op in changed(pre, post).items()
            if op == "modified"
            and k in old.members
            and post.members[k].kind == "method"
            and canonical(name(post.members[k].node)) == requested
        ),
        "changed Java API",
    )
    entry = post.members[key]
    fn = name(entry.node)
    owner = entry.owner
    static = "static" in entry.flags
    require(
        "$" not in owner
        and all(
            "public" in s.members[key].flags
            and ("static" in s.members[key].flags) == static
            and list(formals(s.members[key]).items()) == list(formals(entry).items())
            and parts(s.members[key].node.child_by_field_name("type"))
            == parts(entry.node.child_by_field_name("type"))
            for s in (pre, post, old)
        ),
        "unstable Java entry or signature",
    )
    for snapshot in (pre, post, old):
        methods = index_methods(snapshot)[owner, fn]
        require(
            all(
                m.node.child_by_field_name("parameters").named_child_count
                == len(formals(m))
                for m in methods
            )
            and sum(len(formals(m)) == len(formals(entry)) for m in methods) == 1,
            "unsupported or ambiguous Java overload",
        )
    env = paths["environment"]
    cfg = settings(load(env), env.resolve().parent)
    release = select_release(cfg, old)
    versions = {}
    for source, suite in (("after", "focus"), ("target", "legacy")):
        tree, bindings = compile_calls(
            folder / source, sources[source], sources[suite], cfg, release
        )
        hits = list(uses(tree, bindings, key, sources[suite]))
        require(hits, "no compiler-resolved test for " + key + " in " + suite)
        versions[suite] = (tree, bindings, hits)
    tree, focus, hits = versions["focus"]
    changed_tests = precision.plan(cfg["control"], cfg["focus"]).get("targets", {})
    require(
        any(test.key in changed_tests for test, _ in hits),
        "no changed test calls the selected Java API",
    )
    target, legacy, history = versions["legacy"]
    descriptor = focus["methods"][key]
    require(descriptor == legacy["methods"][key], "JVM signature changed")
    rules = proposal["obligations"]
    fields = set(rules[0]["inputs"])
    if "initial" in fields and "initial" not in formals(entry):
        fields.remove("initial")
    args = list(formals(entry))
    if (
        len(args) == 1
        and fn.startswith("set")
        and fields == {"value"}
        and canonical(args[0]) == canonical(fn[3:])
    ):
        args = list(fields)
    require(set(args) == fields, "ambiguous Java parameter names")
    supported = {"String": "string", "int": "integer", "boolean": "boolean"}
    types = {}
    for field, typ in zip(args, formals(entry).values(), strict=True):
        kinds = {rule["inputs"][field]["type"] for rule in rules}
        require(
            typ in supported
            and kinds
            <= ({supported[typ], "null"} if typ == "String" else {supported[typ]}),
            "unsupported Java parameter type",
        )
        if "null" in kinds:
            types[field] = "string"
    spec = {"call": owner + "." + fn if static else fn, "args": args}
    if types:
        spec["null_types"] = types
    if not static:
        spec["factory"] = owner
    if descriptor.endswith(")V"):
        spec["void"] = True
    cases = [c for rule in rules for c in rule["cases"]]
    errors = {c["expect"]["raises"] for c in cases if "raises" in c["expect"]}
    if errors:
        from_java = {err for test, n in hits for err in asserted_error(test, n, focus)}
        spec["exceptions"] = {}
        for alias in sorted(errors):
            err = only(
                (
                    e
                    for e in from_java
                    if canonical(e.split(".")[-1].removesuffix("Exception"))
                    == canonical(alias)
                ),
                "asserted exception class",
            )
            require(
                err
                in (
                    "IllegalArgumentException",
                    "IllegalStateException",
                    "NullPointerException",
                    "IndexOutOfBoundsException",
                    "UnsupportedOperationException",
                ),
                "unresolved exception package",
            )
            spec["exceptions"][alias] = "java.lang." + err
    states = {k for c in cases for k in c["expect"].get("state", {})}
    if states:
        spec["state"] = {}
        for field in sorted(states):
            getter = only(
                (
                    m
                    for m in target.members.values()
                    if m.owner == owner
                    and m.kind == "method"
                    and not formals(m)
                    and "public" in m.flags
                    and "static" not in m.flags
                    and canonical(name(m.node)) == ("get" + canonical(field))
                    and any(
                        bound_key(legacy["calls"], test, n) == m.key
                        and parts(n.child_by_field_name("object"))
                        == parts(call.child_by_field_name("object"))
                        for test, call in history
                        for n in invocations(test)
                    )
                ),
                "tested Java getter",
            )
            spec["state"][field] = name(getter.node)
    if "initial" in rules[0]["inputs"] and "initial" not in args:
        require(len(states) == 1, "initial receiver needs one observed property")
        spec["setup"] = {"initial": setup(target, legacy, target.members[key], getter)}
    proof = {
        "engine": "tree-sitter-java+javac",
        "entry": key,
        "descriptor": descriptor,
        "focus": sorted({test.key for test, _ in hits}),
        "legacy": sorted({test.key for test, _ in history}),
    }
    return spec, proof
