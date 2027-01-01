# BackportX

Independently verify an agent’s or maintainer’s Java or Python backport on an older maintenance branch. Check whether the upstream fix works, whether the original failure returns on rollback and whether legacy callers regress. BackportX can also draft a patch from three Java source snapshots.

Experimental CLI for Python 3.11+, Git and a local JDK for Java. Use JDK 17 for the examples. No model or API key is required.

## Install and check the toolchain

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install "backportx==0.2.0"
backportx setup --download --coverage
backportx doctor --verify --target-coverage "$VIRTUAL_ENV/share/backportx/coverage.json"
```

The setup command downloads pinned Java tools. See [offline setup and classpath preparation](https://github.com/loserqing/BackportX/blob/main/REFERENCE.md#first-run) and the [Gson walkthrough](https://github.com/loserqing/BackportX/blob/main/docs/gson.md).

## Verify an existing Java patch

Prepare a [verification.json file](https://github.com/loserqing/BackportX/blob/main/REFERENCE.md#external-patch-verification) pointing to the snapshots, historical test environment and coverage manifest. Use only trusted inputs in an isolated environment. The verifier executes Java code and tests with your permissions.

```sh
backportx verify --patch change.patch --config verification.json --out out/review --trust-tests --json
```

Version 0.2.0 supports Kotlin/JVM tests for Java changes. See [test requirements and gate evidence](https://github.com/loserqing/BackportX/blob/v0.2.0/docs/verification.md#kotlin-tests-for-java-patches).

The submitted diff is applied in an isolated Git index. Verification never substitutes a generated patch. Exit 0 with `accepted=true` means the configured checks passed. Exit 3 requires review and exit 4 indicates a blocked run. A passing test subset cannot establish full compatibility.

For a trusted Java patch, `--extract-minimal` can produce a smaller candidate for separate review. The submitted patch retains its own verdict and exit code. See the [verification guide](https://github.com/loserqing/BackportX/blob/v0.2.0/docs/verification.md) for the scope and limitations.

## Verify an existing Python patch

Use a separate environment with the project's trusted test dependencies. Prepare [three snapshots, test suites and a reference wheel](https://github.com/loserqing/BackportX/blob/v0.2.0/docs/python-verify.md). This preview runs without a JDK.

```sh
python -m pip install "backportx[python-verify]==0.2.0"
backportx verify --language python --patch change.patch --config python-review.json --out out/review --trust-tests --json
```

## Agent integration

The package includes the [Java backport verification skill](https://github.com/loserqing/BackportX/blob/main/skills/java-backport-verification/SKILL.md) in the interpreter's `share/backportx/skills` directory. [Register it in a maintenance project](https://github.com/loserqing/BackportX/blob/main/REFERENCE.md#agent-skill) for agent discovery.

[Repository](https://github.com/loserqing/BackportX) · [Evaluation and limitations](https://github.com/loserqing/BackportX/blob/main/EVALUATION.md) · [中文说明](https://github.com/loserqing/BackportX/blob/main/README.zh-CN.md)
