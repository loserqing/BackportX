# Backport a Gson time-zone fix

[中文教程](gson.zh-CN.md) · [CLI reference](../REFERENCE.md)

Gson reads a date containing PST. A later write should still use the formatter's original UTC zone. The [upstream fix](https://github.com/google/gson/commit/58d1a9f0eb396ff64a622532e2ba5c5c726165e6) touches the ordinary date adapter and two SQL adapters. Its new test exercises only one of them.

This walkthrough uses the public commit, its parent and [Gson 2.10.1](https://github.com/google/gson/tree/2ce6a6106c22bf0cce2e39f68b0da2f117d6e66b). Run it in an isolated checkout after [installation](../README.md#quick-start). The source package contains the example files. No model, build service or private test data is involved.

## 1. Prepare the inputs

Review [the fetcher](../examples/gson.py) first. The commands below download checksum-pinned inputs from GitHub and Maven Central. The fetcher selects three production files and one test class per revision. It also downloads the old binary and three test dependencies. It never runs a project build.

```sh
backportx setup --download --coverage
python examples/gson.py --download
cd out/gson
backportx init --before before --after after --target old \
  --classes lib/gson-2.10.1.jar \
  --dependency lib/truth-1.4.2.jar \
  --dependency lib/guava-32.1.3-jre.jar \
  --dependency lib/failureaccess-1.0.2.jar \
  --historical-acceptance
cat environment.json
backportx doctor --verify environment.json --target-coverage "$VIRTUAL_ENV/share/backportx/coverage.json"
```

The old classes target Java 7. Run the CLI with JDK 17. The config lists the upstream test after the change as `focus`, its parent as `control` and the maintenance test as `legacy`. The same class name can appear in all three suites. Check the file paths and review the code. A successful preflight does not prove the tests compile.

## 2. Verify exactly once

Run the command printed by init **or** the equivalent command below, once. The verification step executes trusted Java code with your permissions. The CLI has no OS sandbox.

```sh
backportx port --before before/src/main/java --after after/src/main/java \
  --target old/src/main/java --out out/verified \
  --verify environment.json --trust-tests --summary \
  --historical-acceptance --target-coverage "$VIRTUAL_ENV/share/backportx/coverage.json"
```

**Expect exit 3 and HISTORICAL_REVIEW.** The old formatter prints 00:00 PST where the new assertion expects 08:00 UTC. With the patch, the focus suite moves from 11/12 to 12/12. Both legacy and control stay at 11/11. Removing the patch reproduces the failure.

The method-level check reports `NOT_EXERCISED` for `SqlDateTypeAdapter.read` and `SqlTimeTypeAdapter.read`. All selected assertions can pass while two modified methods still lack evidence. Keep this candidate under review. Gather tests for both SQL paths before considering a merge. This example covers a source slice, not the full Gson build.

## 3. Inspect the evidence without rerunning Java

```sh
backportx show out/verified
cat out/verified/acceptance/decision.json
cat out/verified/candidate.patch
```

The patch paths start at the Java package directory. A clean application says nothing about behavior. The tool does not commit, merge or deploy.

If you see `TEST_COMPILE_ERROR`, inspect the first compiler error and its log in the summary. For a missing `com.google.common.truth` package, check the test dependencies in `environment.json`. To repeat verification use a fresh `--out` directory. Do not remove the historical check to turn a review into a pass.
