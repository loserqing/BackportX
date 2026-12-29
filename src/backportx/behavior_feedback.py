"""Categorical differences from local observations. Never send test identifiers or text."""

import re
from collections import Counter
from .verify import load
from .precision import resolve


def category(err):
    # Parse locally. All values crossing the feedback boundary come from fixed enums.
    if not err:
        return "none"
    text = str(err.get("message", ""))[:1024]
    pair = re.search(
        r"expected\s*:?\s*<?(true|false|-?\d+)[Ll]?>?\s*[,;]?\s*but (?:was|got)\s*:?\s*<?(true|false|-?\d+)[Ll]?>?",
        text,
        re.I,
    )
    if pair:
        expected, actual = map(str.lower, pair.groups())
        if {expected, actual} == {"true", "false"}:
            return "unexpected_" + actual
        if all(v.lstrip("-").isdigit() for v in (actual, expected)):
            return (
                "above_expected"
                if int(actual) > int(expected)
                else "below_expected"
                if int(actual) < int(expected)
                else "numeric_mismatch"
            )
    kind = str(err.get("type", "")).split(".")[-1]
    if kind in {
        "NullPointerException",
        "UnsupportedOperationException",
        "IllegalStateException",
        "IllegalArgumentException",
        "ClassCastException",
        "IndexOutOfBoundsException",
        "IOException",
    }:
        return kind
    return "assertion" if "Assert" in kind else "other"


def details(verifier, stage):
    plan = verifier.target_tests or {}
    groups = Counter()
    directions = {}
    for label in ("legacy", "control", "focus"):

        def entries(path):
            file = path / (label + ".json")
            errors = path / (label + "-errors.json")
            return (
                load(file) if file.is_file() else {},
                load(errors) if errors.is_file() else {},
            )

        old, oe = entries(verifier.baseline)
        new, ne = entries(stage / "candidate")
        for k in sorted(old.keys() & new.keys()):
            if old[k] == new[k] == "PASS":
                continue
            if old[k] not in ("PASS", "FAIL", "ERROR", "SKIP") or new[k] not in (
                "PASS",
                "FAIL",
                "ERROR",
                "SKIP",
            ):
                continue
            key = resolve(plan.get("methods", {}), k)
            role = "target" if key in plan.get("targets", {}) else "other"
            prior, actual = category(oe.get(k)), category(ne.get(k))
            groups[label, role, old[k], new[k], prior, actual] += 1
            if role == "target":
                directions.setdefault(k, {})[label] = (old[k], new[k])
    opposite = sum(
        row.get("focus") in (("FAIL", "PASS"), ("ERROR", "PASS"))
        and any(
            row.get(t) in (("PASS", "FAIL"), ("PASS", "ERROR"))
            for t in ("control", "legacy")
        )
        for row in directions.values()
    )
    return dict(
        transitions=[
            dict(
                suite=t,
                role=r,
                before=a,
                after=b,
                prior_category=c,
                now_category=d,
                count=n,
            )
            for (t, r, a, b, c, d), n in groups.most_common(18)
        ],
        opposing_outcomes=opposite,
        interpretation="Opposing outcomes flag possible incompatible expectations. Reconcile only with a production distinction. Do not infer new requirements from unrelated failures. Stop if no supported change exists.",
    )


def rejection(code):
    return {
        "duplicate": "The edit repeats an existing implementation. Reassess the behavioral difference. Return stop if no distinct supported edit exists.",
        "invalid_scope": "Submit only the permitted method IDs.",
        "unsupported_identifiers_or_calls": "Keep each edit within the corresponding production bodies' calls and token vocabulary.",
        "legacy_effect_changed": "Restore protected legacy behavior in its original order.",
        "compilation_or_missing_dependency": "Use production symbol reads to check earlier API availability.",
        "no_change": "The edit must transfer an observable change.",
    }.get(
        code,
        "Check the body boundaries, identifiers and legacy obligations before retrying.",
    )
