"""Stateless GPT inference through an installed, signed-in Codex CLI."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .model import require


def unique(items):
    require(len(items) == len(dict(items)), "duplicate key in GPT reply")
    return dict(items)


def decode(lines):
    answer = []
    usage = None
    for line in lines.splitlines():
        entry = json.loads(line)
        kind = entry["type"]
        if kind in ("item.started", "item.updated", "item.completed"):
            item = entry["item"]
            require(
                item["type"] in ("agent_message", "reasoning"),
                "unexpected tool activity",
            )
            if (
                kind == "item.completed"
                and item["type"] == "agent_message"
                and item.get("phase") in (None, "final_answer")
            ):
                answer.append(item["text"])
        if kind == "turn.completed":
            require(usage is None, "multiple model turns")
            usage = entry["usage"]
        require(kind != "turn.failed", "GPT turn failed")
    require(len(answer) == 1 and usage is not None, "missing or ambiguous GPT response")
    inp, out = int(usage["input_tokens"]), int(usage["output_tokens"])
    require(inp >= 0 and out > 0, "invalid token usage")
    return answer[0], dict(
        tokens=inp + out,
        completion_tokens=out,
        reasoning_tokens=usage.get("reasoning_output_tokens"),
    )


class CodexGPT:
    limit = 4

    def __init__(self, model, *, max_tokens=None, thinking=False, env=None):
        require(re.fullmatch(r"gpt-[A-Za-z0-9._-]+", model), "expected GPT model name")
        self.model = model
        self.effort = "high" if thinking else "medium"
        self.max_tokens = max_tokens or 6500
        self.output_left = 49152
        self.calls = 0
        self.receipts = []
        parent = os.environ if env is None else env
        self.env = {
            k: parent[k]
            for k in (
                "HOME",
                "CODEX_HOME",
                "USER",
                "PATH",
                "LANG",
                "TMPDIR",
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "NO_PROXY",
                "http_proxy",
                "https_proxy",
                "no_proxy",
            )
            if k in parent
        }
        self.binary = shutil.which("codex", path=self.env.get("PATH"))
        require(self.binary, "Codex CLI unavailable")

    def request(self, system, data):
        require(
            self.calls < self.limit and self.output_left > 0, "model budget exhausted"
        )
        raw = json.dumps(data, ensure_ascii=False)
        require(len(raw.encode()) <= 96000, "payload refused")
        prompt = (
            system
            + "\nOnly respond with one raw JSON object. No markdown. Do not invoke any external tools. A read action is only a JSON request to the host.\nDATA\n"
            + raw
        )
        cmd = [
            self.binary,
            "exec",
            "--json",
            "--ephemeral",
            "--ignore-user-config",
            "--no-read-memories",
            "--no-subagents",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--web-search",
            "disabled",
            "--model",
            self.model,
            "--effort",
            self.effort,
        ]
        for feature in (
            "apps",
            "shell_tool",
            "unified_exec",
            "hooks",
            "multi_agent_v2",
        ):
            cmd += ["--disable", feature]
        self.calls += 1
        try:
            with tempfile.TemporaryDirectory(prefix="bx-infer-") as work:
                proc = subprocess.run(
                    [*cmd, "-"],
                    cwd=Path(work),
                    input=prompt,
                    text=True,
                    capture_output=True,
                    timeout=240,
                    env=self.env,
                    check=False,
                )
            require(proc.returncode == 0, "GPT CLI failed")
            body, usage = decode(proc.stdout)
            cap = min(self.output_left, self.max_tokens)
            self.output_left -= usage["completion_tokens"]
            self.receipts.append(
                dict(
                    provider="codex",
                    model=self.model,
                    effort=self.effort,
                    max_tokens=cap,
                    **usage,
                )
            )
            require(usage["completion_tokens"] <= cap, "GPT response over budget")
            reply = json.loads(body, object_pairs_hook=unique)
            require(isinstance(reply, dict), "expected GPT object")
            return reply
        except (
            OSError,
            KeyError,
            TypeError,
            json.JSONDecodeError,
            subprocess.TimeoutExpired,
        ) as exc:
            raise ValueError("GPT request failed: " + type(exc).__name__) from None
