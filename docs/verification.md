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
