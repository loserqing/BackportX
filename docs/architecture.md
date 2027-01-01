# Independent verification for coding agents

[README](../README.md) · [English SVG](architecture.svg) · [中文架构图](architecture.zh-CN.svg) · [Verification details](verification.md)

![A submitted patch and trusted inputs flow through baseline, candidate and rollback checks. CI consumes an exit code and maintainers review evidence.](architecture.png)

## Who owns each decision

| Participant | Responsibility |
| --- | --- |
| Agent or developer | Propose a production diff against the old branch. Revise it in a separate attempt if the evidence warrants a change. |
| Project maintainers | Select the upstream revisions, maintenance baseline, trusted reference artifacts and tests. Decide how to handle incompatible requirements. |
| BackportX Verify | Evaluate the submitted bytes locally. Report target fixes, regressions and evidence gaps without asking a model for a decision. |
| CI and reviewers | Run the trusted verifier, enforce its exit code as a required check and review downstream behavior before merging. |

An agent can call the CLI during development. The protected job runs it again against the reviewed patch and project-controlled inputs. Reports are unsigned. A JSON file supplied by an agent cannot establish what a trusted runner executed.

## From a patch to a verdict

1. **Bind the inputs.** The [shared workflow](../src/backportx/external.py) checks the optional patch digest, limits the diff to eligible sources and uses temporary Git indexes. Reversing the diff must restore the original source bytes.
2. **Establish the baseline.** Identify the tests affected by the upstream change. Record the original results and test identities before evaluating the candidate. Already-green targets do not establish a repair.
3. **Compare behavior.** Run the target, control and historical suites. Check compatibility and coverage. Preserve the distinction between a broken caller, an unavailable build and missing proof.
4. **Replay the failure.** A clean reverse diff proves the source was restored. The verifier also checks that the original failure returns. The Java and Python adapters add their own checks for historical behavior.
5. **Return the decision.** Each adapter can veto a patch. The shared gate checks the result against the submitted digest, rollback evidence, historical acceptance and audit. A successful run also requires an observation record. Verify never grants merge permission.

| Adapter | Tests and compatibility | Historical evidence |
| --- | --- | --- |
| [Java](../src/backportx/java_verify.py) | JUnit Platform, optional [Kotlin/JVM test sources](verification.md#kotlin-tests-for-java-patches), javac, japicmp and JaCoCo | Rebuild the reference module, compare it with the old JAR and replay method changes. [Exception recovery](../src/backportx/runtime_contract.py) has its own evidence record. |
| [Python preview](../src/backportx/python_verify.py) | pytest, Griffe and coverage.py | Compare with a trusted wheel and repeat the candidate and function restoration checks. |

## Optional behavior contracts

**Before verification**, an agent can propose a [contract](behavior-contract.md) with inputs, expected results and observable state. Repair cases use the fixed upstream behavior. Preservation cases use the old branch. [Discovery](../src/backportx/api_binding.py) maps a contract to an existing API from snapshots. The maintainer reviews the evidence and pins its digest outside the patch. A reviewed manual mapping is also supported.

**During verification**, the CLI rechecks the approved inputs. [Native test generation](../src/backportx/native_cases.py) adds JUnit or pytest cases only after the unmodified checks pass. Both runs must use the same candidate. Original test identities and outcomes must survive, and the extra tests must demonstrate their stated role. The report links the contract to the executed tests.

**Formal verification interface · reserved.** The [contract plan](../src/backportx/behavior_proposal.py) distinguishes examples from a requested range proof. Only concrete cases contribute test evidence. Range obligations remain `UNPROVED`.

## Reading a HOLD

The [strict examples](verification.md#strict-sample-suite) include the same fix with two different reasons to hold it. With a signed-range caller, `legacy_regressions` identifies a concrete failure. With a missing reference artifact, the verifier cannot complete the historical audit. The first case calls for a compatibility decision. The second calls for the original artifact.

An exception can also disappear without satisfying the required assertion checks. An exception-only result applies to its measured scope. Read the top-level gate and exit code before acting on any individual check.

## Integration boundary

Use [the CI invocation](verification.md#exception-recovery-and-the-required-check) in an isolated, trusted job. Exit 0 with `accepted=true` and a matching digest means the configured checks passed. Exit 3 requests review and exit 4 means verification was blocked. Fail the job on missing evidence or unexpected exits. Always use a fresh output directory.

The [optional Java drafting and repair workflow](../REFERENCE.md#advanced-options) is a separate producer of patches. Its model settings and proposals have no role in the independent `verify` decision. [Execution and data handling](../SECURITY.md)
