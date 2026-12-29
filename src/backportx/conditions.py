"""Production-only source evidence. Syntactic correspondence never proves behavior."""

from collections import Counter
import re
from .model import (
    COMMENT,
    TYPES,
    changed,
    digest,
    line,
    name,
    parts,
    tokens,
    txt,
    walk,
    require,
)
from .domains import parameters
from .projection import children, guard
from .verify import load, save

CATEGORIES = ("parameter", "exception", "return", "default")
LIMITS = {
    "for_statement",
    "enhanced_for_statement",
    "while_statement",
    "do_statement",
    "switch_expression",
    "synchronized_statement",
    "try_with_resources_statement",
    "finally_clause",
}
SKIP = TYPES | {"lambda_expression", "class_body", "anonymous_class_body"}
LITERALS = {
    "null_literal",
    "true",
    "false",
    "string_literal",
    "character_literal",
    "decimal_integer_literal",
    "hex_integer_literal",
    "decimal_floating_point_literal",
}


def canonical(n):
    return " ".join(tokens(n)) if n else ""


def forms(value, parameters):
    """Secondary source similarities only. Never use to clear a finding."""
    if not value:
        return {}
    param_order = list(parameters)

    def sequence(n, mode):
        if n.type in COMMENT:
            return
        if (
            n.type == "identifier"
            and mode == "positional"
            and txt(n) in parameters
            and n.parent.type == "argument_list"
        ):
            yield ("parameter", param_order.index(txt(n)), parameters[txt(n)])
        elif n.type == "string_literal":
            yield txt(n)
        elif n.child_count:
            for c in n.children:
                yield from sequence(c, mode)
        else:
            yield txt(n)

    exact = list(sequence(value, "exact"))
    by_position = list(sequence(value, "positional"))
    merged = []

    def plain(x):
        return isinstance(x, str) and re.fullmatch(r'"[^"\\]*"', x)

    for x in exact:
        if len(merged) >= 2 and merged[-1] == "+" and plain(merged[-2]) and plain(x):
            merged[-2:] = [merged[-2][:-1] + x[1:]]
        else:
            merged.append(x)
    result = {}
    if by_position != exact:
        result["ARGUMENT_POSITION"] = digest(by_position)
    if any(plain(x) for x in exact):
        result["LITERAL_TEXT"] = digest(merged)
    return result


def call_binding(member, node, bindings):
    key = f"{member.path}:{node.start_byte}:{node.end_byte}"
    return bindings.get("calls", {}).get(key, {}).get("signature")


def exit_kind(statement):
    branch = statement.child_by_field_name("consequence")
    if branch.type == "block":
        branch = children(branch)[0]
    return branch.type


def inspect(m, bindings=None, constants=None):
    """Record lexical conditions in evaluation order, including negative fallthrough."""
    bindings = bindings or {}
    constants = constants or {}
    args = parameters(m) if m.node.child_by_field_name("parameters") else {}
    facts = []
    gaps = set()
    aliases = {}
    local_errors = {}
    cause_links = {}

    def refs(n):
        found = set()
        for node in walk(n):
            if (
                node.type != "identifier"
                or node.parent.type in ("field_access", "method_invocation")
                and node != node.parent.child_by_field_name("object")
            ):
                continue
            key = txt(node)
            if key in args:
                found.add(key)
            if key in aliases:
                found.update(aliases[key])
        return sorted(found)

    # Preserve source checks as cues only. A catch/default value need not be
    # a caller precondition. Never emit it as executable input by itself.
    fallback_paths = set()

    def fallback(condition, negated):
        test = condition
        while test.type == "parenthesized_expression":
            test = children(test)[0]
        if (
            test.type == "unary_expression"
            and txt(test.child_by_field_name("operator")) == "!"
        ):
            return fallback(test.child_by_field_name("operand"), not negated)
        if test.type == "method_invocation" and name(test) in ("isEmpty", "isBlank"):
            return not negated
        if test.type != "binary_expression":
            return False
        op = txt(test.child_by_field_name("operator"))
        if op != ("!=" if negated else "=="):
            return False
        return any(
            parts(test.child_by_field_name(k)) in {"null", "0", '""'}
            for k in ("left", "right")
        )

    def record(node, category, kind, value, when=(), **extra):
        facts.append(
            dict(
                category=category,
                kind=kind,
                value=value,
                when=list(when),
                line=line(node),
                **extra,
            )
        )

    def terminal(n, when, catch):
        value = next(iter(children(n)), None)
        if n.type == "throw_statement":
            if (
                value.type == "identifier"
                and txt(value) in local_errors
                and n.parent == m.body
            ):
                created = local_errors[txt(value)]
                record(
                    n,
                    "exception",
                    "throw_local",
                    canonical(created),
                    when,
                    exception=parts(created.child_by_field_name("type")),
                    cause=cause_links.get(txt(value)),
                    binding=call_binding(m, created, bindings),
                )
                return
            ctor = value.type == "object_creation_expression"
            typ = (
                parts(value.child_by_field_name("type"))
                if ctor
                else catch.get(txt(value))
            )
            args_node = value.child_by_field_name("arguments") if ctor else None
            cause = bool(
                args_node and any(txt(x) in catch for x in children(args_node))
            )
            record(
                n,
                "exception",
                "wrap"
                if cause
                else "throw"
                if ctor
                else "rethrow"
                if typ
                else "throw_expression",
                canonical(value),
                when,
                exception=typ,
                forms=forms(value, args),
                binding=call_binding(m, value, bindings),
            )
            return
        if value and value.type == "ternary_expression":
            cond = value.child_by_field_name("condition")
            if refs(cond):
                record(
                    cond,
                    "parameter",
                    "conditional",
                    canonical(cond),
                    when,
                    inputs=refs(cond),
                )
            for label, sign in (("consequence", ""), ("alternative", "!")):
                branch = value.child_by_field_name(label)
                path = when + (sign + "(" + canonical(cond) + ")",)
                returned(branch, path)
                if branch.type in LITERALS or fallback(cond, bool(sign)):
                    record(
                        branch, "default", "conditional_arm", canonical(branch), path
                    )
            return
        returned(value, when, n)
        if value and (
            (not when and value.type in LITERALS)
            or (
                when
                and (
                    when[-1].startswith("catch ")
                    or when[-1] == "switch default"
                    or when in fallback_paths
                    or value.type in LITERALS
                    and when[-1].startswith("!")
                )
            )
        ):
            record(
                n,
                "default",
                "conditional_return" if when else "constant_return",
                canonical(value),
                when,
            )

    def returned(value, when, statement=None):
        kind = value.type if value else "void"
        if value and value.type == "identifier" and txt(value) in args:
            kind = "argument"
        record(
            value or statement,
            "return",
            kind,
            canonical(value),
            when,
            binding=call_binding(m, value, bindings) if value else None,
            forms=forms(value, args),
        )
        if value:
            for reference in walk(value):
                if reference.type != "identifier" or txt(reference) not in constants:
                    continue
                label = txt(reference)
                parent = reference.parent
                if (
                    label in args
                    or label in aliases
                    or parent.type
                    not in ("return_statement", "argument_list", "ternary_expression")
                ):
                    continue
                record(
                    reference,
                    "default",
                    "constant_reference",
                    label,
                    when,
                    initializer=constants[label],
                )
        if value and kind in ("method_invocation", "object_creation_expression"):
            supplied = children(value.child_by_field_name("arguments"))
            if any(a.type in LITERALS for a in supplied):
                record(value, "default", "delegated_literal", canonical(value), when)

    def visit(node, when, catch):
        t = node.type
        if t in SKIP:
            gaps.add(t)
            return
        if t in ("switch_block_statement_group", "switch_rule"):
            label = next((n for n in children(node) if n.type == "switch_label"), None)
            if label:
                when = when + ("switch " + canonical(label),)
                if parts(label) == "default":
                    record(label, "default", "switch_fallback", canonical(node), when)
        if t in LIMITS:
            gaps.add(t)
            when = when + ("inside " + t,)
        if t in ("block", "constructor_body"):
            for stmt in children(node):
                visit(stmt, when, catch)
                if guard(stmt):
                    when = when + (
                        "!" + canonical(stmt.child_by_field_name("condition")),
                    )
            return
        if t == "if_statement":
            condition = node.child_by_field_name("condition")
            expr = canonical(condition)
            for negate, sign in ((False, ""), (True, "!")):
                if fallback(condition, negate):
                    fallback_paths.add(when + (sign + expr,))
            deps = refs(condition)
            if deps:
                record(
                    node,
                    "parameter",
                    "guard" if guard(node) else "branch",
                    expr,
                    when,
                    inputs=deps,
                    terminal=exit_kind(node) if guard(node) else None,
                )
            visit(node.child_by_field_name("consequence"), when + (expr,), catch)
            other = node.child_by_field_name("alternative")
            if other:
                visit(other, when + ("!" + expr,), catch)
            return
        if t == "catch_clause":
            param = next(
                p for p in children(node) if p.type == "catch_formal_parameter"
            )
            typ = next(p for p in children(param) if p.type == "catch_type")
            record(node, "exception", "catch", canonical(typ), when)
            visit(
                node.child_by_field_name("body"),
                when + ("catch " + canonical(typ),),
                dict(catch, **{name(param): canonical(typ)}),
            )
            return
        if t in ("return_statement", "throw_statement"):
            value = next(iter(children(node)), None)
            if (
                value
                and value.type == "method_invocation"
                and name(value) == "requireNonNull"
            ):
                visit(value, when, catch)
            terminal(node, when, catch)
            return
        if t == "variable_declarator":
            value = node.child_by_field_name("value")
            if value and node.parent.parent == m.body:
                aliases[name(node)] = refs(value)
                if value.type == "object_creation_expression":
                    local_errors[name(node)] = value
        if t in ("assignment_expression", "update_expression"):
            target = node.child_by_field_name("left") or children(node)[0]
            if txt(target) in aliases or txt(target) in args:
                gaps.add("reassigned_input")
                aliases.pop(txt(target), None)
                local_errors.pop(txt(target), None)
            if t == "assignment_expression" and when:
                value = node.child_by_field_name("right")
                if value.type in LITERALS:
                    record(
                        node, "default", "conditional_assignment", canonical(node), when
                    )
        if (
            t == "method_invocation"
            and name(node) == "initCause"
            and node.parent.parent == m.body
        ):
            owner = txt(node.child_by_field_name("object"))
            if owner in local_errors:
                cause_links[owner] = canonical(node.child_by_field_name("arguments"))
        if t == "method_invocation" and name(node) == "requireNonNull":
            binding = call_binding(m, node, bindings)
            values = children(node.child_by_field_name("arguments"))
            if values and (
                re.match(
                    r"java\.util\.Objects#(?:<[^>]+>)?requireNonNull\(", binding or ""
                )
                or (
                    not binding
                    and parts(node.child_by_field_name("object"))
                    in {"Objects", "java.util.Objects"}
                )
            ):
                deps = refs(values[0])
                if deps:
                    record(
                        node,
                        "parameter",
                        "nonnull",
                        canonical(values[0]),
                        when,
                        inputs=deps,
                        binding=binding,
                    )
                    record(
                        node,
                        "exception",
                        "nonnull_check",
                        canonical(node),
                        when,
                        exception="NullPointerException",
                        binding=binding,
                    )
        for child in children(node):
            visit(child, when, catch)

    for node in children(m.node):
        if node.type == "modifiers":
            for a in children(node):
                if a.type in ("annotation", "marker_annotation"):
                    if parts(a.child_by_field_name("name")).split(".")[-1] in {
                        "Nullable",
                        "NonNull",
                        "NotNull",
                        "CheckForNull",
                    }:
                        record(a, "return", "method_annotation", canonical(a))
        if node.type == "formal_parameters":
            for arg in children(node):
                for mod in children(arg):
                    if mod.type == "modifiers":
                        for annotation in children(mod):
                            if annotation.type in ("annotation", "marker_annotation"):
                                record(
                                    annotation,
                                    "parameter",
                                    "annotation",
                                    canonical(annotation),
                                    inputs=[name(arg)] if name(arg) else [],
                                )
        if node.type == "throws":
            for typ in children(node):
                record(typ, "exception", "declared", canonical(typ))
    if m.body:
        visit(m.body, (), {})
    else:
        gaps.add("no_body")
    return dict(
        location=m.location(),
        parameters=args,
        returns=parts(m.node.child_by_field_name("type")),
        facts=facts,
        limits=sorted(gaps),
    )


def index(snapshot, keys, bindings=None):
    constants = {}
    for field in snapshot.members.values():
        if field.kind != "field" or not {"static", "final"} <= field.flags:
            continue
        for decl in children(field.node):
            value = decl.child_by_field_name("value")
            if decl.type == "variable_declarator" and value and value.type in LITERALS:
                constants.setdefault(field.owner, {})[name(decl)] = canonical(value)
    return {
        k: inspect(
            snapshot.members[k], bindings, constants.get(snapshot.members[k].owner)
        )
        for k in sorted(keys)
        if k in snapshot.members and snapshot.members[k].kind == "method"
    }


def freeze(pre, post, old, before_bindings, after_bindings):
    keys = {
        k
        for k in changed(pre, post)
        if any(
            k in src.members and src.members[k].kind == "method" for src in (pre, post)
        )
    }
    return dict(
        upstream_before=index(pre, keys),
        upstream_after=index(post, keys, after_bindings),
        legacy=index(old, keys, before_bindings),
        sources=[s.id for s in (pre, post, old)],
        members=sorted(keys),
    )


def identities(row):
    # Compare lexical facts separately from compiler resolution and source location.
    return [
        digest({k: v for k, v in x.items() if k not in ("binding", "line", "forms")})
        for x in row.get("facts", [])
    ]


def assess(frozen, base, candidate, bindings, legacy_bindings):
    keys = set(frozen["members"]) | {
        k
        for k in changed(base, candidate)
        if any(
            k in s.members and s.members[k].kind == "method" for s in (base, candidate)
        )
    }
    actual = index(candidate, keys, bindings)
    legacy = {
        **index(base, keys - set(frozen["members"]), legacy_bindings),
        **frozen["legacy"],
    }
    counts = Counter()
    findings = []
    for key in sorted(keys):
        before, after, old, now = [
            group.get(key, {})
            for group in (
                frozen["upstream_before"],
                frozen["upstream_after"],
                legacy,
                actual,
            )
        ]
        for row in (before, after, old, now):
            counts.update(x["category"] for x in row.get("facts", []))
        if key not in frozen["members"]:
            continue
        a, b, t, c = [Counter(identities(row)) for row in (before, after, old, now)]

        # Preserve the relative order of stable checks, including two
        # different exceptions from adjacent validation calls.
        def ordered(row):
            return [
                h
                for h, f in zip(identities(row), row.get("facts", []))
                if f["category"] == "exception" and f["kind"] != "declared"
            ]

        previous, desired, local, repaired = map(ordered, (before, after, old, now))
        if previous == desired and local and Counter(local) <= Counter(repaired):
            rest = iter(repaired)
            if not all(identity in rest for identity in local):
                findings.append(
                    dict(
                        member=key,
                        origin="legacy",
                        reason="EXCEPTION_ORDER_CHANGED",
                        fact=dict(
                            category="exception",
                            kind="order",
                            value="legacy validation sequence",
                        ),
                    )
                )
        for origin, source, missing in (
            ("upstream_delta", after, (b - a) - c),
            ("legacy", old, (t - (a - b)) - c),
        ):
            for item, identity in zip(source.get("facts", []), identities(source)):
                if missing[identity] > 0:
                    # Distinguish missing outcomes from changed reachability.
                    peers = [
                        x
                        for x in now.get("facts", [])
                        if (x["category"], x["kind"], x["value"])
                        == (item["category"], item["kind"], item["value"])
                    ]
                    reason = (
                        "CONTEXT_CHANGED"
                        if any(x["when"] != item["when"] for x in peers)
                        else "UNMATCHED"
                    )
                    hints = []
                    for label, stamp in item.get("forms", {}).items():
                        if any(
                            x["category"] == item["category"]
                            and x["kind"] == item["kind"]
                            and x["value"] != item["value"]
                            and x.get("forms", {}).get(label) == stamp
                            for x in now.get("facts", [])
                        ):
                            hints.append(label)
                    findings.append(
                        dict(
                            member=key,
                            origin=origin,
                            fact=item,
                            reason=reason,
                            similarity=hints,
                        )
                    )
                    missing[identity] -= 1
    return dict(
        frozen=digest(frozen),
        candidate=candidate.id,
        legacy=legacy,
        actual=actual,
        unmatched=findings,
        counts={k: counts[k] for k in CATEGORIES},
        status="REVIEW" if findings else "NO_UNMATCHED_FACTS",
    )


def check(v, base, candidate, report):
    frozen = v.condition_plan
    require(
        digest(frozen) == v.condition_stamp
        and digest(load(v.baseline.parent / "conditions-frozen.json"))
        == v.condition_stamp,
        "condition plan drift",
    )
    path = v.root / "candidate-javac/bindings.json"
    bindings = load(path) if path.is_file() else {}
    data = assess(frozen, base, candidate, bindings, v.legacy_bindings)
    save(v.root / "conditions.json", data)
    report["conditions"] = dict(
        status=data["status"],
        counts=data["counts"],
        unmatched=len(data["unmatched"]),
        frozen=data["frozen"],
    )
    if data["unmatched"] and report["accepted"]:
        report.update(status="CONDITION_REVIEW", accepted=False)
