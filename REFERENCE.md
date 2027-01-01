# BackportX CLI reference

## First run

Run these commands from an activated virtual environment after installing this checkout or its matching wheel. Example scripts require the source tree. The new commands are not part of the original v0.1.0a2 release.

| Goal | Command |
| --- | --- |
| Install pinned japicmp 0.23.1 and JUnit Console 1.11.4 | `backportx setup --download` |
| Include JaCoCo 0.8.13 for historical checks | `backportx setup --download --coverage` |
| Use local files instead | `backportx setup --from-dir DIR [--coverage]` |
| Check verification tools without starting tests | `backportx doctor --verify` |
| Check config paths and tools | `backportx doctor --verify environment.json` |
| Read a report without rerunning anything | `backportx show out/verified` |

Offline filenames are `japicmp.jar` (fat JAR), `junit.jar` (standalone), plus `jacocoagent.jar` (runtime) and `jacococli.jar` (nodeps) with coverage. [Pinned artifacts](src/backportx/setup_tools.py) install under the active interpreter's `share/backportx`. Different existing content is never replaced. Check any `BACKPORTX_JAPICMP` override before troubleshooting. Plain doctor still reports tool paths as JSON. With `--verify`, missing verification tools cause exit 4.

For `--target-coverage` use `"$VIRTUAL_ENV/share/backportx/coverage.json"` after setup with coverage. To check a manifest, pass `--target-coverage FILE` to doctor alongside `--verify CONFIG`. The advanced `tools/evidence.json` paths below are examples. For `--evidence` including PIT, prepare [the full manifest](HISTORY.md#可选工具安装) separately.

### Prepare a verification run

Use a new work directory outside the source roots. For a trusted single module with standard `src/main/java` and `src/test/java` layouts, build the unmodified target first.

```sh
backportx init --before ../before --after ../after --target ../old \
  --config environment.json --out out/verified
```

- Choose exactly one existing `target/classes` or `build/classes/java/main` automatically, or specify `--classes OLD.jar` or a compiled directory. The CLI checks that affected classes exist in that binary. It cannot establish which source commit produced the binary.
- Add `--dependency PATH` repeatedly or `--classpath-file FILE` for a single colon-separated line (paths relative to FILE). Keep the old binary and JUnit separate. Supply reviewed dependencies only. Use `--junit PATH` for an existing Console standalone JAR.
- When precisely one Java test ending in Test, Tests or TestCase changes at the same path, init selects the corresponding file in all three versions. This is a focused selection. Inspect the files before proceeding. Otherwise give explicit `--focus NEW_TEST --legacy OLD_TEST --control BEFORE_TEST` (repeat flags for more files). Plain production directories always require explicit test paths. Omit control only if you accept limited attribution in basic verification.
- Use `--historical-acceptance` to include stricter checks in the printed command. This requires control tests and setup with coverage. Init never grants trust, runs a build or executes tests. Review the config and the printed command, then run it from the same directory. Adjust optional sources, support and resources in the JSON when needed.
- `port --summary` changes terminal presentation only. The exit code and JSON report still come from the verifier. `show` exits 0 when it successfully reads a report, even for a rejected candidate. Use the port decision for automation. If a test fails compilation, check the first diagnostic and the full log. Never reuse an output directory.

[Reproduce the Gson change end to end](docs/gson.md).

## External patch verification

For [optional native behavior tests](docs/behavior-contract.md#native-bindings),
install the `behavior` extra and pass `--behavior proposal.json --binding approved.json`.
For snapshot repairs, [generate a reviewable mapping](docs/behavior-contract.md#api-binding-discovery)
with `backportx bind`. After independent review, replace `--binding approved.json`
with `--auto-bind --require-mapping-sha256 "$APPROVED_MAPPING_SHA256"`.
Verify checks the unmodified suite first. The binding must independently pin
the approved proposal digest. Only reviewed project inputs may be executed.

Java is the default. Use `--language python` for [Python snapshot verification](docs/python-verify.md). Both adapters follow the [same verification workflow](docs/verification.md) and return `backportx.verify/v1`. The Java input formats below apply to Java only.

Use 0.1.0a3 or later for a **pre-existing Java production diff**. First set up coverage with `backportx setup --download --coverage`. Prepare the old branch's classes, dependencies, trusted upstream focus/control tests and old legacy tests as in [Prepare a verification run](#prepare-a-verification-run). Include the full old test source root in `sources` for historical reconstruction. Use `backportx doctor --verify environment.json --target-coverage PATH` to check tools. Run only trusted inputs in isolation. Executing the patch and tests grants them your process permissions.

### Snapshot mode

In a separate review directory, save this as `verification.json`. Replace the paths with your own. All five values are required, relative to this file or absolute. Use the actual path to the coverage manifest installed in the active Python environment. The JSON reader does not expand shell variables.

```json
{
  "before": "../upstream-before/src/main/java",
  "after": "../upstream-after/src/main/java",
  "target": "../maintenance/src/main/java",
  "environment": "environment.json",
  "target_coverage": "../.venv/share/backportx/coverage.json"
}
```

The three snapshot inputs also accept JSON maps of Java paths to UTF-8 source strings. Paths in the submitted diff must match the target snapshot after stripping the first path component. For the layout above, expect paths like `a/com/example/Parser.java`. Generate a diff from an edited copy with Git's `--relative` option from the production source root. Keep the target input clean.

```sh
backportx verify --config verification.json --patch change.patch \
  --out out/review --trust-tests --json
```

For Java modules that rely on Maven or Gradle to generate or package classes, add
`--native-build build.json` to opt into a [native historical build](docs/verification.md#native-java-history-builds).
This runs trusted project scripts in a temporary copy and requires a prepared offline cache.
The external patch, reference JAR and independent checks are still required.

For a Java source snapshot with a trusted, [locked dependency pool](#optional-maven-runtime-dependencies),
add `--build-deps deps/classpath.lock.json` to `verify`. This enables
[offline compiler dependency recovery](docs/verification.md#historical-compile-dependencies)
only for the historical rebuild. For missing source sets, see
[restoring an incomplete historical source tree](docs/verification.md#restoring-an-incomplete-historical-source-tree)
with `--restore-build restore.json`. These two options and `--native-build`
are mutually exclusive.

For Kotlin/JVM JUnit tests in Java verification, supply a trusted
`kotlin_compiler` classpath. See [Kotlin tests for Java patches](docs/verification.md#kotlin-tests-for-java-patches).

### Local Git mode

For a repository-root patch, keep only `environment` and `target_coverage` in the config. In a local repository containing both revisions run:

```sh
backportx verify --upstream "$FIX_COMMIT" --target "$MAINTENANCE_BASE" \
  --patch change.patch --config verification.json --out out/review --trust-tests --json
```

The upstream revision must have one parent. The target is the unmodified base of the submitted patch. Git reads local blobs without switching branches. Supply matching old binaries, historical sources and tests separately. Use snapshot mode for nonstandard layouts. The CLI does not fetch missing objects.

### Decision contract

Both Java modes require a new output directory. The verifier applies the submitted diff in a temporary Git index and checks that reversing it restores the original source bytes. Scope is limited to edits of existing, aligned production Java files. File additions, renames, test edits and mode changes are unsupported. Removing an indexed legacy member blocks verification at preflight, with a narrow exception for [upstream-confirmed private implementation changes](docs/verification.md#exception-recovery-and-the-required-check). Those may proceed to compatibility and behavior checks but still require review. A scope refusal makes no claim about runtime compatibility.

For Java tests that enumerate reflected methods, see [runtime evidence and the extra default JVM check](docs/verification.md#reflection-order-in-forked-tests). A `RUNTIME_REVIEW` verdict blocks acceptance.

The command enables semantic assessment, coverage, historical acceptance, historical audit and evidence completion. It never substitutes a different patch for the submitted one or calls a model. With the optional Java flag `--extract-minimal`, it can write and independently check one [method-level reduction](docs/verification.md#one-method-level-reduction). The exit code and top-level verdict still describe the submitted patch. Assessment can stop early if the target already satisfies the tests. Do not infer that an untested submission is safe.

With `--json`, read the single stdout object even on a nonzero result. Command syntax errors use argparse exit 2. Treat malformed output or a missing report as inconclusive. Omit `--json` for a human summary.

| Field | Meaning |
| --- | --- |
| `schema` | `backportx.verify/v1`. Consumers should ignore unknown fields. |
| `gate` (source checkout) | `decision` is PASS or HOLD. `exit_code` and `patch_sha256` bind the decision to the run. `merge_authorized` is always false. Use [a trusted CI run](docs/verification.md#exception-recovery-and-the-required-check) with `--require-patch-sha256` to pin the expected input. |
| `runtime_contract` (Java, when applicable) | Evidence for exception recovery only. VERIFIED here cannot override a top-level HOLD. |
| `verdict`, `accepted` | Require both exit 0 and true for acceptance. Exit 3 needs review. Exit 4 indicates a blocked verification. |
| `patch_sha256`, `candidate` | SHA-256 of the submitted bytes and digest of the candidate source map. The normalized candidate.patch may have different diff headers. |
| `observations_sha256` | SHA-256 of `observations.json` when available. Compare [repeated runs](docs/verification.md#repeating-verification) on the same inputs and runtime. |
| `compiled`, `target_fixes`, `rollback` | Candidate build result, fixed target test IDs and full rollback evidence. Null means unavailable. |
| `legacy_regressions`, `audit_regressions` | Old test regressions and audit findings by group. Absence of observations cannot establish completeness. |
| `acceptance`, `audit`, `blockers` | Historical decisions and unmet checks. Avoid classifying an unavailable build as a behavioral failure. |
| `reason`, `next_step`, `report` | Diagnostic, suggested action, and full report path when produced. |
| `recovery` | Optional `action`, `message` and `retry_unchanged` fields. A false value tells the caller to stop repeating the same run. Missing advice does not authorize a retry. |

For `CHECK_OUTPUT_PATH`, preserve the existing output and select a fresh path. For `CHECK_WORKSPACE_COLLISION`, inspect the internal collision before starting another run. For `CHECK_REQUIRED_PATH`, check the named input or executable. For `REVIEW_HISTORICAL_EVIDENCE`, keep the original review decision and inspect `historical_audit`. Record any run with different dependencies separately. These hints never override the exit code or the acceptance checks.

### Agent skill

Use the [one-command install](README.md#enable-java-backport-checks-in-codex) from a clean maintenance repository root. The Skills CLI version is pinned. The first install resolves the repository revision at install time. Review the actual commit and files before sharing. Preserve any edits to an existing skill before using the noninteractive command.

For a lock-only checkout, restore the recorded versions from that repository root. Review **all** Codex skills in the lock first. Restore can install more than one.

```sh
npx --yes skills@1.13.1 install -a codex --frozen-lockfile
```

To undo a project installation, revert the installation commit or remove just the added skill directory and its matching entry under `skills` in `skills-lock.json`. Preserve unrelated skills. Restart the session. Existing Python environments and verification artifacts are independent.

#### Manual copy and CLI provenance

Review the entire skill directory, including [the wheel lock](skills/java-backport-verification/requirements.txt), before enabling it. Use the directory from this checkout for the current instructions. The skill bundled inside a distribution pins a previously published wheel. For the latest reviewed wheel lock, use the skill from the main branch. Preserve local customizations when copying into the **maintenance project**.

```sh
: "${PROJECT:?Set PROJECT to the maintenance repository root}"
# Codex
mkdir -p "$PROJECT/.agents/skills"
cp -R skills/java-backport-verification "$PROJECT/.agents/skills/"

# Claude Code
mkdir -p "$PROJECT/.claude/skills"
cp -R skills/java-backport-verification "$PROJECT/.claude/skills/"
```

For a new CLI installation, use a fresh Python 3.11+ virtual environment and the reviewed lock alongside SKILL.md. From the BackportX checkout run

```sh
python -I -m pip --isolated install --index-url https://pypi.org/simple --only-binary=:all: --require-hashes -r skills/java-backport-verification/requirements.txt
```

The lock targets a published CLI, independently of the development version. If there is no matching wheel, stop and report the unsupported platform. Keep the reviewed skill directory intact. The CLI installation does not update it.

When updating the lock, verify the BackportX wheel with [PyPI attestations](https://docs.pypi.org/attestations/consuming-attestations/) before accepting its digest. Use a trusted installation of `pypi-attestations` and the exact wheel URL from the selected PyPI release.

```sh
pypi-attestations verify pypi --repository https://github.com/loserqing/BackportX "$WHEEL_URL"
```

Check the publisher workflow, source commit and release against the approved build. Review dependency versions and include only approved wheel hashes. The install command checks the locked bytes. It relies on the integrity of the reviewed lock and does not re-verify signatures at runtime.

Start a fresh project session. A suitable task is “Verify this Java backport against the old branch, including regression and rollback evidence.” Automatic selection depends on the client and project. Installing the Python package alone does not register the skill. No global agent settings are changed.

## Advanced options

Use `port --assess-only --verify env.json --trust-tests` with the usual source and output arguments to assess a trusted classpath baseline without a model. An exact postimage and an already green baseline are separate outcomes. Both stop automatic repair without accepting a patch. See [applicability](HISTORY.md#补丁适用性与继承测试).

For trusted sources, add `--semantic-assessment --target-coverage tools/evidence.json` to replay selected tests on the upstream before, upstream after and legacy implementations. These observations never authorize delivery.

BackportX 0.2.0 · [Historical single-module rebuilds and test controls (Chinese)](HISTORY.md). The evaluation table describes the earlier alpha.

**A Java backport assistant for maintainers of older release branches.** Generate a reviewable patch from an upstream change, preserve local declarations and run the result against old binaries and independent JUnit suites.

Experimental CLI · Apache-2.0 · Python 3.11+ · Git · JDK 17+ for verification

[中文说明](README.zh-CN.md) · [Evaluation and limitations](EVALUATION.md) · [Handling code and reports](SECURITY.md)

## Try it in a fresh checkout

On macOS or Linux, from the root of the project, install into a virtual environment. Set JAVA_HOME if your JDK is outside PATH.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python tools/install_japicmp.py
backportx doctor
backportx port --before examples/before --after examples/after \
  --target examples/target --out out/draft
cat out/draft/candidate.patch
```

The example clamps a reversed interval to zero. The old branch has an extra overload that must remain callable. Inspect the diff. Your target checkout stays untouched. Each run requires a new output directory outside the input directories.

To run the full example, provide a local JUnit Platform Console standalone 1.11.4 JAR. The example builds the old class, runs regression tests and checks that the changed behavior goes from failing to passing.

```sh
python examples/test_run.py /path/to/junit-platform-console-standalone-1.11.4.jar
python examples/test_overloads.py /path/to/junit-platform-console-standalone-1.11.4.jar
python examples/test_values.py /path/to/junit-platform-console-standalone-1.11.4.jar
python -m unittest discover -s tests
```

## Bring a change

Point `--before` and `--after` at the upstream production source trees immediately before and after a single change. Supply the older tree under `--target`. Use directories with matching relative paths or UTF-8 JSON objects mapping relative Java paths to source strings. Keep tests in separate trees. Exclude generated code and use one module when different modules declare duplicate types.

- The tool aligns Java members by owner and signature. It can follow some moved files and uniquely matched renamed classes. It preserves target declarations, attempts a three-way merge for divergent bodies and reports conflicts.
- Repeat `--prerequisite PRE POST` for trusted earlier changes, up to 32. Inspect the selected order and dependency evidence in `plan.json`. Package resolution, overload inference and nested type support are conservative. Review new members and imports. See `dependencies.json` for per-call API differences, applied mappings and inferred providers. Arity-only alternatives are hints. By default, missing helpers are resolved from supplied inputs only.
- For trusted classpath builds, opt into local prerequisite resolution with `--history REPO --upstream-base BEFORE_SHA --target-rev OLD_SHA` and `--verify CONFIG --trust-tests`. Use full commit IDs and exact Git-relative paths. The old commit must be an ancestor of the before commit. History mode can compile and run code from the local repository, including test helpers. It uses Git, javac and the existing Java parser to project candidate dependencies and check file necessity. Automatic migration requires review by default.
- Use `--isolate-targets` with trusted classpath verification to replay changed tests and revert individual method bodies. Migration runs this diagnostic automatically. `intent/result.json` separates assertion changes from runtime errors. It cannot promote a candidate to accepted. See [scope and limits](HISTORY.md#自动定位前置提交与独立验收).
- The optional `--target-coverage tools/evidence.json` reuses the pinned JaCoCo agent and CLI lock for isolated JUnit tests. Inspect `intent/effectiveness.json` for execution and rollback results. The test projection runs separately against the old fixture. Review `intent/migration.json` and, when exported, `intent/migration/tests.patch` relative to the original test source root. These diagnostics do not replace strict verification.
- Opt into a stricter gate with `--historical-acceptance --target-coverage tools/evidence.json`. Supply legacy, control and focus suites. The gate freezes the old baseline before generating a candidate and replays individual method reversions under the historical fixture. Existing failures still block acceptance. See `acceptance/decision.json` and [scope](HISTORY.md#历史版本交付验收).
- Add `--historical-audit` to the classpath gate above to build an independent local reference, repeat historical tests and check prerequisite changes separately. This executes additional trusted tests. Only a fully verified existing provider with a clean audit can clear the prerequisite review. All other checks remain mandatory. Before freezing, javac selects missing static test helpers, their overloaded callees and constants. Only validated copies with stable bindings can join the original suite. Full tests compiled using upstream API symbols are diagnostic only. See [setup and verdicts](HISTORY.md#历史环境与专项回归).
- With trusted history and locked ASM libraries, missing production accessors may yield a separate review patch in api-migration/. Only direct reads and bounded extractions with a matching historical consumer qualify. This experiment cannot promote a failed candidate.
- Historical auditing also freezes [production conditions](HISTORY.md#跨版本条件提取) before repair. Inspect `conditions.json` for unmatched parameter checks, exception behavior, return paths and legacy defaults.
- Add `--repair` to trusted offline classpath verification for one production-only scope revision. It enables historical acceptance. Inspect `repair.json`, `initial/` and, when generated, `revision/`. Only a revision passing both gates can replace the initial patch. A patch file alone does not indicate acceptance.
- For GPT proposals, use `--gpt-agent --model gpt-6.3-astra` with trusted classpath verification and a coverage manifest. This requires a signed-in Codex CLI and opts in to sending selected production code to that provider. Optionally add `--structured-feedback` for categorized outcome transitions. See [provider operation and limits](HISTORY.md#使用-gpt-提案).
- For bounded semantic repair before and after the first verified draft, combine `--deepseek-agent --repair --target-coverage tools/evidence.json --verify environment.json --trust-tests`. This opts into historical auditing and sends selected production methods, prior proposals, outcome counts and blocker categories to DeepSeek. Use only approved production inputs. Inspect `initial/feasibility.json`, `semantic.json` and the final `report.json`. A diagnostic draft can remain on disk with `accepted: false`. DeepSeek receives the production task and categorized behavior changes directly. It can inspect symbols and call dependencies, propose edits or stop. The integrated loop allows four requests including reads and at most two proposals. A pending rollback check remains a delivery blocker. See [the combined workflow](HISTORY.md#联合语义修复).
- Use `--deepseek-repair` instead of `--repair` for one optional proposal after initial verification. It requires DEEPSEEK_API_KEY. Only use it for shareable production code. The client receives production method context and aggregate counts and can propose only a replacement body. The host determines scope using javac, pinned Git history and withdrawal checks. Both acceptance gates remain mandatory. See [scope and limits](HISTORY.md#deepseek-语义修订).
- Add `--deepseek-feedback` to that mode to enable historical auditing and allow one extra request for an isolated conflict between the old and new checks. It can only select a locally derived caller precondition or abstain. All prior verification gates remain in effect. See [data and limits](HISTORY.md#行为归因反馈修订).
- To evaluate up to three compiler-checked combinations instead of one feedback choice, use `--deepseek-repair --deepseek-strategies`. The model nominates plans. Inspect prerequisite.json separately from the final verdict. See [scope and data sent](HISTORY.md#多策略组合修复).
- By default there are no model requests. With `--deepseek` and `DEEPSEEK_API_KEY` supplied through the environment, a conflict may send changed declarations, related type context, dependency evidence and upstream additions to DeepSeek. Use only with code approved for external processing. Override the model with `--model`. The response is limited to method bodies. No test results are sent.
- A successful generation emits `candidate.patch`, `plan.json` and `report.json`. Treat any result as a proposal. The port command leaves commits, merges and deployment to the maintainer.

## Verify against a legacy environment

Build the unmodified old version first. Create an environment JSON with paths relative to the config file. List the old application JAR or classes directory first, followed by all needed runtime dependencies and the JUnit console JAR. Use compatible upstream test files under `focus` and old test files under `legacy`.

```json
{
  "release": 8,
  "classpath": ["old.jar", "junit-platform-console-standalone-1.11.4.jar"],
  "legacy": ["old-tests/LegacyTest.java"],
  "focus": ["new-tests/FocusTest.java"],
  "sources": ["old-tests"],
  "resources": ["test-resources"],
  "support": []
}
```

```sh
backportx port --before before --after after --target older \
  --out verified --verify environment.json --trust-tests
```

The last flag explicitly enables running trusted project code locally. Review the code before executing it. The CLI provides no OS isolation. Run untrusted inputs in an independently managed isolated environment.

Use `sources` for auxiliary test source roots and `support` for additional test-only Java files. JUnit listeners declared in test resources can be compiled from these roots. For Mockito environments that require explicit instrumentation, `byte_buddy_agent` can point to a trusted Byte Buddy agent JAR already on the classpath. Omit optional lists you do not use. Inputs are fingerprinted during verification.

The verifier uses javac for symbol binding, compiles a class overlay, checks source and binary compatibility of the affected public and protected API with japicmp, runs upstream tests on the old and candidate classpaths, and runs the old test bytecode against each. It does not reconstruct an entire Maven or Gradle build. You are responsible for matching the old binary to the supplied source and running the project's complete CI. Coverage of other modules, reflection, serialization, generated sources and downstream clients remains unknown.

Verification requires the SHA-256 pinned japicmp 0.23.1 fat JAR. The setup script downloads it from Maven Central. For offline setup run `python tools/install_japicmp.py /path/to/japicmp-0.23.1-jar-with-dependencies.jar` instead, or set `BACKPORTX_JAPICMP` to the verified JAR path. Diff-only generation needs no JAR.

### Optional Maven runtime dependencies

Resolve fixed coordinates with Maven 3.9.x and its bundled Resolver 1.9.x. Use a populated local repository or explicitly allow Maven Central with `--online`.

```bash
backportx resolve --maven-home /path/to/apache-maven-3.9.11 --repository "$HOME/.m2/repository" --out deps io.netty:netty-transport:4.1.107.Final
```

Add `"classpath_lock": "deps/classpath.lock.json"` to the verification JSON. Locked runtime artifacts precede manual entries. Keep JUnit and other test dependencies in `classpath`. The lock records machine-local absolute paths and hashes. Regenerate it when moving the cache. This step does not execute Maven plugins.

Set `release` for production compilation and `target_jvm` to the oldest required runtime if known. A class file version increase without a declared runtime requires review. Tests still run on the host JDK. Validate with the actual deployment JVM separately.

## Interpret the result

| Exit | Status | Meaning |
|---|---|---|
| 0 | REVIEW | Patch generated without verification |
| 0 | FIX_EVIDENCE | At least one previously failing assertion now passes, selected suites and API checks passed, no changed skip set |
| 0 | API_EVIDENCE | Every new method has a matching old-runtime missing-method error and a passing assertion on the candidate. All selected suites and compatibility checks passed. |
| 3 | TARGETS_ALREADY_PASS, ALREADY_APPLIED or other assessment stops | Inspect applicability.json. A passing baseline alone does not establish source equality. |
| 3 | JVM_REVIEW, JVM_INCOMPATIBLE | Bytecode version increased without a declared JVM, or exceeds the deployment target |
| 3 | API_DRIFT_REVIEW, API_UNVERIFIED, CONTRACT_REVIEW | Shared failure signatures, insufficient evidence or unresolved [mixed contracts](docs/verification.md#mixed-java-contracts) require review |
| 3 | RUNTIME_DELTA, NO_DELTA, BASELINE_NOT_COMPILABLE | An exception disappeared, no failure distinguished the versions, or upstream tests did not compile on the old binary |
| 3 | LEGACY_CONFLICT, FOCUS_FAILED, API_REVIEW or other verification stops | Review the report, failing IDs, and logs before proceeding |
| 4 | BLOCKED | Invalid input, unresolved mapping, model refusal, or environment error |

For automation require `report.json` to contain `"accepted": true` and check the process exit code. Exit zero alone also covers diff-only generation. A passing test suite cannot establish general correctness or production readiness. This alpha does not certify security fixes.


The CLI records its upstream classification in contract.json before testing. Pure additions of externally visible Java methods use identical test bytecode on both runtimes. See candidate/api-proof.json for per-method evidence. For indirect assertions the verifier can compile isolated variants, change an individual return value or suppress a void body and rerun the original test bytecode. A second variant can omit a single overload when an earlier missing call masked it. A clean control rerun checks stability. Unresolved groups, unsupported result types and more than eight pending methods require review. Use repeatable tests in isolation. Prior benchmark tables use their original rules.


Complex return values use a bounded copy control before changing one supported leaf. Value checks cover selected arrays, JDK containers, public records and simple immutable value classes. Missing-method checks can omit one compiled method from a separate class copy while keeping callers intact. See [runtime checks and limitations](HISTORY.md). These checks only assess evidence for the supplied change.

### Additional verification tools

Omitting both target settings, or specifying `"release":"auto"`, infers a single compilation target from the original classes. Explicit release values take precedence. Trusted `jdk_homes` and a `toolchains` XML path supply additional local compilers. Tests run on the host JDK. A different production compiler can provide diagnostics without full method bindings. Repair verification also runs the original focus test binaries against the candidate by default. Inconsistent JUnit IDs or test results can trigger PAIRED_REVIEW.

With `--deepseek`, a verified run may send one corrective request with the previous draft, production diagnostic codes and symbol names. Tests remain independent. See the [tool setup](HISTORY.md#可选工具安装) for optional `--refactorings` and `--evidence` manifests. Both load trusted local tools. PIT requires loopback communication. Coverage and mutation diagnostics never promote a verdict.

The verifier can discover missing legacy suites under configured test roots and compare javac bindings for unchanged calls. Review `BINDING_REVIEW`, `SEMANTIC_REVIEW` and API compatibility flags before delivery. Explicit model opt-in can include excerpts from linked production methods. Optional ECJ 3.39.0 diagnostics use the configured `test_compiler` JAR to investigate uncompilable suites. Partial test runs may contain compiler-generated error stubs and never promote a candidate. See [migration and test diagnostics](HISTORY.md#跨版本语义与测试适配).

### Offline repair and diagnostics

These options require reviewed local inputs and enable historical auditing. Supply `--verify environment.json --trust-tests --target-coverage tools/evidence.json` alongside the normal source and output arguments. Use a fresh output directory for each run.

| Option | When to use it | What to inspect |
| --- | --- | --- |
| `--repair --offline-feedback` | A target still fails after the main change, or a revision introduced an isolated regression in a shared guard. | `revision/producer.json` records a matched downstream call path when available. The `feedback` entry in `repair.json` records any guard refinement. |
| `--offline-lifecycle ASM_LOCK` | Diagnose state and callback changes with pinned Git history and a trusted ASM lock. Add `--repair` to verify at most one eligible combined candidate. | Review the production diff and the separate test support diff in `composed/` when generated. |
| `--historical-platform` | Diagnose a failed legacy module rebuild for Java 6 or 7. Optionally supply `--build-deps MAVEN_LOCK` for pinned compile dependencies. | `platform-replay/report.json` records diagnostic evidence only. |

Offline feedback uses javac bindings to locate a unique shared initializer along matching call paths. It can also try one caller-derived guard condition after a reproducible dependency regression. A direct conflict between old and new expectations can stop repair before either strategy runs. Always check `accepted` and `repair.selected` in the top-level report. A candidate in a subdirectory may have been rejected.

### Optional DeepSeek agent

Both modes default to non-thinking operation and a 6,500 output token cap per request. Add `--thinking` for high reasoning effort with a default cap of 16,384. Use `--agent-max-tokens 32768` in agent mode for a higher per-response limit within the same total budget. The standard `--deepseek` path is limited to two requests. Replace it with `--deepseek-agent` and supply `--verify config.json --trust-tests` for a bounded loop (six requests and 49,152 output tokens per task). The agent can request related production methods in aligned snapshots, propose scoped bodies, and receive compiler diagnostics, verdicts and aggregate test counts. Only send approved inputs. Use an isolated disposable environment. The final verification repeats the same tests, so treat them as feedback, not an independent holdout. Inspect `agent/events.json` and the final report.

### Target behavior and compatibility

Supply `control` (upstream tests before the change), `focus` (upstream tests after it) and `legacy` (target branch tests) in the verification JSON. With paired execution available, the verifier compares test identities and outcomes, then removes the overlay and repeats the original test binaries when target improvements are observed. Check `precision` for behavioral evidence, `readiness` for missing dependencies and `next_step` for triage. Only the strict verdict can set `accepted`. The optional `restore_fixtures` flag stages local test data and may compile additional fixture classes from trusted test roots.
