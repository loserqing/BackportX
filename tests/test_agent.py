import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from backportx.agent import compact, draft_key, explore, improves, run_agent
from backportx.assistant import DeepSeek
from backportx.model import Snapshot
from backportx.port import generate


def source(n):
    return {
        "Number.java": "class Number { int size(){return %d;} int read(){return size();}}"
        % n
    }


class Script:
    output_left = 500

    def __init__(self, *replies):
        self.limit = len(replies)
        self.calls = 0
        self.requests = []
        self.actions = iter(replies)

    def request(self, system, data):
        self.requests.append(json.loads(json.dumps(data)))
        self.calls += 1
        return next(self.actions)


def propose(n):
    return dict(action="verify", bodies={"m0": "{return %d;}" % n})


class AgentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.src = tuple(source(i) for i in range(3))
        self.snaps = tuple(map(Snapshot, self.src))

    def run_loop(self, client, *feedback):
        def build(proposal):
            return generate(*self.src, proposal)

        with patch("backportx.agent.trial", side_effect=feedback):
            return run_agent(build, client, self.snaps, None, {}, {}, self.out)

    def test_thinking_and_receipt(self):
        client = DeepSeek(key="test-key", agent=True, thinking=True)
        result = {
            "choices": [
                {
                    "message": {
                        "content": '{"action":"stop"}',
                        "reasoning_content": "private",
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "total_tokens": 24,
                "completion_tokens": 12,
                "completion_tokens_details": {"reasoning_tokens": 6},
            },
        }
        with patch("backportx.assistant.http.client.HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(result).encode()
            self.assertEqual(client.request("json", {}), {"action": "stop"})
            raw = json.loads(conn.return_value.request.call_args[0][2])
            self.assertEqual(raw["thinking"], {"type": "enabled"})
            self.assertEqual(raw["reasoning_effort"], "high")
            self.assertNotIn("temperature", raw)
            self.assertEqual(raw["max_tokens"], 16384)
        self.assertEqual(client.output_left, 49152 - 12)
        self.assertEqual(client.receipts[0]["reasoning_tokens"], 6)
        self.assertNotIn("private", json.dumps(client.receipts))
        client.calls = 6
        with self.assertRaisesRegex(ValueError, "budget"):
            client({})

    def test_source_only(self):
        rows = explore(self.snaps, ["size"])
        self.assertEqual({r["side"] for r in rows}, {"before", "after", "legacy"})
        self.assertTrue(any("#read" in r["key"] for r in rows))
        for query in ("read", ["../file"], [], [1], ["a"] * 4):
            with self.assertRaises(ValueError):
                explore(self.snaps, query)

    def test_compact(self):
        suite = {"counts": {"PASS": 1, "FAIL": 2, "private": 1}, "test": "private"}
        result = compact(dict(status="FOCUS_FAILED", reason="private", focus=suite))
        self.assertEqual(
            result, dict(status="FOCUS_FAILED", focus={"PASS": 1, "FAIL": 2})
        )

    def test_explore_reject_verify_retry(self):
        client = Script(
            dict(action="read", queries=["read"]), propose(2), propose(4), propose(6)
        )
        _, candidate, _ = self.run_loop(
            client, {"status": "COMPILE_ERROR"}, {"status": "FIX_EVIDENCE"}
        )
        self.assertIn("return 6;", candidate.sources["Number.java"])
        self.assertTrue(client.requests[1]["observations"])
        self.assertEqual(client.requests[2]["history"][-1]["status"], "REJECTED")
        self.assertEqual(client.requests[3]["history"][-1]["status"], "COMPILE_ERROR")
        self.assertEqual(client.requests[3]["remaining_calls"], 1)
        self.assertNotIn("return 6;", self.snaps[2].sources["Number.java"])

    def test_duplicate_and_stop(self):
        client = Script(propose(8), propose(8), {"action": "stop"})
        self.run_loop(client, {"status": "FOCUS_FAILED"})
        self.assertEqual(client.requests[-1]["history"][-1]["status"], "DUPLICATE")

    def test_failed_request_keeps_prior_verified_trial(self):
        client = Script(propose(8), {"action": "stop"})
        request = client.request

        def second_fails(system, state):
            if client.calls:
                raise ValueError("unavailable")
            return request(system, state)

        client.request = second_fails
        _, candidate, _ = self.run_loop(client, {"status": "FOCUS_FAILED"})
        self.assertIn("return 8;", candidate.sources["Number.java"])

    def test_stop_no_edit(self):
        with self.assertRaisesRegex(ValueError, "without a valid"):
            self.run_loop(Script({"action": "stop"}))

    def test_scope(self):
        for action in [
            {"action": "shell"},
            {"action": "verify", "bodies": {"other": "{}"}},
        ]:
            with self.subTest(action=action), tempfile.TemporaryDirectory() as d:
                self.out = Path(d)
                with self.assertRaisesRegex(ValueError, "without a valid"):
                    self.run_loop(Script(action))

    def test_no_network_for_exact_body(self):
        self.src = (source(0), source(1), source(0))
        client = Script({"action": "stop"})
        self.run_loop(client)
        self.assertEqual(client.calls, 0)

    def test_selection(self):
        a = dict(status="FOCUS_FAILED", legacy={"PASS": 2}, focus={"FAIL": 2})
        self.assertTrue(improves(a, {**a, "focus": {"PASS": 1, "FAIL": 1}}))
        self.assertFalse(improves(a, {**a, "focus": {"FAIL": 1}}))
        self.assertFalse(
            improves(a, {**a, "focus": {"PASS": 2}, "legacy": {"FAIL": 2}})
        )
        self.assertFalse(improves(a, {"status": "COMPILE_ERROR"}))

    def test_large_request_capped_to_remaining_tokens(self):
        with self.assertRaisesRegex(ValueError, "token cap"):
            DeepSeek(key="test", agent=True, max_tokens=32769)
        client = DeepSeek(key="test-key", agent=True, max_tokens=32768)
        client.output_left = 17000
        with patch("backportx.assistant.http.client.HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(
                {
                    "usage": {"completion_tokens": 17000, "total_tokens": 17100},
                    "choices": [
                        {"finish_reason": "length", "message": {"content": ""}}
                    ],
                }
            ).encode()
            with self.assertRaisesRegex(ValueError, "incomplete"):
                client({})
            self.assertEqual(client.receipts[0]["max_tokens"], 17000)
            self.assertEqual(client.receipts[0]["finish"], "length")
            self.assertEqual(client.output_left, 0)
            with self.assertRaisesRegex(ValueError, "budget"):
                client({})

    def test_no_command_or_test_hints_from_read(self):
        client = Script(
            {"action": "read", "queries": ["../../other"]}, {"action": "stop"}
        )
        with self.assertRaisesRegex(ValueError, "without a valid"):
            self.run_loop(client)
        self.assertFalse(client.requests[1]["observations"])
        self.assertNotIn("../../other", json.dumps(client.requests[1]))

    def test_comments_do_not_trigger_another_build(self):
        client = Script(
            propose(8),
            dict(action="verify", bodies={"m0": "{ /* rationale */ return 8; }"}),
            {"action": "stop"},
        )
        self.run_loop(client, {"status": "FOCUS_FAILED"})
        self.assertEqual(client.requests[-1]["history"][-1]["status"], "DUPLICATE")

    def test_literal_and_argument_changes_are_not_duplicates(self):
        def key(value):
            return draft_key(
                Snapshot({"A.java": 'class A { String f(){return "' + value + '";} }'})
            )

        self.assertNotEqual(key("a b"), key("ab"))
        self.assertNotEqual(draft_key(self.snaps[0]), draft_key(self.snaps[1]))

    def test_fast_default(self):
        for agent in (False, True):
            client = DeepSeek(key="test-key", agent=agent)
            with patch("backportx.assistant.http.client.HTTPSConnection") as conn:
                response = conn.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = json.dumps(
                    {
                        "usage": {"completion_tokens": 5, "total_tokens": 10},
                        "choices": [
                            {"finish_reason": "stop", "message": {"content": "{}"}}
                        ],
                    }
                ).encode()
                self.assertEqual(client({}), {})
                raw = json.loads(conn.return_value.request.call_args[0][2])
                self.assertEqual(raw["thinking"], {"type": "disabled"})
                self.assertNotIn("reasoning_effort", raw)
                self.assertEqual(raw["temperature"], 0)
                self.assertEqual(raw["max_tokens"], 6500)
                self.assertEqual(client.receipts[0]["thinking"], "disabled")
