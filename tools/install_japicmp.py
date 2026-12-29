"""Install the pinned external comparator in the active Python environment."""

import argparse
import hashlib
from pathlib import Path
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from backportx.toolchain import JAPICMP_SHA

parser = argparse.ArgumentParser()
parser.add_argument(
    "jar",
    nargs="?",
    type=Path,
    help="local fat JAR, otherwise download from Maven Central",
)
args = parser.parse_args()
if args.jar:
    contents = args.jar.read_bytes()
else:
    with urllib.request.urlopen(
        "https://repo.maven.apache.org/maven2/com/github/siom79/japicmp/japicmp/0.23.1/japicmp-0.23.1-jar-with-dependencies.jar",
        timeout=90,
    ) as response:
        contents = response.read()
if hashlib.sha256(contents).hexdigest() != JAPICMP_SHA:
    raise SystemExit("Unexpected japicmp SHA-256")
dest = Path(sys.prefix) / "share/backportx/japicmp.jar"
dest.parent.mkdir(exist_ok=True, parents=True)
if not dest.exists():
    with dest.open("xb") as output:
        output.write(contents)
elif dest.read_bytes() != contents:
    raise SystemExit("Existing JAR differs, refusing to overwrite")
print(dest)
