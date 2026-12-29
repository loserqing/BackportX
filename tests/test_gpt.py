"""Offline provider boundary tests and aggregate feedback, no model calls."""

import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from backportx import gpt, behavior_feedback
from backportx.verify import save


def stream(answer):
    return "\n".join(
        json.dumps(r)
        for r in (
            dict(type="thread.started"),
            dict(
                type="item.completed",
                item=dict(type="agent_message", text=answer, phase="final_answer"),
            ),
            dict(type="turn.completed", usage=dict(input_tokens=7, output_tokens=4)),
        )
    )


class Adapter(unittest.TestCase):
    def send(self, answer, **kwargs):
        with (
            patch.object(gpt.shutil, "which", return_value="/example/codex"),
            patch.object(
                gpt.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout=stream(answer)),
            ) as run,
        ):
            instance = gpt.CodexGPT(
                "gpt-example",
                env={"HOME": "/example", "UNRELATED_KEY": "PRIVATE"},
                **kwargs,
            )
            reply = instance.request("prompt", {"data": "from stdin"})
            return instance, reply, run.call_args

    def test_no_tools_or_ambient_keys(self):
        client, answer, call = self.send('{"action":"stop"}')
        self.assertEqual(answer, dict(action="stop"))
        self.assertEqual(client.receipts[0]["tokens"], 11)
        self.assertNotIn("UNRELATED_KEY", call.kwargs["env"])
        self.assertIn("from stdin", call.kwargs["input"])
        self.assertNotIn("from stdin", str(call.args))
        self.assertIn("--ephemeral", call.args[0])
        self.assertIn("read-only", call.args[0])
        self.assertFalse(Path(call.kwargs["cwd"]).exists())

    def test_ineligible_reply(self):
        for text in ('{"action":"verify","action":"stop"}', "false", "text"):
            with self.assertRaises(ValueError):
                self.send(text)
        with self.assertRaises(ValueError):
            self.send('{"action":"stop"}', max_tokens=2)

    def test_reject_tool_use(self):
        extra = json.dumps(
            dict(type="item.started", item=dict(type="command_execution"))
        )
        with self.assertRaises(ValueError):
            gpt.decode(extra + "\n" + stream('{"action":"stop"}'))

    def test_one_final(self):
        with self.assertRaises(ValueError):
            gpt.decode(stream("{}") + "\n" + stream("{}"))

    def test_classification(self):
        parse = behavior_feedback.category
        self.assertEqual(
            parse(dict(message="expected: 2L\n but was: 3L")), "above_expected"
        )
        self.assertEqual(
            parse(dict(message="expected:<6> but was:<-4>")), "below_expected"
        )
        self.assertEqual(
            parse(dict(message="expected:<true> but was:<false>")), "unexpected_false"
        )
        self.assertEqual(parse(dict(message="PRIVATE", type="private.Type")), "other")

    def test_transition_without_identifiers_or_literals(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            baseline = root / "original"
            candidate = root / "candidate"
            key = "PrivateTest#privateName"
            for path in (baseline, candidate):
                path.mkdir()
                for suite in ("focus", "control", "legacy"):
                    failed = (suite == "focus") == (path == baseline)
                    save(path / (suite + ".json"), {key: "FAIL" if failed else "PASS"})
                    if failed:
                        save(
                            path / (suite + "-errors.json"),
                            {
                                key: dict(
                                    message="Private details, expected: 1821 but was: 1888"
                                )
                            },
                        )
            v = SimpleNamespace(
                baseline=baseline,
                target_tests=dict(targets={key: "modified"}, methods={key: [key]}),
            )
            obs = behavior_feedback.details(v, root)
            self.assertEqual(obs["opposing_outcomes"], 1)
            self.assertNotIn("Private", json.dumps(obs))
            self.assertNotIn("1821", json.dumps(obs))
            self.assertIn("above_expected", json.dumps(obs))
