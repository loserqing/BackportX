# Python verification preview

This opt-in adapter checks a supplied fix to existing Python functions or
methods. It runs locally, without Java tools, repair attempts or model calls.
Java remains the default. Install from this checkout in a clean Python 3.11
or 3.12 environment along with the project's trusted, pinned runtime and test
dependencies.

```sh
python -m pip install '.[python-verify]'
```

## Inputs

Use a dedicated review directory. An example `verification.json` follows.
Replace the placeholder digest with the publisher's trusted SHA-256 for the
unmodified maintenance release.

```json
{
  "before": "upstream-before",
  "after": "upstream-after",
  "target": "maintenance",
  "focus": "checks/regression",
  "control": "checks/control",
  "legacy": "checks/legacy",
  "reference": "dist/example-1.0-py3-none-any.whl",
  "reference_sha256": "<trusted wheel SHA-256>"
}
```

- Source directories are import roots such as `maintenance/example/lib.py`.
  Provide UTF-8 Python-only trees, without symlinks, build products or a
  repository's .git directory. Freeze the upstream change in isolation.
  The patch must use paths such as `a/example/lib.py` and `b/example/lib.py`
  relative to the maintenance import root. Only existing upstream-changed
  production paths can be edited. Git revision inputs are Java-only.
- Use three distinct pytest directories outside the source roots. Focus
  tests reproduce the upstream issue, control tests exercise stable behavior
  on both versions, and legacy tests preserve old callers' expectations.
  Use ordinary test-side assertions, deterministic parameter IDs and
  self-contained fixtures. Pytest uses importlib mode with an empty config
  and no automatic third-party plugin loading.
- The historical reference is a trusted pure Python wheel. Its entire .py
  inventory and file bytes must match the baseline. Omit both reference fields
  to run a review without acceptance. A missing reference can never pass.
  Only Python source is replayed, without installing or extracting the wheel.
  The caller supplies the trusted digest and interpreter environment.

## Subtests and assertion evidence

Use pytest 9 for native subtests, including unittest.TestCase.subTest.
Each subtest has its own coverage context and identity based on the parent,
execution order and JSON-serializable arguments. Keep argument values and
iteration order deterministic. A skipped or unreported subtest prevents
acceptance. An assertion directly raised by a standard TestCase assertion
helper is attributed to its test-side caller. A production exception, including
an AssertionError from the application, cannot prove a fix.

## Run

Only use reviewed sources, tests and patches in an isolated environment.
Subprocesses use temporary copies but still have the caller's operating system
permissions. Test code can execute arbitrary operations. Keep the output
directory outside the inputs and use a fresh path for each run.

```sh
backportx verify --language python --patch change.patch \
  --config verification.json --out evidence --trust-tests --json
backportx show evidence
```

Exit 0 requires accepted evidence. Exit 3 means the checks did not justify
acceptance. Exit 4 means verification was blocked. The JSON envelope remains
`backportx.verify/v1`. See `report.json`, `frozen.json`, `candidate.patch` and the
per-stage JSON and logs. Inspect `body_replay`, `uncovered`, `api_breaks` and
the blocker lists for inconclusive results.

## Evidence required

1. Reproduce the same failing test IDs and test-side assertion locations on the
   upstream parent and old target. Require a green upstream fix and candidate,
   unchanged test identities, green controls and no legacy regressions.
   Empty, skipped, xfailed, deselected or errored tests cannot prove a fix.
2. Use coverage.py contexts and interpreter line tables to tie executable
   changes to failing tests. Check static API compatibility with Griffe.
3. Reverse the exact patch with Git, compare source bytes and rerun tests.
   For multiple changed functions, independently restore each body and
   require a corresponding failure to return without other regressions.
4. Check the reference wheel against the baseline, repeat its tests, repeat
   the candidate in a fresh process and check input and result consistency.

Acceptance covers the supplied tests and the selected runtime only. The
adapter does not rebuild sdists, reproduce historical interpreters, validate
package data, type stubs or native extensions, or establish runtime API
compatibility for dynamically constructed objects. Additions, renames,
ambiguous definitions and structural changes outside supported function
bodies cannot receive automatic acceptance. A passing report does not
authorize a release.

## Local binding controls

A patch can assign an existing expression to a fresh local and use that
value under the new name while also changing a condition or return expression.
The adapter records raw text-based coverage gaps in `attribution.json`.
It can distinguish unchanged local loads from an executable edit under the
following conditions.

* Before running tests, build a projection for each parent using only
  the binding change. Require a single unambiguous assignment in one
  top-level function, a fresh destination, and one matching residual edit
  upstream and in the candidate. Ambiguous scopes and later reassignments
  are unsupported.
* Compare CPython instructions, including constants, offsets and jump
  arguments, modulo the local slot mapping. Run both projected parents twice.
  All outcomes, test identities, assertion details and line coverage must
  match the corresponding original. Retain the four `binding-*.json` records.
* Require every originally failing case to execute the definition and the
  behavior change on both sides. Each unchanged consumer must have the
  same nonempty set of passing focus cases on both sides. Reapply the
  coverage check to the remaining executable delta. Any other raw gap,
  missing evidence or failed probe keeps the original coverage veto.

A confirmed projection only establishes the measured relationship on this
interpreter and suite. It cannot waive fixture, body, API, rollback or
reference checks. It does not prove general equivalence under dynamic
introspection or different object lifetimes.
