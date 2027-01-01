"""Validate an inert proposal. Never import or run a proposed operation."""

import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
SCHEMA = json.loads((HERE / "contract.schema.json").read_bytes())
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA)
ORACLE = {
    "repair": "upstream.after",
    "addition": "upstream.after",
    "preserve": "target.before",
}


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate JSON key")
    return obj


def number(value):
    if not value.lstrip("-").isdigit() or abs(int(value)) > 2**53 - 1:
        raise ValueError("draft 1 accepts only portable JSON integers")
    return int(value)


def load(raw):
    if len(raw) > 262144:
        raise ValueError("contract exceeds 256 KiB")
    data = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=unique,
        parse_int=number,
        parse_float=number,
        parse_constant=number,
    )
    VALIDATOR.validate(data)
    seen = set()
    stimuli = set()
    for clause in data["clauses"]:
        if clause["id"] in seen:
            raise ValueError("duplicate clause id")
        seen.add(clause["id"])
        inputs = clause["inputs"]
        # Use JSON Schema for dependent case shape as well as individual bounds.
        domain = Draft202012Validator(
            {
                "type": "object",
                "properties": inputs,
                "required": list(inputs),
                "additionalProperties": False,
            }
        )
        fields = clause["cases"][0]["expect"].get("state", {}).keys()
        for case in clause["cases"]:
            if case["expect"].get("state", {}).keys() != fields:
                raise ValueError("inconsistent state projection within clause")
            domain.validate(case["given"])
            key = json.dumps(case["given"], sort_keys=True)
            if key in stimuli:
                raise ValueError(
                    "repeated stimulus, review conflicting or redundant clauses"
                )
            stimuli.add(key)
        ids = [c["id"] for c in clause["cases"]]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate case id within clause")
    return data


def plan(raw):
    data = load(raw)
    return {
        "schema": "backportx.behavior-plan/draft-1",
        "proposal_sha256": hashlib.sha256(raw).hexdigest(),
        "operation": data["operation"],
        "intent": data["intent"],
        "obligations": [
            {
                "id": c["id"],
                "kind": c["kind"],
                "basis": c["basis"],
                "inputs": c["inputs"],
                "cases": c["cases"],
                "oracle": ORACLE[c["kind"]],
                "observe": {
                    "outcome": "return-or-error",
                    "state": sorted(c["cases"][0]["expect"].get("state", {})),
                },
                "scope": c["scope"],
                "formal": "UNPROVED"
                if c["scope"] == "all_in_domain"
                else "NOT_REQUESTED",
            }
            for c in data["clauses"]
        ],
    }
