"""The model edits production only, without controlling evidence or retry policy."""

import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock

from backportx.model import Snapshot
from backportx.proposal import propose, replace
from backportx.rescope import retry
from backportx.verify import save


def tree(body):
    return Snapshot({"Count.java": "class Count { int count(int x) {" + body + "} }"})


class Proposal(unittest.TestCase):
    def setUp(self):
        self.key = "Count#count(int)"
        self.a = tree("return x;")
        self.b = tree("if (x == 0) return 1; return x+1;")
        self.t = tree("if(x<0) return 0; return x;")
        self.d = tree("if(x<0) return 0; return x+1;")
        self.body = "{if(x<0) return 0; if(x==0) return 1; return x+1;}"
        self.report = dict(
            status="FOCUS_FAILED",
            contract=dict(existing=[self.key], kind="REPAIR"),
            focus=dict(counts=dict(FAIL=1), message="PRIVATE_LOG"),
            legacy=dict(counts=dict(PASS=3)),
            precision=dict(pending=["PRIVATE_NAME"]),
            paired=dict(status="MATCH"),
            candidate=self.d.id,
            accepted=False,
            historical_acceptance=dict(
                status="INCOMPLETE",
                blockers=["target_not_green"],
                conflicts=[],
                frozen_sha256="PRIVATE_LOCK",
                comparison=dict(pending=["PRIVATE_TEST"]),
            ),
        )

    def edit(self, body):
        return replace(self.a, self.b, self.t, self.d, self.key, body)

    def test_one_body(self):
        revised = self.edit(self.body)
        self.assertEqual(revised.members[self.key].body.text.decode(), self.body)

    def test_reject_dropped_guard_unrelated_token_escape_noop_or_revert(self):
        for body in [
            "{return x+1;}",
            self.body.replace("x+1", "x+7"),
            self.body + " int other(){return x;}",
            "{if (x<0) return 0; return x+1;}",
            "{if(x<0) return 0; return x;}",
            self.body.replace("x+1", "other(x)"),
        ]:
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.edit(body)

    def test_payload_and_scope(self):
        client = Mock()
        client.request.return_value = {
            "action": "replace",
            "body": self.body,
        }
        trace = {}
        self.report["semantic_evidence"] = dict(status="SAME_FAILURE_OBSERVED")
        self.report["semantic_replay"] = dict(reproduced_pending=1)
        result = propose(
            client,
            self.report,
            self.a,
            self.b,
            self.t,
            self.d,
            trace,
        )
        client.request.assert_called_once()
        payload = client.request.call_args.args[1]
        self.assertNotIn("PRIVATE", json.dumps(payload))
        self.assertEqual(payload["semantic_replay"]["reproduced_pending"], 1)
        self.assertEqual(
            payload["semantic_evidence"]["status"], "SAME_FAILURE_OBSERVED"
        )
        self.assertNotIn("body", trace)
        self.assertIn("if(x<0) return 0;", payload["preserve_in_order"])
        self.assertEqual(result, self.body)
        for extra in [
            {"dependency": "none"},
            {"dependency": "paired_guard"},
            {"accepted": True},
            {"dependency": "any"},
            {"tests": []},
            {"action": "stop"},
        ]:
            client.request.return_value = {"action": "replace", "body": result, **extra}
            with self.assertRaises(ValueError):
                propose(
                    client,
                    self.report,
                    self.a,
                    self.b,
                    self.t,
                    self.d,
                    {},
                )

    def test_no_implicit_fallback(self):
        for response in [{"action": "stop"}, {"action": "bad"}, None]:
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder) / "initial"
                (root / "acceptance").mkdir(parents=True)
                save(root / "acceptance/frozen.json", {})
                client = Mock(model="demo", calls=1, receipts=[])
                client.request.return_value = response
                if response is None:
                    client.request.side_effect = ValueError("DeepSeek HTTP 402")
                verify = Mock()
                selected, trace = retry(
                    self.report,
                    SimpleNamespace(root=root),
                    None,
                    self.a,
                    self.b,
                    self.t,
                    self.d,
                    {},
                    verify,
                    client,
                )
                verify.assert_not_called()
                client.request.assert_called_once()
                self.assertIs(selected, self.report)
                self.assertEqual(trace["stop"], "NO_PROPOSAL")
                self.assertEqual(trace["selected"], "initial")
                if response is None:
                    self.assertIn("402", trace["reason"])

    def test_no_call_on_missing_baseline(self):
        client = Mock(model="demo")
        self.report["historical_acceptance"]["blockers"] = ["legacy_unavailable"]
        _, trace = retry(
            self.report, None, None, self.a, self.b, self.t, self.d, {}, None, client
        )
        self.assertEqual(trace["planner"]["status"], "NOT_ROUTED")
        client.request.assert_not_called()
