# BackportX

**Independent backport verification for coding agents and maintainers.**

A coding agent can make the upstream test pass and still break an older caller. Give `backportx verify` the exact patch, the upstream change and the maintenance branch’s test inputs. It checks the fix, replays old behavior and rolls the change back to see whether the failure returns. **Verify makes no model calls.**

[Quick start](#quick-start) · [Agent integration](#verify-an-existing-patch) · [Behavior contracts](#behavior-contracts-and-api-mapping) · [Architecture](#architecture) · [CLI reference](REFERENCE.md) · [中文说明](README.zh-CN.md)

## One patch, two decisions

An upstream fix changes `length(5, 2)` from `-3` to `0`. An older caller uses the sign to tell which way the interval runs. The [Java fixtures](examples/strict/check.py) submit the same diff twice with different legacy tests.

| Evidence | Ordinary intervals | A caller relies on direction |
| --- | --- | --- |
| Upstream assertion | Passes | Passes |
| Legacy tests | All pass | [`callersRelyOnDirection()`](examples/tests/SignedRangeTest.java) fails |
| Verify result | **PASS** · `FIX_EVIDENCE` | **HOLD** · `LEGACY_CONFLICT` |

The report names the affected test. An agent can use that evidence to revise its patch. If the two requirements genuinely conflict, the maintainer decides which behavior the branch must preserve.

## Behavior contracts and API mapping

**Available from this checkout.** A [behavior contract](examples/behavior/range.json) records what should change and what should stay the same. For example, a reversed interval should return zero while a forward interval should keep its old length.

1. An agent or maintainer proposes inputs and expected outcomes. `backportx bind` derives an API mapping from upstream and maintenance source and test snapshots without reading the candidate patch.
2. A maintainer reviews the entry point, arguments and call sites and pins the mapping digest independently. Ambiguous mappings stop discovery.
3. `backportx verify` checks the mapping again. Only after the original checks pass does it add JUnit or pytest cases. Extra cases cannot override an existing failure.

[Contract guide and CLI commands](docs/behavior-contract.md) · [Java and Python replay](examples/behavior/replay.py)

## Architecture

![An agent submits a diff. BackportX checks the baseline, candidate and rollback. CI reads the exit code and maintainers review the evidence.](docs/architecture.png)

[Open the SVG](docs/architecture.svg) · [Trace the checks in source](docs/architecture.md) · [How strict verification works](docs/verification.md)

## Quick start

For behavior contracts and automatic mapping, install from the checkout below. The published [BackportX 0.2.0](https://pypi.org/project/backportx/0.2.0/) includes the verification gate, [Kotlin/JVM tests for Java patches](docs/verification.md#kotlin-tests-for-java-patches) and [exception recovery evidence](docs/verification.md#exception-recovery-and-the-required-check). Install with `python -m pip install "backportx==0.2.0"` for Java. Check the version pinned by your agent skill before use.

The example below exercises both adapters on macOS or Linux with Python 3.11 or 3.12, Git and JDK 17. Start at the checkout root. Review the [fixtures](examples/strict/) before running them. Use an isolated environment because tests and builds run with your permissions.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[python-verify,behavior]' 'wheel==0.48.0'
backportx setup --download --coverage
backportx doctor --verify
python examples/strict/check.py --out out/strict
python examples/behavior/behavior.py examples/behavior/range.json
```

The last command prints the contract plan without running project code. To exercise the mappings end to end, run `python examples/behavior/discovery.py`.

Compare `out/strict/java/fixed-1.json` and `out/strict/java/conflict-1.json`. The patch hashes match. The second report lists the broken caller under `legacy_regressions`. The runner succeeds when **both** decisions match expectations. Use a fresh output path for another run.

[Offline setup](REFERENCE.md#first-run) · [Expected results](docs/verification.md#strict-sample-suite) · [Gson walkthrough](docs/gson.md) · [Earlier drafting demo](examples/README.md)

## Verify an existing patch

Have your agent produce a production diff against the untouched maintenance version. Keep the reference artifacts, test selection and verification config under project control. The verifier can only check behavior represented in those inputs.

| Project | Required inputs |
| --- | --- |
| [Java](REFERENCE.md#external-patch-verification) | Upstream before/after and target sources or Git revisions, old classpath, reference JAR, JUnit tests and coverage tools. Kotlin test sources require a trusted compiler. |
| [Python preview](docs/python-verify.md) | Three source snapshots, trusted pure Python wheel and SHA-256, pytest suites and pinned dependencies. No JDK required. |

Separate the upstream tests before the fix (`control`), the tests after it (`focus`) and the maintenance branch’s own tests (`legacy`). Prepare [verification.json](REFERENCE.md#snapshot-mode). Run only trusted code in an isolated workspace with a fresh output directory outside the inputs.

```sh
backportx verify --patch change.patch --config verification.json \
  --out out/review --trust-tests --json
```

Use `--language python` with a [Python config](docs/python-verify.md#inputs). For Java-only setups, install with `python -m pip install .` and keep the Java setup step above.

| Exit | Gate | Action |
| --- | --- | --- |
| 0 | PASS | Confirm `accepted=true` and the patch digest. Review the diff and run downstream CI. |
| 3 | HOLD | Read `verdict`, `legacy_regressions` and `blockers`. Distinguish an observed regression from missing proof. |
| 4 | HOLD | Inspect `reason`. Correct the inputs or environment before a new run. |

Use the full `report.json` for investigation. A verified exception recovery can coexist with HOLD when an assertion or rollback obligation remains unproven.

**For CI**, run the verifier independently on the submitted diff in a trusted job. Pin its digest with `--require-patch-sha256`, propagate the process exit code and make the job a required check. A model recommendation or a copied JSON report cannot substitute for that run. BackportX never merges or releases code. [CI example and trust boundary](docs/verification.md#exception-recovery-and-the-required-check)

## Enable Java backport checks in Codex

From a maintenance repository with Node.js and Git, review the [skill](skills/java-backport-verification/SKILL.md) and back up any local customizations before using this noninteractive install.

```sh
npx --yes skills@1.13.1 add loserqing/BackportX -s java-backport-verification -a codex -p --copy -y --no-telemetry
```

Review `.agents/skills/java-backport-verification/` and `skills-lock.json`. Start a fresh session in that repository with trusted inputs and a provisioned CLI. A sample request follows.

> Verify change.patch against verification.json. Report the exit code, patch digest, broken callers and missing evidence. Keep your recommendation separate from the verifier’s decision. Do not merge.

Registration only installs the skill. Other agents can invoke the same CLI directly. [Skill setup and removal](REFERENCE.md#agent-skill) · [Desktop plugin](docs/codex-plugin.md) · [Privacy](PRIVACY.md)

## Evidence and limits

In a local WorkBuddy trial on two AssertJ backports, both historical builds reproduced the expected 790 top-level classes. The agent recommended merging [one patch](https://github.com/assertj/assertj/commit/41ff02509327ffb5757156135991ed3bc041f979) after a successful reproduction. Verify held it because the migrated test fixture failed to compile and method rollback was incomplete. The [second patch](https://github.com/assertj/assertj/commit/0cd10ee6e502ea10961413bd27f242817906a14b) resolved two exceptions, but lacked assertion-level evidence. **Neither cleared the strict gate.**

In a separate [six-patch evaluation](EVALUATION.md#independent-verification-of-maintainer-patches), four maintainer backports passed twice. All six negative fixtures were held or blocked. These small, selected studies do not estimate repair success on a new project.

## Try your own change

Java maintainers can also [prepare inputs with init](REFERENCE.md#prepare-a-verification-run) or [draft a patch with port](REFERENCE.md#bring-a-change). Optional [model-assisted repair](REFERENCE.md#optional-deepseek-agent) can send selected code to a model provider. It is separate from `verify`. A successful draft command alone gives no acceptance decision.

[Evaluation](EVALUATION.md) · [Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Third-party tools](THIRD_PARTY.md) · [Apache-2.0](LICENSE)
