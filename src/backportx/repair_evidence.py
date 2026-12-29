"""Bind local observations to the exact repair. Never grant acceptance from a probe."""

from collections import Counter

from .behavior import repeated
from .fixture_recovery import independent
from .historical_audit import ERRORS
from .model import digest, require, txt
from .precision import suite
from .semantic_assessment import inventory
from .verify import save, sha


def transitions(probe, rows):
    ids = probe["inventory"]
    require(ids and ids == {k: r[0] for k, r in rows.items()}, "test identity drift")
    out = {}
    for k, status in probe["targets"].items():
        require(rows[k][1] in ("PASS", "FAIL", "ERROR"), "test skipped")
        out[k] = [status, rows[k][1]]
    return out


def align_regressions(probe, changes, legacy, current, removed):
    """Correlate exact legacy identities. Same names do not imply equivalent assertions."""
    require(
        legacy.keys() == current.keys()
        and all(legacy[k][0] == current[k][0] for k in legacy),
        "legacy identity drift",
    )
    facts = {}
    for k, (uid, status, _) in legacy.items():
        if status != "PASS" or current[k][1] not in ("FAIL", "ERROR"):
            continue
        if k in changes and changes[k][1] == "PASS" and probe["inventory"][k] == uid:
            facts[k] = "SAME_ID_DIFFERENT_OUTCOME"
        elif (k if k.endswith("()") else k + "()") in removed:
            facts[k] = "REMOVED_UPSTREAM"
        else:
            facts[k] = "OTHER_LEGACY_REGRESSION"
    return facts


class Evidence:
    def __init__(self, verifier, data, snapshots, stamp, frozen=None):
        require(
            data["source_ids"] == [s.id for s in snapshots], "stale semantic evidence"
        )
        self.old = snapshots[2]
        self.v = verifier
        self.stamp = stamp
        self.legacy = (frozen or {}).get("suites", {}).get("legacy", {})
        self.removed = set(((frozen or {}).get("plan") or {}).get("removed", []))
        self.probe = data.get("probe")
        self.summary = dict(
            status=data["status"], diagnostic_only=True, next_step=data["next_step"]
        )
        self.signals = {}
        if not self.probe:
            return
        self.classes = verifier.root / self.probe["classes"]
        self.lock = data["test_digest"]
        self.summary.update(
            mode=self.probe["mode"],
            removed_methods=self.probe["removed"],
            baseline=dict(Counter(self.probe["targets"].values())),
        )
        if data["status"] in ("SAME_FAILURE_OBSERVED", "BLOCKED_SUITE_REPRODUCED"):
            self.signals = {
                r["test"]: r["methods"]
                for r in data["signals"]
                if r["test"] in self.probe["targets"]
            }
            self.summary["reproduced"] = len(self.signals)

    def prompt(self, task):
        # Only use opaque task IDs. Ambiguous overloads get no method hint.
        result = dict(self.summary)
        hits = {k for keys in self.signals.values() for k in keys}
        methods = []
        for label, record in task["conflicts"].items():
            key = record.get("member")
            if key is None and hits:
                matches = [
                    k
                    for k, m in self.old.members.items()
                    if m.kind == "method"
                    and m.body
                    and m.header() == record.get("target_signature")
                    and txt(m.body) == record.get("target_body")
                ]
                if len(matches) == 1:
                    key = matches[0]
            if key in hits:
                methods.append(label)
        if methods:
            result["observed_methods"] = sorted(methods)
        return result

    def check(self, folder, result):
        result["semantic_evidence"] = self.summary
        if not self.probe or not result.get("artifact"):
            return
        jar = folder / "candidate/overlay.jar"
        path = folder / "semantic-replay"
        libs = [jar, *(p for p in self.v.libs if p != self.v.baseline / "classes")]

        def intact():
            require(
                digest(inventory(self.classes)) == self.lock
                and sha(jar) == result["artifact"]
                and sha(self.v.root / "acceptance/frozen.json") == self.stamp
                and self.v.fingerprint() == self.v.lock,
                "semantic replay input drift",
            )

        intact()
        detail = dict(
            diagnostic_only=True, test_digest=self.lock, artifact=result["artifact"]
        )
        try:
            independent(self.classes, libs)
            rows = repeated(self.v, path, "focus", libs, self.classes)
            changes = transitions(self.probe, rows)
            detail["changes"] = changes
            pending = sum(changes[k][1] != "PASS" for k in self.signals)
            counts = dict(Counter(a + "_TO_" + b for a, b in changes.values()))
            status = (
                "TARGETS_GREEN"
                if all(b == "PASS" for a, b in changes.values())
                else "TARGETS_PENDING"
            )
            note = dict(status=status, transitions=counts, reproduced_pending=pending)
            if (
                self.legacy.get("status") == "STABLE"
                and result.get("legacy", {}).get("status") == "COMPLETE"
            ):
                facts = align_regressions(
                    self.probe,
                    changes,
                    self.legacy["rows"],
                    suite(folder / "candidate", "legacy"),
                    self.removed,
                )
                detail["legacy_sites"] = facts
                note["legacy_conflicts"] = dict(Counter(facts.values()))
        except ERRORS as exc:
            detail["reason"] = str(exc)[:180]
            note = dict(status="UNAVAILABLE")
        intact()
        result["semantic_replay"] = note
        save(folder / "semantic-replay.json", dict(detail, **note))
        if result["accepted"] and note["status"] != "TARGETS_GREEN":
            result.update(accepted=False, status="HISTORICAL_REVIEW", release=False)
        from .contract_decision import assess

        assess(self, folder, result, detail)
