"""Fetch a pinned, small Gson source slice for the walkthrough. No Java runs here."""

import argparse
import hashlib
import io
import tarfile
from pathlib import Path
from urllib.request import urlopen

# Commit, SHA-256 of the four source files read in FILES order. GitHub can
# regenerate archive headers without changing the underlying Java sources.
SOURCES = {
    "before": (
        "5471932375be4bb0c27a8a1d38f9f4566d6da7db",
        "41e199e31866e02bff8b42b627a22338f279df8c78b592ee91424ba3e692e62b",
    ),
    "after": (
        "58d1a9f0eb396ff64a622532e2ba5c5c726165e6",
        "bd38b1d7d4c4335c4ad3ab7e8ad471ead045b07b98eecfe2cbc891c50f415518",
    ),
    "old": (
        "2ce6a6106c22bf0cce2e39f68b0da2f117d6e66b",
        "50267525ff571efb712a9fa0923335599738cbc05dc4ccb69703d86378ba4f81",
    ),
}
FILES = (
    "src/main/java/com/google/gson/internal/bind/DefaultDateTypeAdapter.java",
    "src/main/java/com/google/gson/internal/sql/SqlDateTypeAdapter.java",
    "src/main/java/com/google/gson/internal/sql/SqlTimeTypeAdapter.java",
    "src/test/java/com/google/gson/internal/bind/DefaultDateTypeAdapterTest.java",
)
JARS = {
    "com/google/code/gson/gson/2.10.1/gson-2.10.1.jar": "4241c14a7727c34feea6507ec801318a3d4a90f070e4525681079fb94ee4c593",
    "com/google/truth/truth/1.4.2/truth-1.4.2.jar": "14c297bc64ca8bc15b6baf67f160627e4562ec91624797e312e907b431113508",
    "com/google/guava/guava/32.1.3-jre/guava-32.1.3-jre.jar": "6d4e2b5a118aab62e6e5e29d185a0224eed82c85c40ac3d33cf04a270c3b3744",
    "com/google/guava/failureaccess/1.0.2/failureaccess-1.0.2.jar": "8a8f81cf9b359e3f6dfa691a1e776985c061ef2f223c9b2c80753e1b458e8064",
}


def fetch(url):
    print("Fetching", url, flush=True)
    with urlopen(url, timeout=60) as response:
        return response.read()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true", required=True)
    parser.add_argument("--out", type=Path, default=Path("out/gson"))
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new --out directory.")
    files = {}
    for label, (commit, checksum) in SOURCES.items():
        raw = fetch(f"https://codeload.github.com/google/gson/tar.gz/{commit}")
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
            inputs = {}
            for name in FILES:
                member = archive.getmember(f"gson-{commit}/gson/{name}")
                if not member.isfile():
                    raise ValueError(f"Expected regular file: {name}")
                inputs[Path(label) / name] = archive.extractfile(member).read()
        if hashlib.sha256(b"".join(inputs.values())).hexdigest() != checksum:
            raise ValueError(f"Gson checksum mismatch: {label}")
        files.update(inputs)
    for name, checksum in JARS.items():
        data = fetch("https://repo.maven.apache.org/maven2/" + name)
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError(f"JAR checksum mismatch: {name}")
        files[Path("lib") / Path(name).name] = data
    args.out.mkdir(parents=True)
    for path, data in files.items():
        target = args.out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
    print(f"Prepared {args.out}. Review the inputs before enabling tests.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, tarfile.TarError) as exc:
        raise SystemExit(str(exc)) from exc
