# BackportX

**Bring a Java fix to an older branch. See which behavior it changes.**

[Quick start](#quick-start) · [Verify an existing patch](#verify-an-existing-patch) · [Gson walkthrough](docs/gson.md) · [Architecture](#architecture) · [CLI reference](REFERENCE.md) · [Evaluation](EVALUATION.md) · [中文说明](README.zh-CN.md)

An upstream fix changes a method that your maintenance branch has already extended. A clean cherry-pick would tell you that the lines fit. Would callers of the old overload still get the result they depend on?

BackportX takes three source trees, drafts a patch and can run the upstream and legacy tests side by side. It leaves the target untouched. You get a diff to review and a report showing exactly which tests changed outcome.

**Experimental CLI** · Apache-2.0 · Python 3.11+ · Git · JDK 17 for the demo · No model required

![Local demo of a successful fix, a legacy regression and an already passing target](docs/demo.gif)

## Enable Java backport checks in Codex

From the root of a maintenance repository with Node.js and Git, review the [skill](skills/java-backport-verification/SKILL.md) and check for local customizations first. This noninteractive command copies the skill into the current project and records its source revision.

```sh
npx --yes skills@1.13.1 add loserqing/BackportX -s java-backport-verification -a codex -p --copy -y --no-telemetry
```

Review and commit `.agents/skills/java-backport-verification/` and `skills-lock.json` to share the workflow with your team. Start a fresh Codex session in the project. Try this with a trusted patch and [prepared test inputs](REFERENCE.md#external-patch-verification).

> Check change.patch for regressions and rollback behavior on the maintenance branch. Report missing evidence before recommending a merge.

The skill does not install the CLI or run tests when registered. With your permission the agent can install pinned wheels and Java tools on demand. [Restore or remove the skill](REFERENCE.md#agent-skill) · [Desktop plugin package](docs/codex-plugin.md) · [Privacy](PRIVACY.md)

## Install the CLI manually

Use Python 3.11+, Git and JDK 17. In an isolated environment, install a reviewed checkout with `python -m pip install .` or the published alpha with `python -m pip install "backportx==0.1.0a3"` from PyPI. For Git installs, pin the commit you reviewed.

```sh
backportx setup --download --coverage
backportx doctor --verify
backportx verify --help
```

## Quick start

Use Python 3.11+, Git and a JDK 17 on macOS or Linux. Check the interpreter first. If the default Python is older, use e.g. `python3.11 -m venv .venv`. Set `JAVA_HOME` if necessary. Start at the checkout root. These commands target this development checkout. The earlier Alpha release has its own instructions.

```sh
python3 --version
javac -version
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
backportx setup --download
backportx doctor --verify
```

Setup downloads pinned japicmp and JUnit Console JARs into the active Python environment. [Offline setup and troubleshooting](REFERENCE.md#first-run). Review the [demo](examples/demo.py) before running it. It compiles and executes local Java fixtures with your permissions.

```sh
python examples/demo.py
backportx show out/demo/conflict
```

For a second run add `--out out/second` to the demo command. **Try a real change next** with the [Gson walkthrough](docs/gson.md). It includes public inputs, the generated environment and a review decision even though all selected tests pass.

## Verify an existing patch

If you already have a Java backport from a maintainer or coding agent, use the CLI to evaluate that exact diff. Prepare the [verification inputs](REFERENCE.md#external-patch-verification) first. Only run trusted code in an isolated environment.

```sh
backportx verify --patch change.patch --config verification.json \
  --out out/review --trust-tests --json
```

The verifier applies the diff in a temporary Git index. It runs no repair loop or model. Check both the exit code and the JSON decision. Exit 0 with `accepted: true` means the configured evidence passed. Exit 3 requires review. Exit 4 means verification was blocked. A coverage gap can hold a patch even when the target test passes.

## One change, three outcomes

The upstream author wants a reversed interval to have length zero. The older branch also exposes `length(int end)`. BackportX keeps that overload and changes the two-argument method.

```diff
 public static int length(int end) { return length(0, end); }
 public static int length(int start, int end) {
-    return end - start;
+    return Math.max(0, end - start);
 }
```

| Case | What happens on the maintenance branch | CLI verdict |
| --- | --- | --- |
| `fix` | `length(5, 2)` changes from −3 to 0. Both legacy tests stay green. | `FIX_EVIDENCE` |
| `conflict` | The same patch fixes the upstream assertion. A legacy caller relies on −3 to tell direction. | `LEGACY_CONFLICT` |
| `already` | The target already returns 0. Its source still differs from upstream. Assessment stops before writing a patch. | `TARGETS_ALREADY_PASS` |

Open `out/demo/fix/candidate.patch` and compare `out/demo/{fix,conflict}/report.json`. Both reports show the same fixed assertion under `checks.focus.fixed`. Only the second lists a failure under `checks.legacy.regressions`. A maintainer has to decide whether changing that behavior is acceptable.

The demo succeeds when all three verdicts match. **Only the first patch passes the example's checks.** [Read the evidence and reproduce each case](examples/README.md).

## Try your own change

**Have three module checkouts?** Build the old branch first. In a separate work directory point init at the before, after and old module roots. It can find Maven or Gradle class directories and a single changed test with counterparts in all three versions.

```sh
backportx init --before ../upstream-before --after ../upstream-after --target ../maintenance
backportx doctor --verify environment.json
```

Inspect the generated config, then use the printed command only after reviewing the inputs. For an old JAR, multiple tests or extra dependencies, see [input selection](REFERENCE.md#first-run). No tests run during init. Use `backportx show OUTPUT_DIR` to revisit any result. Adding `--summary` to port changes terminal output only. The default JSON, report and exit codes stay the same.

**Only have sources?** Generate a draft first.

Start with production source directories for one upstream change and the older branch. Keep matching package paths. Choose an output directory that does not yet exist.

```sh
backportx port --before upstream-before --after upstream-after \
  --target maintenance --out out/draft
```

A draft can exit successfully with `REVIEW`. Check `report.json` before using a patch. To verify, supply a matching old binary, dependencies and JUnit tests in an [environment file](REFERENCE.md#verify-against-a-legacy-environment).

```sh
backportx port --before upstream-before --after upstream-after \
  --target maintenance --out out/verified \
  --verify environment.json --trust-tests
```

Use `--trust-tests` only with reviewed inputs in an isolated workspace. The CLI has no built-in OS sandbox. Keep reports private and run the project's complete CI before merging. [Execution and data handling](SECURITY.md)

For a local repair attempt with frozen tests, see [offline repair and diagnostics](REFERENCE.md#offline-repair-and-diagnostics). The CLI can stop for review when a fix breaks an existing caller.

## Architecture

![Java backport workflow from source snapshots through independent verification, bounded repair and review](docs/architecture.png)

[Open the vector diagram](docs/architecture.svg) · [Follow the workflow in the source](docs/architecture.md)

The diagram shows the optional repair workflow. A normal draft runs locally. With verification enabled, the CLI compares old and candidate behavior using the same selected tests. Historical repair adds a second check against the old environment.

In the combined repair mode, DeepSeek can inspect selected methods and propose edits. Local tools constrain the scope and the verifier makes the decision. The model cannot change the acceptance tests. Model access is opt-in and sends selected code outside your environment.

## How far does it get?

A previous development replay compiled 30 of 48 known changes and passed strict checks on 8. A later run of the revised repair loop on five selected hard cases produced **zero new strict passes**. Those runs used different builds and answer different questions. Neither estimates success on a new project.

Use BackportX when you have a known upstream change, a reproducible old classpath and tests worth preserving. Multi-module builds, generated sources and undocumented caller expectations still need maintainer input.

[Results and limitations](EVALUATION.md) · [Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Third-party tools](THIRD_PARTY.md) · [License](LICENSE)
