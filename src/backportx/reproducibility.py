"""Conservative failure evidence for independently repeated verification."""

import hashlib
import re

from .model import digest

# Only recognize renderer-specific shapes. Never erase arbitrary numbers,
# user paths, IDs, quoted values, or all hexadecimal strings.
_IDENTITY = re.compile(
    r"(?m)^(?:expected specific instance|expected|but was) *: "
    r"(?:[A-Za-z_$][\w$]*\.)+[A-Za-z_$][\w$]*@(?P<id>[a-f0-9]{1,8})$"
)
_METHOD = re.compile(r"<built-in method \w+ of \w+ object at (?P<id>0x[\da-f]+)>")


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _aliases():
    """Retain the distinction between one repeated value and two different objects."""
    seen = {}

    def replace(match):
        key = match["id"]
        alias = seen.setdefault(key, len(seen))
        i, j = match.start("id") - match.start(), match.end("id") - match.start()
        return match[0][:i] + f"<instance-{alias}>" + match[0][j:]

    return replace


def junit_noise(message, folder, class_name):
    """Return a diagnostic only. A portable rendering never proves a Java failure."""
    text = _IDENTITY.sub(_aliases(), message)
    test = re.escape(class_name.rsplit(".", 1)[-1])
    # The JVM's own -Djava.io.tmpdir and an actual JUnit temp directory shape.
    temp = re.compile(
        re.escape(str(folder)) + r"/junit-\d{10,20}(?:/" + test + r"\d{10,20})?(?=/|$)"
    )
    paths = {}
    text = temp.sub(lambda m: f"<junit-{paths.setdefault(m[0], len(paths))}>", text)
    if text != message:
        return {"message": text[:400], "diagnostic_sha256": fingerprint(text)}
    return None


def nonportable(rows):
    return any(error and "nonportable" in error for _, _, error in rows.values())


def diagnostic_rows(rows):
    return {
        key: (
            identity,
            status,
            {"type": error["type"], **error["nonportable"]}
            if error and "nonportable" in error
            else error,
        )
        for key, (identity, status, error) in rows.items()
    }


def assertion_signature(message, root):
    # pytest's generated "where" explanation repeats the method address.
    # Only elide the pointer in the explanation, never in the assertion value.
    alias = _aliases()
    lines = message.splitlines(keepends=True)
    text = "".join(
        _METHOD.sub(alias, line) if re.match(r"^\s*\+\s+where ", line) else line
        for line in lines
    )
    # User-visible paths or object representations can be part of the
    # behavior under test. Report uncertainty instead of accepting them.
    volatile = str(root) + "/" in text or re.search(r"\bobject at 0x[\da-f]+>", text)
    return None if volatile else fingerprint(text)


def receipt(language, data, evidence):
    """Stable, comparable observation subset. Never used to grant acceptance."""
    checks = {
        k: data.get(k)
        for k in ("patch_sha256", "candidate", "status", "accepted", "compiled", "api")
    }
    for group, keys in (
        (
            "precision",
            (
                "status",
                "fixed",
                "rollback",
                "legacy_regressions",
                "control_regressions",
            ),
        ),
        ("historical_acceptance", ("status", "accepted", "blockers", "conflicts")),
        ("historical_audit", ("status", "blockers", "regressions")),
    ):
        checks[group] = {k: data.get(group, {}).get(k) for k in keys}
    return dict(
        schema="backportx.observations/v1",
        language=language,
        checks=checks,
        stage_sha256={stage: digest(observed) for stage, observed in evidence.items()},
    )


def rollback_comparison(original, restored):
    """Compare full test inventories. A variable witness is never an exact match."""
    runs = original + restored
    if not original or not restored or not all(runs):
        return {"status": "INCOMPLETE"}
    if any(nonportable(rows) for rows in runs):
        return {"status": "NON_PORTABLE"}
    if any(rows.keys() != original[0].keys() for rows in runs):
        return {"status": "INVENTORY_DRIFT"}
    differences = {}
    for key in sorted(original[0]):
        values = [rows[key] for rows in runs]
        if all(v == values[0] for v in values):
            continue
        if len({v[:2] for v in values}) > 1:
            reason = "IDENTITY_OR_OUTCOME"
        elif len({(v[2] or {}).get("type") for v in values}) > 1:
            reason = "EXCEPTION_TYPE"
        elif len({(v[2] or {}).get("site") for v in values}) > 1:
            reason = "ASSERTION_SITE"
        else:
            reason = "FAILURE_DETAILS"
        differences[key] = dict(
            reason=reason,
            sites=[(v[2] or {}).get("site") for v in values],
            fingerprints=[digest(v) for v in values],
        )
    if not differences:
        return {"status": "EXACT"}
    unstable = any(rows != original[0] for rows in original[1:])
    changed = any(rows != restored[0] for rows in restored[1:])
    return dict(
        status="UNSTABLE_BASELINE"
        if unstable
        else "UNSTABLE_ROLLBACK"
        if changed
        else "MISMATCH",
        differences=differences,
    )
