# Verifying an external patch

The [CLI](../REFERENCE.md#external-patch-verification) accepts one production
diff. The same workflow runs for Java and [Python](python-verify.md). It
cannot ask a model for a replacement, retry a repair or approve a release.

```mermaid
flowchart TD
  A[Trusted inputs and one diff] --> B[Read config and bind the submitted bytes]
  B --> C[Adapter selects eligible target files]
  C --> D[Apply and reverse in temporary Git indexes]
  D --> E[Adapter measures behavior and checks its evidence]
  E --> F[Recheck inputs and enforce common acceptance rules]
  F --> G[One report and CLI decision]
```

Use [optional behavior contracts](behavior-contract.md) to verify reviewed
agent proposals as additional JUnit or pytest cases after the original gate.

## Who checks what

[The shared workflow](../src/backportx/external.py) requires explicit trust,
a fresh output directory and an unchanged patch and configuration. It restricts
Git to the approved files and checks that reversing the diff restores every
original byte. This source check complements the behavioral rollback measured
by each adapter.

| Evidence | [Java](../src/backportx/java_verify.py) | [Python](../src/backportx/python_verify.py) |
| --- | --- | --- |
| Inputs | Snapshots or a single-parent Git change and a target revision | Pure Python snapshot directories |
| Behavior | JUnit identities, target assertions, control and legacy suites | pytest node IDs, assertion sites, control and legacy suites |
| Compatibility | javac bindings and japicmp bytecode comparison | Compilation and static API comparison with Griffe |
| Change evidence | JaCoCo and historical method replay | coverage.py test contexts and function restoration |
| Historical audit | Reconstruct the target module and compare against the reference JAR | Check the pinned reference wheel and repeat candidate execution |

The common gate requires a compiled candidate, a supported evidence verdict,
a compatible API, fixed targets, behavioral rollback, clean regression checks,
successful historical acceptance and a matching audit. Each adapter can
require additional evidence. A missing reference or an unproven change cannot
be approved. The confidence of each check depends on the supplied test suites.

## Historical compile dependencies

For a Java snapshot, prepare an approved pool of JARs with the historical
versions. Use the lock produced by [Maven Resolver](../REFERENCE.md#optional-maven-runtime-dependencies).
Review its origin and hashes before authorizing use. Keep it outside the output directory.

```sh
backportx verify --config verification.json --patch change.patch \
  --build-deps deps/classpath.lock.json --out out/check --trust-tests --json
```

The original build runs first. On compilation failure, BackportX checks
missing references with JDK `jdeps` and reads `javac` diagnostics. Only
matching locked artifacts are appended to the isolated compiler classpath.
Each retry must add a new dependency. A bad hash, an ambiguous class provider
or overlap with reference classes blocks recovery. The verifier does not
download anything or modify the environment, runtime libraries or tests.

Inspect `initial/historical-environment/` for the initial logs and each
`recovery-N` attempt. The report's `historical_audit.environment` records
the final class inventory and the dependency selection when attempted.
A successful compilation still needs the original inventory, release checks
and behavior replay. For a small residual inventory gap, the verifier uses
`javap` to report source file names when available. These are diagnostic
hints only. Missing source sets and generated code may need a complete
historical checkout and a native build.

## Kotlin tests for Java patches

The Java verifier accepts Kotlin/JVM JUnit sources in `legacy`, `focus`,
`control` and `support`. Production snapshots and the patch still contain
Java. List helper files in `support`. Inferred legacy discovery checks
conventional package-local Test/Tests filenames and verifies the declared
owner with Kotlin PSI. Use explicit paths for integration-test modules.
Include the old module's test source root in `sources` for the historical audit.

Example fields in `environment.json` for a local Kotlin 1.9.20 compiler:

```json
{
  "sources": ["old/src/test/java", "old/src/test/kotlin"],
  "classpath": ["lib/old.jar", "lib/junit.jar", "compiler/kotlin-stdlib-1.9.20.jar"],
  "kotlin_compiler": [
    "compiler/kotlin-compiler-embeddable-1.9.20.jar",
    "compiler/kotlin-stdlib-1.9.20.jar",
    "compiler/kotlin-reflect-1.9.20.jar",
    "compiler/kotlin-script-runtime-1.9.20.jar",
    "compiler/trove4j-1.0.20200330.jar",
    "compiler/annotations-24.0.1.jar"
  ],
  "control": ["before-tests/WindowChecks.kt"],
  "focus": ["after-tests/WindowChecks.kt"],
  "legacy": ["old/src/test/java/example/LegacyTest.java", "old/src/test/kotlin/example/WindowChecks.kt"]
}
```

Provide compiler dependencies and project runtime libraries separately.
Use only trusted local JARs and verify them before execution. They are
fingerprinted with the other inputs. BackportX uses the embedded Kotlin
compiler for PSI and Kotlin/JVM compilation and javac for Java. Tests target
JVM 17. JUnit Platform runs both languages with the same case identity,
repeat, skip, regression, coverage and rollback checks.

Inspect `initial/kotlin/declarations.json`, `initial/baseline/legacy-selectors.json`
and the JUnit results and IDs. Each selected Kotlin test file must contain
recognized annotated class methods. Missing declared cases, ambiguous
names or compilation errors block a clean result. Use explicit JUnit
annotations, including imports with aliases. Custom test engines, compiler
plugins, mangled methods and arbitrary top-level functions are outside
the tested scope. Changed Kotlin tests require matching historical
fixtures. The verifier copies the method verbatim and checks it again
under the old fixture. Missing helper APIs may require review. Mixed
test patch export is unavailable.

To run the optional integration matrix from the checkout with the CLI
tools installed, supply a directory containing only the compiler JARs
shown above. The matrix reuses the existing strict expectations.

```sh
python examples/strict/kotlin_check.py --compiler ./compiler --out out/kotlin-check
```

## Restoring an incomplete historical source tree

Java verification records a preflight in `initial/source-check.json`. It
compares reference top-level classes with conventional Java paths and asks
JDK `javap` for source names for up to 32 unmatched classes. These hints
can miss generated code or ambiguous filenames. They never grant a pass.

If the original snapshot omitted other source sets, obtain an independently
trusted, clean release export, a local build distribution and a prepared,
writable offline cache. Pin the export and the **original** binary in a
separately reviewed manifest. For example, from the manifest directory:

```sh
python - <<'PY'
from pathlib import Path
from backportx.model import digest
from backportx.native_build import inventory
from backportx.verify import sha
print(digest(inventory(Path("release").resolve())))
print(sha(Path("reference.jar")))
PY
```

Save `restore.json` with those two digests, in order:

```json
{
  "root": "release",
  "tools": "tools",
  "cache": "offline-cache",
  "source_sha256": "<release inventory digest>",
  "reference_sha256": "<original JAR digest>"
}
```

```sh
backportx verify --config verification.json --patch change.patch \
  --restore-build restore.json --trust-tests --out out/restored --json
```

BackportX requires one matching module with exactly the frozen
`src/main/java` tree and every other original production file intact.
Only the supplemental rebuild uses the complete source tree. The original
tests, classpath and candidate remain frozen. Paths are relative to the
manifest. Under `tools`, supply `gradle-VERSION/bin/gradle` or
`apache-maven-VERSION/bin/mvn` matching the wrapper distribution.
Without wrapper metadata, exactly one installed distribution for the
detected build system is required. Prepare matching JDKs and dependency
caches separately. The manifest pins sources and the reference, not the
toolchain or cache. Verify these executable inputs independently. All
native build restrictions below apply. Choose only one of
`--restore-build`, `--native-build` and `--build-deps`.

## Native Java history builds

For projects with generated classes, Kotlin sources, relocated libraries or a
multi-module build, supply a trusted historical checkout and the original
build tool. The native build runs only on the unmodified maintenance tree.
The caller still supplies the target reference JAR and test environment.
BackportX compiles the patch separately and replays the independently frozen
JUnit suites against the rebuilt baseline.

Save the following as `build.json` alongside the verification configuration.

```json
{
  "root": "../clean-parent",
  "module": "libraries/core",
  "tool": "/opt/gradle/bin/gradle",
  "cache": "../prepared-gradle-home"
}
```

```sh
backportx verify --config verification.json --patch change.patch \
  --native-build build.json --trust-tests --out out/review --json
```

- `root`, `tool` and `cache` are relative to the manifest or absolute.
  `module` is relative to the build root. Use `.` for a single-module project.
  Supply a clean source export including build scripts. The module's
  `src/main` files must match those beside the historical test source root.
  Keep the output and cache outside the checkout.
- For Maven, specify an installed `bin/mvn` and a dedicated local Maven
  repository. Maven runs offline with `clean package`, using `-pl` and
  `-am` for a submodule. For Gradle, specify an installed `bin/gradle`
  and a dedicated Gradle user home. Gradle runs the module's `clean jar`
  offline with build and configuration caches disabled. Preload plugins,
  dependencies and toolchains separately. Match the project's wrapper version.
- The tool runs inside a temporary copy without Git metadata. The verifier
  selects a single matching JAR in `target` or `build/libs`. When several
  match, add an `artifact` field with the exact JAR filename. Conventional
  classpath modules are supported. Active multi-release overrides, custom
  output locations and builds requiring Git metadata may need review.
- Treat project build files, plugins, toolchains and caches as executable
  inputs. Offline flags govern dependency resolution. They do not isolate
  plugins. Use a disposable environment with network policy enforced outside
  the tool. This option requires a trusted checkout and never downloads a wrapper.
- Check `initial/historical-environment/native.log`, `rebuild.json` and
  `environment.json`. A build failure, class inventory difference or version
  mismatch prevents acceptance. There is no automatic fallback after a native
  failure. Build success alone cannot satisfy the behavioral gates.

## Reading Java replay evidence

Without a native manifest, for modules with several bytecode levels the verifier
groups source units by their reference class and compiles each group with
javac --release in ascending order. Later groups can use the earlier outputs.
The complete original top-level class inventory and each class version must
match. Look for expected_by_release, compile_groups, missing and
bytecode_mismatches in historical-environment/rebuild.json. A missing relocated
library or generated source may require a separate historical build. The
reference JAR stays off the production compiler classpath.

For an observed target fix, the Java adapter compares two original executions
and two rollback executions of the same compiled focus tests. Inspect
precision.rollback_evidence in report.json. A different failure site, message,
exception type, execution ID or outcome requires review. Absolute line numbers
are compared only for the same test binaries. Migrated tests keep the existing
method-relative assertion checks.

### Reflection order in forked tests

[Class.getMethods()](https://docs.oracle.com/en/java/javase/17/docs/api/java.base/java/lang/Class.html#getMethods())
does not guarantee iteration order. A test that stops at the first failing
assertion in a loop can therefore report different failures across forks.

External Java `verify` looks for calls named `getMethods` or
`getDeclaredMethods` in the focus, control and legacy tests. Before observing
any test result, it asks HotSpot to build and probe a Class Data Sharing (CDS)
archive with a sorted list of simple ASCII method names declared by those
fixtures. No application or test classes are supplied to the dump command.
The verifier locks both the symbol list and archive as inputs and uses the
same archive for JUnit forks. Check `initial/runtime/profile.json` for hashes
and `report.json` for the runtime mode when evaluated. An unavailable archive
leaves the normal JVM path active. A successful probe cannot guarantee stable
reflection order on other JDKs or for methods outside the collected set.

A candidate that passes with CDS must also pass the complete original verifier
in `default-runtime/`. This can roughly double verification work. Both paths
must independently satisfy the original rollback requirements and agree on
the patch, candidate, verdict, fixed tests and original focus suite including
failure sites. A blocked default verdict or a mismatch yields
`RUNTIME_REVIEW`. A blocked profiled run stays blocked without a second chance.
The verifier never rewrites assertions or picks a preferred failure site.

### Mixed Java contracts

A Java patch can edit existing behavior and declare a method that callers
already inherit. For external `verify`, `initial/contract.json` records the
upstream and historical method obligations before candidate testing. The
adapter uses javac's member lookup and override rules, including interface
defaults. It requires one concrete inherited implementation with the same JVM
descriptor. The candidate must match the upstream declaration and javap must
confirm the new declaration on the class.

BackportX removes each override separately in a temporary variant. It checks
the inherited implementation again with javac, measures execution using
JaCoCo, and reproduces the target assertion under both test fixtures. Every
method needs independent evidence. All fixed assertions must be attributed.
The old suite, full rollback, compatibility and historical audit still apply.

Check `initial/candidate/mixed-proof.json` for binary bindings and state
differences, and `historical_acceptance.body_replay` in the report for each
method's matched tests. A genuinely new API without an inherited implementation,
an ambiguous fallback, or a descriptor change still needs review. A changed
field or initializer has its own blocking condition, `state_change_unproven`.
Passing method tests cannot establish memory visibility or lifecycle semantics.

### Restoring method dependencies

A patch can remove an import along with the only method body that uses it.
Copying that body back may fail to compile or silently resolve a different
type. When a removed import may be needed, BackportX uses the existing javac
probe on the source that supplied the body. It qualifies matching type and
static member references inside the copied body, including nested types and
references from wildcard imports. It checks the selected declarations again
at their new UTF-8 byte positions. Static method overloads must have the same
owner, name and JVM descriptor. Unrelated methods, the candidate patch and
the test inputs stay unchanged.

Look for `restored_references` in `intent.body_checks` and
`initial/intent/body-*-dependencies/confirmed.json` for the source hashes
and bound symbols. The same check applies to method projections for
attribution and supplemental coverage. It uses the existing classpath and
does not migrate missing library binaries or deleted helper methods.
Unresolved symbols, changed overloads or more than 128 reference edits
in one body require review. A successful reconstruction still needs a
discriminating assertion and independent historical replay. An executed
method with no observed difference cannot satisfy that requirement.

### One method-level reduction

```sh
backportx verify --language java --config verification.json \
  --patch change.patch --trust-tests --extract-minimal --out out/review --json
```

The default command checks one immutable submission. The optional Java flag
adds one separate experiment for a single-file repair blocked only by
missing method evidence. The top-level verdict, exit code and original
patch always refer to the submitted diff. An ineligible result skips
generation. No model, checkout edits, retries or best-of selection are involved.

The extractor constructs a candidate on the original target. It copies only
method bodies with independently confirmed assertions covering all fixed
tests. Every omitted change must have been executed and checked in both
directions. Adding it alone must reproduce the old failure. Removing it
alone must preserve the fixed outcome. Changes to fields, signatures, API
surface, unrelated structure or new imports are ineligible. This computes
one subset at method granularity. It does not prove global minimality.

* `minimal/plan.json` records the original hashes, projected upstream hash,
  fixed tests, retained methods and omissions. `minimal/candidate.patch`
  is a review artifact, never applied to the checkout.
* `minimal/full/report.json` evaluates the new diff against the entire
  original upstream contract using fresh Git application and reversal,
  build, test, rollback, coverage and historical checks. Compare its
  frozen test plan, suites and actual results against the original.
* If only omitted method obligations remain unproven, the verifier can
  also run a diagnostic on the projected upstream change. The projection
  must compile and reproduce the fixed focus outcomes. This fresh run in
  `minimal/scoped/` includes the same tests and runtime veto. Its decision
  applies only to that projection. It cannot discharge omitted obligations.
* Check `minimal/result.json` for the combined decision. Only full-contract
  acceptance with matching evidence can set `minimal.accepted`. In
  particular, `SCOPED_EVIDENCE_ONLY` and `REVIEW` leave it false.
  A report inside the scoped directory is never a release authorization.

The current full contract requires a separate witness for every modified
upstream method. An omitted body that equals the target has no such
witness. Expect review under this rule, even if all target assertions pass.
Each additional evaluation may repeat an expensive native build.

### Attributing an observed fix

Read `attribution` in `report.json` after external verification. A role
describes the evidence from this test inventory. It cannot establish what an
author intended or guarantee equivalence on untested inputs.

For Java, a method witness requires execution, a matched assertion in the
historical fixture and a stable full rollback. For up to four aligned field
edits or executed methods with inconclusive removal tests, BackportX can
replay four source variants. It compiles the upstream parent, the upstream
fix, the parent with just that edit and the fix without it. Each variant runs
the same focus binaries twice. See `initial/attribution/summary.json` for
source, class and observation digests in this order.

* `FIX_WITNESS` identifies a method witness or a change that individually
  produces the fix and whose removal brings back the original failure.
* `INCIDENTAL_TO_OBSERVED_FIX` requires both unchanged parent failures when
  adding the edit alone and unchanged passing results when removing it.
* `INTERACTING_CHANGE` records a failure that returns on removal without
  evidence of independent sufficiency. Missing, unstable or ambiguous probes
  remain `INCONCLUSIVE`.

The Java classification is diagnostic only. The original state and compatibility
gates still apply. The [Python adapter](python-verify.md#local-binding-controls)
uses interpreter evidence for a narrow class of local binding changes.

## Adding an adapter

Register a module in `external.adapters()`. Its `configure` function validates
the language configuration and supplies the paths protected from output writes.
Its `prepare` function returns a `Plan` containing the permitted source map and
a measurement callback. The callback receives the applied and restored sources,
checks its frozen evidence and returns a report. Only the shared workflow emits
the final decision. An adapter veto stays a veto even when the common checks
would otherwise pass.

Use [the workflow tests](../tests/test_verification_workflow.py) to check
the adapter boundary. Add language fixtures for a known fix, a legacy
regression, an ineffective change and missing evidence. A passing result
applies to the tested scope only. Run full project CI before merging.

## Repeating verification

Run the same invocation twice with fresh output directories. Hold source snapshots,
test files, patch bytes, reference artifacts and tool versions fixed. Check the exit
codes, verdicts and `observations_sha256`. A missing digest is inconclusive. If hashes
differ, compare the `checks` and individual `stage_sha256` values in
`observations.json` and inspect the corresponding logs. An identical rejection is
still a rejection.

The file covers selected test observations and acceptance fields. It omits local
report paths, durations and build artifacts. It cannot authenticate a build or
establish that two environments are equivalent. Keep the original evidence
directory, including the raw JUnit XML and pytest assertion details.

* Java uses a separate temporary directory for each external JUnit invocation.
  Recognized identity displays and runner-owned JUnit temporary paths have a
  diagnostic representation. Object aliases, type names and remaining path
  components stay distinct. Affected failures cannot establish strict replay
  or rollback even when the diagnostic hashes match.
* Python binds each test-side assertion to its node ID, source line and pytest
  assertion message. Process addresses in generated built-in method explanations
  are mapped to local aliases. Unresolved object representations and paths
  under the run's temporary root trigger review. See `*-assertions.json` to
  inspect the assertion messages. Keep these files as private as test logs.

These checks cannot make time, external services or random application behavior
deterministic. Avoid retries that select the most favorable verdict.

## Strict sample suite

From an installed checkout with JDK 17, Git and Python 3.11 or 3.12, run

```sh
python -m pip install '.[python-verify]' 'wheel==0.48.0'
backportx setup --download --coverage
python examples/strict/check.py --out out/strict
```

For offline use, install the pinned dependencies in advance and use
`backportx setup --from-dir DIR --coverage`. The sample runner itself makes
no network requests. The [expected results](../examples/strict/expectations.json)
are checked against two independent CLI runs for each language.

| Fixture | Expected result | Required observation |
| --- | --- | --- |
| Fixed | `FIX_EVIDENCE` | Negative lengths clamp to zero and old calls still work. |
| Conflict | `LEGACY_CONFLICT` | The same fix breaks a caller relying on signed lengths. |
| Ineffective | `FOCUS_FAILED` | A change that adds zero leaves the original failure. |
| Missing reference | `HISTORICAL_AUDIT_REVIEW` | Behavior improves but the historical JAR or wheel is unavailable. |

The runner builds an old Java JAR using the JDK and packs an old Python wheel
with `wheel pack`. Its small synthetic cases test the verification contract.
They do not measure repair accuracy.

## Exception recovery and the required check

Run Verify in a trusted job on the submitted patch and independently pinned
snapshots, tests, tools and dependencies. Use a clean workspace and always
propagate the process exit code. For example, the protected job can supply a
digest from its reviewed input manifest.

```sh
set -eu
backportx verify --config verification.json --patch change.patch \
  --require-patch-sha256 "${REVIEWED_SHA256:?required}" \
  --trust-tests --json --out "$FRESH_OUT"
```

Make that job a required status check in the hosting service. Restrict changes
to its runner and configuration. Never read an agent-provided decision file
as authorization. The verifier runs trusted tests, so use an isolated runner
without write credentials. Branch protection remains an administrator action.

* `gate.decision` is PASS only for an independently accepted result with exit
  0. HOLD includes review (3) and blocked runs (4). Missing evidence, an
  unexpected exit, or a digest mismatch must stop the job. A gate cannot
  authorize publication or merge. Report files are unsigned.
* An upstream-confirmed private field or method removal can reach compilation,
  japicmp, binding analysis and replay. The former declaration must match
  the old version, and the declaring class must remain present. Public,
  protected, package-visible, constructor and serialization metadata removals
  still stop at preflight. Private removals require review for state, reflective
  usage and serialization even with clean API checks.
* For an isolated JVM method change, the verifier can freeze an independent
  exception contract from the upstream revisions before measuring the patch.
  It requires repeated upstream runs, the same target IDs, exact exception
  types, message fingerprints, production throw sites, and the exact upstream
  method transplanted into the historical source. It also checks the full
  rollback, method rollback, coverage and the migrated historical fixture.
  javap reads local variable metadata before compilation. Error messages are
  never normalized to force a match.
* `runtime_contract.status=VERIFIED` proves only the observed exception
  recovery. It cannot replace a discriminating assertion. Preserve the
  top-level gate, including HOLD for runtime-only evidence. Multi-method
  changes, divergent implementations and unbound failures remain inconclusive.
  Exercise the positive control and a passing lookalike with
  `python examples/strict/runtime_check.py /path/to/fresh-directory`.
