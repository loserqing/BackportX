"""Exercise Kotlin discovery, target isolation and vetoes using the installed verifier."""

import argparse
import json
from pathlib import Path

import check
from backportx.setup_tools import home
from backportx.verify import save


def prepare(folder, tools):
    name, old, fixed, cases = check.java(folder, tools)
    compiler = sorted(args.compiler.resolve().glob("*.jar"))
    stdlib = next(p for p in compiler if p.name.startswith("kotlin-stdlib-"))
    header = """package example
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test as Case
"""
    legacy = folder / "src/test/java/example/Historical.kt"
    legacy.write_text(
        header
        + """
class WindowChecks {
    @Case fun olderOverload() { assertEquals(6, Window.length(6)) }
}
"""
    )
    for stage in ("control", "focus"):
        (folder / (stage + ".kt")).write_text(
            header
            + """
class WindowChecks {
    @Case fun `empty range`() { assertEquals(0, Window.length(2, 2)) }
"""
            + (
                "    @Case fun `reversed range`() { assertEquals(0, Window.length(5, 2)) }\n"
                if stage == "focus"
                else ""
            )
            + "}\n"
        )
    (folder / "Conflict.kt").write_text(
        header
        + """
class SignedContract {
    @Case fun `signed result`() { assertEquals(-3, Window.length(5, 2)) }
}
"""
    )
    for case, cfg in cases.items():
        path = folder / cfg["environment"]
        env = json.loads(path.read_bytes())
        env.update(
            control=["control.kt"],
            focus=["focus.kt"],
            kotlin_compiler=list(map(str, compiler)),
        )
        env["legacy"].append(str(legacy))
        env["classpath"].append(str(stdlib))
        if case == "conflict":
            env["legacy"].append("Conflict.kt")
        save(path, env)
    return name, old, fixed, cases


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    check.run("java", args.out.resolve(), prepare, home())
