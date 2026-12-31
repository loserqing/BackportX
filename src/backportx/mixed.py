"""Freeze inherited Java behavior separately from genuinely new declarations."""

from .model import changed, digest, tokens


def slot(key, desc):
    return key.partition("(")[0] + desc


def plan(contract, pre, post, target, old, upstream):
    """No candidate or test results participate in choosing the obligations."""
    inherited = {}
    declarations = dict(contract["expected"])
    unresolved = {}
    state = {}
    for key in contract["existing"]:
        member = pre.members[key]
        if member.kind != "method":
            # An unported memory-model or state change needs its own proof.
            state[key] = dict(
                kind=member.kind,
                before=sorted(member.flags),
                after=sorted(post.members[key].flags) if key in post.members else None,
            )
    for key, op in changed(pre, post).items():
        m = post.members.get(key)
        if (
            op != "added"
            or not m.body
            or m.owner not in pre.classes
            or (
                not m.flags.intersection({"public", "protected"})
                and key not in declarations
            )
        ):
            continue
        if m.node.type != "method_declaration":
            continue
        # Overrides on pre-existing internal types can affect a public return value.
        desc = upstream.get("methods", {}).get(key)
        if not desc:
            unresolved[key] = "MISSING_DESCRIPTOR"
            continue
        signature = slot(key, desc)
        origins = old.get("inherited", {}).get(signature, [])
        if (
            key in target.members
            or len(origins) != 1
            or origins != upstream.get("overrides", {}).get(signature)
        ):
            unresolved[key] = "NO_UNIQUE_INHERITED_IMPLEMENTATION"
            continue
        inherited[key] = dict(origin=origins[0], descriptor=desc)
        declarations[key] = digest(list(tokens(m.node)))
    for key in declarations.keys() - inherited.keys():
        unresolved.setdefault(key, "NO_INHERITED_BASELINE")
    return dict(
        inherited=inherited,
        declarations=declarations,
        unresolved=unresolved,
        state=state,
    )


def check(contract, bound, compiled, target, candidate):
    plan = contract["mixed"]
    verified = {}
    for key, row in plan["inherited"].items():
        desc = row["descriptor"]
        if bound.get(key) == desc and compiled.get("overrides", {}).get(
            slot(key, desc)
        ) == [row["origin"]]:
            verified[key] = desc
    state = {}
    for key, change in plan["state"].items():
        a, b = target.members.get(key), candidate.members.get(key)
        state[key] = dict(
            change,
            status="RETAINED_UNPROVEN"
            if a and b and tuple(tokens(a.node)) == tuple(tokens(b.node))
            else "STATE_PROOF_REQUIRED",
        )
    return dict(verified=verified, unresolved=plan["unresolved"], state=state)


def methods_bound(contract, proof):
    plan = contract.get("mixed", {})
    required = plan.get("inherited", {})
    return bool(
        contract.get("kind") == "MIXED"
        and contract.get("existing")
        and contract.get("expected")
        and not plan.get("unresolved")
        and set(contract["expected"]) <= required.keys()
        and required.keys() == plan.get("declarations", {}).keys()
        and all(plan["declarations"][k] == v for k, v in contract["expected"].items())
        and proof
        and not proof.get("unresolved")
        and proof.get("verified") == {k: v["descriptor"] for k, v in required.items()}
    )


def obligations(contract):
    """State deltas have a separate unconditional veto, never a JaCoCo method."""
    plan = contract.get("mixed", {})
    methods = set(contract.get("existing", [])) - plan.get("state", {}).keys()
    return sorted(methods | plan.get("inherited", {}).keys())
