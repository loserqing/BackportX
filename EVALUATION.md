# What the alpha has demonstrated

The earlier Java repair experiments in this document used a different sample set. The [case list](samples.csv) contains public upstream commit IDs and observed outcomes, with separate columns for initial attempts and the final development replay. No upstream sources, test binaries, model transcripts or local credentials are distributed here.

## Independent verification of maintainer patches

Two local runs checked the same six changes merged by maintainers. Each case had a known upstream change, a historical target, a patch that applied and reversed cleanly, and a regression test that failed before the fix and passed afterwards. The selected legacy tests passed on both versions. The reference labels were established independently of the CLI. The runs used the selected modules and fixtures. The projects' full CI suites were outside this experiment.

| Project | Maintenance commit | Verdict in both runs |
| --- | --- | --- |
| Spring Framework | [`cf727bd7c`](https://github.com/spring-projects/spring-framework/commit/cf727bd7c80881864a941933fa6fb890b37de470) | `FIX_EVIDENCE` |
| Spring Framework | [`3fa56db88`](https://github.com/spring-projects/spring-framework/commit/3fa56db88b62483183aa941d01a2a24d4fc0fcd0) | `CONTRACT_REVIEW` |
| Spring Framework | [`2aa3b0a77`](https://github.com/spring-projects/spring-framework/commit/2aa3b0a77e5169fea203271a1ec85db64708d893) | `HISTORICAL_REVIEW` |
| Django | [`09a1813`](https://github.com/django/django/commit/09a1813cb8de0eaf8af8d612a223532dd6254b1f) | `FIX_EVIDENCE` |
| Django | [`6511340`](https://github.com/django/django/commit/65113401f1f6786f8a89dfcb7d0347924b317e7b) | `FIX_EVIDENCE` |
| Django | [`64443f5`](https://github.com/django/django/commit/64443f555f362ddf0c9094f8531c3da72a753827) | `FIX_EVIDENCE` |

Four submitted patches passed twice. Two required review. The concurrent map change lacked evidence about field semantics. For the bridge method change, a separate reduction retained one of three modified methods and reproduced the observed fix. The original contract still required evidence for the two omitted changes. Even the narrower diagnostic was blocked because the default JVM reported different first failures across baseline runs. No reduced candidate was accepted.

The [strict fixtures](docs/verification.md#strict-sample-suite) cover a working patch and three negative cases per language. Both runs caught legacy conflicts, ineffective changes and missing reference artifacts in both languages. The CI job exercises these synthetic fixtures. The six upstream patches above were replayed locally. Each positive case accounts for one sixth of the sample. These observations are too limited to estimate general accuracy.

## Offline feedback on known maintenance changes

The development snapshot adds two optional local strategies. One follows matching javac call paths to a shared initializer. The other applies a caller's input checks to a shared validation rule after a measured dependency regression.

On Spring `8974da2a5`, a revision passed 10 of 10 focus tests, up from 1 of 10. All four legacy tests stayed green. Eight control results also changed. On Gson `a38b757bc`, a previously failing dependency test recovered. Both targets already passed in the prior revision. Neither candidate met the full delivery criteria.

A separate comparison used three other known regressions from Guava and Commons Lang. With and without `--offline-feedback`, all three stopped at `REVIEW_CONFLICT` before either strategy ran. The patches were identical across modes. These cases show a limit in when repair can run. They provide no estimate of success on unseen changes.

## Repair-loop replay on five known cases

A later development build (0.1.0a2.dev0) replayed five previously difficult cases. All five stayed in the denominator. Four local drafts and one already passing target yielded **0/5 strict passes**. Only two cases reached DeepSeek. Across four requests the model proposed two edits identical to the draft, then stopped. No distinct proposal reached compilation.

| Upstream commit prefix | Final status | What limited the result |
| --- | --- | --- |
| Gson `11b273241` | `FOCUS_FAILED` | Two target assertions recovered, with another failure still present. |
| Gson `335ff0f9a` | `FOCUS_FAILED` | The target passed but another change lacked coverage. |
| Gson `af2179843` | `LEGACY_CONFLICT` | The target recovered while an old expectation failed. |
| Commons IO `473839ffb` | `TARGETS_ALREADY_PASS` | The target passed twice on the original branch. |
| Spring `8974da2a5` | `FOCUS_FAILED` | One target moved from an execution error to an assertion failure. Historical reconstruction remained incomplete. |

The five cases overlap the earlier evaluation below. Adding the totals would double-count them. The [synthetic examples](examples/README.md) exercise CLI behavior separately.

## Earlier first attempts

The initial 30 historical changes produced 12 compilable candidates and 1 strict pass. Two later groups of previously unused changes produced 6 compilable candidates out of 12 and 3 out of 6, with zero strict passes in either group. The successive groups used different versions of the tool. All cases stayed in their respective denominators. There is no demonstrated success rate for arbitrary new repositories.

Selection was limited to ordinary public maintenance changes in six Java projects, including new APIs. We selected versions and eligible modules, screened commit metadata and diff structure for production changes with tests, and fixed the selected changes before running each group. The tool received the upstream change and an older target, with no official target solution or test outcomes in model prompts. Prior exposure through model training cannot be ruled out.

## Earlier development replay

The implementation and its environment adapters changed after inspecting failures. We ran all 48 known cases again. Counts below are **regression results**, with no claim of generalization.

| Repository | Target | Cases | Compiled | Strict passes | Runtime errors resolved separately |
|---|---|---:|---:|---:|---:|
| apache/commons-lang | 3.15.0 | 8 | 6 | 1 | 1 |
| apache/commons-io | 2.16.1 | 8 | 2 | 0 | 0 |
| google/gson | 2.10.1 | 8 | 6 | 2 | 0 |
| netty/netty | 4.1.107.Final | 8 | 3 | 2 | 1 |
| spring-projects/spring-framework | 6.1.4 | 8 | 7 | 3 | 2 |
| google/guava | 32.1.3-jre | 8 | 6 | 0 | 0 |
| Total | | 48 | 30 | 8 | 4 |

A strict pass requires at least one failed assertion on the old implementation to pass on the new one, stable test identities and skips, no failing selected tests, preserved legacy behavior, and no identified API loss. The final replay also flagged 5 legacy conflicts, 4 failing upstream suites, 4 unverified upstream suites, 4 non-compiling baseline suites, 1 already-green case, and 18 blocked transfers. A test-class change may depend on unrelated earlier work. An environment failure cannot establish whether a patch is correct.

We compared offline generation with an optional DeepSeek fallback on conflicts. Deterministic results were shared. The seven model calls added no strict passes. Leave the fallback disabled unless you specifically want to experiment with it.

The replay used JDK 17, target release binaries, class overlays, JUnit Platform Console 1.11.4, selected project fixtures and javap. A separate local research harness supplied the classpaths, test-support files and archived inputs. Reproducing these aggregate numbers requires those inputs. The bundled examples use JUnit Console and japicmp. No full multi-module builds, security guarantees or automated releases are claimed.
