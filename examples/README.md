# Read a backport decision

Follow the [installation steps](../README.md#quick-start) from the repository root. The runner uses the installed CLI, a JDK, japicmp and JUnit. It creates a separate compiled target for each case. No model or external project is involved.

```sh
python examples/demo.py --download
```

With a local JUnit Platform Console standalone 1.11.4 JAR, use `python examples/demo.py --junit junit.jar` instead. Use a fresh `--out` directory for each run.

## The change

Compare [before](before/example/Window.java) and [after](after/example/Window.java). A reversed interval used to return a negative number. The new test expects zero. The [maintenance branch](target/example/Window.java) also offers a one-argument overload that must remain available.

The [control suite](control/FocusTest.java) checks an empty interval. The [focus suite](focus/FocusTest.java) adds the reversed interval. The [legacy suite](tests/LegacyTest.java) checks a normal interval and the original overload. The runner supplies these tests before invoking the CLI.

## 1. A clean fix

Read `out/demo/fix/candidate.patch` and `out/demo/fix/report.json`. The old implementation fails `reversedRange()`. The patch changes only the return expression. Both focus tests and both legacy tests now pass. The API check returns `OK`. The CLI exits 0 with `FIX_EVIDENCE`.

## 2. A caller needs the old behavior

Keep the same source and upstream change. Add [a legacy caller](tests/SignedRangeTest.java) that uses the sign to determine direction. Its test passes on the old branch. After the patch, `reversedRange()` goes green but `callersRelyOnDirection()` fails. The CLI exits 3 with `LEGACY_CONFLICT`.

```sh
diff -u out/demo/fix/candidate.patch out/demo/conflict/candidate.patch
python tools/compare.py out/demo/conflict
```

The diffs match. The comparison tool prints the newly passing test and the broken legacy caller. Look at `checks.legacy.regressions` in the full report to see why the decision changed. A maintainer must decide how callers should handle reversed intervals.

## 3. The requested behavior is present

[This target](already/example/Window.java) returns zero and retains the extra overload. The runner invokes `--assess-only`. In `out/demo/already/applicability.json`, `stable_target_pass` is true and `exact_postimage` is false. The CLI exits 3 with `TARGETS_ALREADY_PASS`. It cannot credit a new fix for an assertion that already passed.

The [demo runner](demo.py) checks all three verdicts, exit codes, and evidence fields. Its own exit code is zero only when the expected outcomes hold. Temporary classpaths are discarded. Treat any saved reports as private.

## More integration examples

Run these separately with the same local JAR. Each builds in a temporary directory.

```sh
python examples/test_run.py junit.jar
python examples/test_overloads.py junit.jar
python examples/test_values.py junit.jar
python examples/test_agent_loop.py junit.jar
```

The first checks a minimal existing-method repair. The next two exercise new API overloads and object assertions. The last uses scripted model actions with a real compiler and tests. It checks the feedback loop without measuring model quality.
