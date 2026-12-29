"""Offline exercise with scripted model actions, real builds and unchanged Window tests."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from backportx import cli
from backportx.verify import jdk, load, save


def exercise(junit):
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        w = Path(tmp)
        src = w / "target/example/Window.java"
        src.parent.mkdir(parents=True)
        src.write_text(
            (root / "target/example/Window.java")
            .read_text()
            .replace("end - start", "-start + end")
        )
        subprocess.run(
            [jdk() / "javac", "-proc:none", "-d", w / "old", src], check=True
        )
        cfg = w / "env.json"
        save(
            cfg,
            dict(
                classpath=[str(w / "old"), str(junit.resolve())],
                focus=[str(root / "tests/FocusTest.java")],
                legacy=[str(root / "tests/LegacyTest.java")],
            ),
        )
        actions = iter(
            [dict(action="read", queries=["length"])]
            + [
                dict(action="verify", bodies={"m0": "{return " + expr + ";}"})
                for expr in (
                    "unknownVariable",
                    "Math.max(-1,end-start)",
                    "Math.max(0,end-start)",
                )
            ]
        )

        def reply(client, system, state):
            client.calls += 1
            assert "reversedRange" not in json.dumps(state)
            return next(actions)

        with (
            patch.dict("os.environ", DEEPSEEK_API_KEY="offline-fixture"),
            patch.object(cli.DeepSeek, "request", reply),
        ):
            code = cli.main(
                [
                    "port",
                    "--before",
                    str(root / "before"),
                    "--after",
                    str(root / "after"),
                    "--target",
                    str(w / "target"),
                    "--out",
                    str(w / "out"),
                    "--verify",
                    str(cfg),
                    "--trust-tests",
                    "--deepseek-agent",
                ]
            )
        events = load(w / "out/agent/events.json")
        statuses = [e["feedback"]["status"] for e in events if e["action"] == "verify"]
        assert statuses == ["COMPILE_ERROR", "FOCUS_FAILED", "FIX_EVIDENCE"], events
        report = load(w / "out/report.json")
        assert (
            code == 0
            and report["accepted"]
            and report["candidate"] == events[-1]["candidate"]
        )
        print("Offline scripted actions:", statuses, report["status"])


if __name__ == "__main__":
    exercise(Path(sys.argv[1]))
