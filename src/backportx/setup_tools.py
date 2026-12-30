"""Explicit, checksum-pinned downloads for a checkout or installed wheel."""

import hashlib
import json
import sys
from pathlib import Path
from urllib.request import urlopen

from .evidence import AGENT_SHA256
from .model import require
from .toolchain import JAPICMP_SHA, digest

CENTRAL = "https://repo.maven.apache.org/maven2/"
JAPICMP = (
    "com/github/siom79/japicmp/japicmp/0.23.1/japicmp-0.23.1-jar-with-dependencies.jar"
)
JUNIT = "org/junit/platform/junit-platform-console-standalone/1.11.4/junit-platform-console-standalone-1.11.4.jar"
JUNIT_SHA = "b016ef6b1c3454d6d7c2c88ce081dabf289699686af6622d6e4e2e1b54b4a2fc"
AGENT = "org/jacoco/org.jacoco.agent/0.8.13/org.jacoco.agent-0.8.13-runtime.jar"
CLI = "org/jacoco/org.jacoco.cli/0.8.13/org.jacoco.cli-0.8.13-nodeps.jar"
CLI_SHA = "8f748683833d4dc4d72cea5d6b43f49344687b831e0582c97bcb9b984e3de0a3"


def home():
    return Path(sys.prefix) / "share/backportx"


def write_once(path, data):
    if path.exists():
        require(path.read_bytes() == data, f"Refusing to overwrite {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def install(name, resource, expected, local=None):
    dest = home() / name
    if local is not None:
        data = local.read_bytes()
    elif dest.is_file() and digest(dest) == expected:
        return dest
    else:
        with urlopen(CENTRAL + resource, timeout=90) as response:
            data = response.read()
    require(hashlib.sha256(data).hexdigest() == expected, f"Unexpected SHA-256: {name}")
    write_once(dest, data)
    return dest


def setup(args):
    items = [("japicmp.jar", JAPICMP, JAPICMP_SHA), ("junit.jar", JUNIT, JUNIT_SHA)]
    if args.coverage:
        items += [
            ("jacocoagent.jar", AGENT, AGENT_SHA256),
            ("jacococli.jar", CLI, CLI_SHA),
        ]
    for name, resource, expected in items:
        local = args.from_dir / name if args.from_dir else None
        print(install(name, resource, expected, local))
    if args.coverage:
        lock = dict(
            format="backportx-maven-1",
            artifacts=[
                dict(
                    coordinate="org.jacoco:org.jacoco.cli:jar:nodeps:0.8.13",
                    path="jacococli.jar",
                    sha256=CLI_SHA,
                )
            ],
        )
        manifest = dict(agent="jacocoagent.jar", jacoco="jacoco.lock.json")
        for name, data in [("jacoco.lock.json", lock), ("coverage.json", manifest)]:
            write_once(home() / name, (json.dumps(data, indent=2) + "\n").encode())
        print(home() / "coverage.json")
