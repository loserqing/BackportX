"""Build a reproducible, skills-only submission ZIP from reviewed files."""

import argparse
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "packaging/codex"
SKILL = "skills/java-backport-verification"
MANIFEST = ".codex-plugin/plugin.json"
ICON = "assets/backportx.svg"
FILES = {
    MANIFEST: CONFIG / MANIFEST,
    ICON: CONFIG / ICON,
    **{f"{SKILL}/{f}": ROOT / SKILL / f for f in (
        "SKILL.md", "agents/openai.yaml", "requirements.txt"
    )},
    "LICENSE": ROOT / "LICENSE",
    "PRIVACY.md": ROOT / "PRIVACY.md",
}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def build(dest):
    contents = {}
    for name, path in FILES.items():
        check(path.resolve() == path and path.is_file(), f"Invalid source: {name}")
        contents[name] = path.read_bytes()
        check(contents[name], f"Empty file: {name}")
    manifest = json.loads(contents[MANIFEST])
    check(manifest["name"] == "backportx", "Unexpected plugin name")
    version = manifest["version"]
    check(re.fullmatch(r"\d+\.\d+\.\d+", version), "Use a numeric plugin version")
    check(manifest["requires_local_executor"] is True, "Local execution is required")
    check(manifest["skills"] == "./skills/", "Incorrect skill location")
    check(not {"mcpServers", "apps", "hooks"} & manifest.keys(), "Expected skills only")
    ui = manifest["interface"]
    for field, limit in (("displayName", 30), ("shortDescription", 30),
                         ("longDescription", 4000), ("developerName", 80)):
        check(0 < len(ui[field].strip()) <= limit, field)
    prompts = ui["defaultPrompt"]
    check(isinstance(prompts, list) and 1 <= len(set(prompts)) == len(prompts) <= 3
          and all(0 < len(s) <= 128 and "@" not in s for s in prompts), "Starter prompts")
    check(ui["logo"] == ui["composerIcon"] == "./" + ICON, "Missing icon")
    svg = ET.fromstring(contents[ICON])
    check(svg.get("viewBox") == "0 0 256 256", "Expected square 256px icon")
    check(ui["privacyPolicyURL"] == manifest["homepage"] + "/blob/main/PRIVACY.md",
          "Check the public privacy notice")
    dest.mkdir(exist_ok=True, parents=True)
    archive = dest / f"backportx-{version}.zip"
    with ZipFile(archive, "w") as z:
        for name, data in sorted(contents.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            z.writestr(entry, data, compress_type=ZIP_DEFLATED)
    with ZipFile(archive) as z:
        check(z.namelist() == sorted(contents), "Unexpected archive files")
        for name, expected in contents.items():
            check(z.read(name) == expected, name)
    print(hashlib.sha256(archive.read_bytes()).hexdigest(), archive)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "out/codex")
    build(parser.parse_args().out)
