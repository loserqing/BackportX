# Behavior contracts for Java and Python

[中文设计稿](behavior-contract.zh-CN.md) · [Schema](../src/backportx/contract.schema.json) · [Example proposal](../examples/behavior/range.json)

Draft 1 is an optional Verify input. An agent proposes observable behavior.
A project owner or trusted CI job fixes the references and the native bindings.
BackportX runs its existing independent [verification workflow](verification.md).
Only concrete cases run. Universal claims remain unproved.

## Authoring a proposal

Describe one public operation per file. Use the same logical operation across
versions even if an entry point or parameter order changed. Give the intent,
a stable ID and a reviewable basis for each clause, preferably an upstream
commit, public test ID or maintenance specification. Leave uncertain claims
for review. Never derive expected behavior solely from a candidate patch.

| Clause | Reference | Evidence required by the design |
| --- | --- | --- |
| `repair` | Fixed upstream | Show the change upstream and a failing witness on the target. The candidate satisfies it. Rollback restores the failure. |
| `preserve` | Original target | Confirm the old behavior first. Keep it on the candidate, including any selected state. |
| `addition` | Fixed upstream | Confirm the API was absent on the target. Check the new entry and its behavior. Reversal restores the original API surface. |

A passing target example alone cannot establish a repair. A missing build
dependency cannot establish API absence. Record conflicting historical
requirements and retain the original regression tests.

Each clause declares a product of input domains and at least one concrete
case. Give every input explicitly. Record either a normal return (including
null) or a stable error category. Optionally record selected post-state fields.
Keep those fields constant within a clause. See the [queue example](../examples/behavior/state.json).
Initial state is an explicit input to a trusted fixture. A timeout or a
failed import cannot satisfy an expected application exception.

The [planner](../src/backportx/behavior_proposal.py) uses
[JSON Schema 2020-12](https://json-schema.org/draft/2020-12) through
[python-jsonschema](https://python-jsonschema.readthedocs.io/en/stable/validate/).
The input subset covers bounded integers, bounded strings, booleans and null.
It rejects duplicate keys, duplicate stimuli, nonportable numbers and cases
outside their declared domains. Overlap of abstract domains needs separate
review. Use example scope when a precondition cannot be expressed exactly.

## Independent execution

Freeze the original proposal bytes before repair, together with trusted
upstream and target snapshots, native binding, tests and historical artifacts.
A digest identifies bytes. Independent review determines whether to trust them.
A changed proposal requires fresh baseline evidence. Keep the proposal outside
the submitted production diff.

Each project owns the mapping from logical operations to public methods,
argument order, initial fixtures, exception categories and state accessors.
Keep executable code and verdicts out of proposals. Reject unsupported bindings.
Preserve the native test identities along with the patch and observation
digests so a reviewer can follow a case into the original report.

## API binding discovery

Install `.[python-verify,behavior]` from the checkout and review the compiler,
production snapshots and test suites before granting `--trust-tests`.
For Python, use `--language python` in both commands.

```sh
backportx bind --language java --config verification.json \
  --behavior proposal.json --out out/discovery --trust-tests --json
```

`READY_FOR_REVIEW` produces `binding.json` and `evidence.json` without reading
the candidate patch. Review the entry, argument order, setup, observations
and call sites in changed and historical tests. A maintainer or trusted CI
job should store the approved `mapping_sha256` (the digest of the evidence
file) separately from the patch author's output.

```sh
backportx verify --language java --config verification.json \
  --behavior proposal.json --auto-bind \
  --require-mapping-sha256 "$APPROVED_MAPPING_SHA256" \
  --patch change.patch --out out/verified --trust-tests --json
```

Verify derives the mapping again. The digest covers the proposal, binding,
source and test snapshots. A mismatch or insufficient evidence blocks the run.
The digest cannot establish authorship or approve the build environment and
artifacts. Original suites must pass before extra cases run.

Discovery supports snapshot repairs of existing APIs with optional preservation
clauses. It filters changed entries by the last operation segment, ignoring
case, hyphens and underscores. Java uses Tree-sitter and javac for resolved
calls, JVM signatures and a subset of property and exception patterns.
Python uses Griffe, AST and symbol tables for public module functions with
positional parameters and direct calls or one imported wrapper. Review
renames, same-arity Java overloads, dynamic dispatch and complex setup
separately using a manual binding.

## Native bindings

Install `backportx[behavior]` alongside your language dependencies. Use
`.[python-verify,behavior]` from a checkout to enable both adapters. Review the
test code, artifact, proposal and binding in a trusted environment. A binding
can select real code to execute. Keep its file and the approved digest under
maintainer or CI control, separate from the patch and agent output.

```sh
backportx verify --language java --config verification.json \
  --patch change.patch --behavior proposal.json --binding approved-java.json \
  --out out/review --trust-tests --json
```

Both flags are optional as a pair. With them, Verify requires a matching
SHA-256 of the raw proposal bytes. The [Java](../examples/behavior/java.json)
and [Python](../examples/behavior/python.json) bindings pin the same proposal.
Map `operation` to a fully qualified static Java method or Python module function
in `call`. List positional inputs in `args`. Use the language of the project
being verified. No solver or model is called.

For an instance method, supply a fully qualified zero-argument class in
`factory` and a simple method name in `call`. The following fields illustrate
the instance-specific part of a Java binding.

```json
{
  "factory": "example.Record",
  "call": "put",
  "args": ["value"],
  "void": true,
  "setup": {"initial": {"method": "set", "prefix": ["key"]}},
  "null_types": {"value": "string"},
  "state": {"current": "getValue"},
  "exceptions": {"invalid-value": "java.lang.IllegalArgumentException"}
}
```

A fresh instance is used for every case. Non-null setup inputs become the last
argument to their method after optional constant prefix arguments. Null skips
setup. Each state field maps to a zero-argument getter observed after success or
an expected exception. The exception category must resolve to an exact class.
Java exception checks use JUnit Jupiter's `assertThrowsExactly`. Use `void` for
a Java void method. Only string null casts are supported by `null_types`.
Python imports module-level functions or classes and accepts built-in or
module-qualified exception classes. Arguments, result values and state fields
are scalars. Java integers must fit int32. The proposal limit is 256 cases.
Unknown API additions, ambiguous mappings and unsupported values block verification.

1. Run the full unchanged strict gate in `original/`. A failure keeps the
   original decision and sets `behavior.status` to `NOT_RUN`.
2. For Java, locate one test class shared by upstream and historical suites
   with a test method change. For ambiguous cases, a reviewed Java `host`
   may name an existing shared top-level class. Append repair methods to a
   temporary copy and add a separate preservation class. For Python, add
   pytest modules to the copied focus and legacy trees.
3. Run the full gate again. Require the same candidate and original test
   inventories and outcomes plus each named witness. Repair cases must show
   a failure, a fix and rollback. Preservation cases must pass before and
   after the change. An extra check can veto a result. When both runs are
   needed this costs about two verification runs.

The JSON decision includes a `behavior` section with the proposal and binding
digests, case IDs, native test identities and formal status when measured.
See `initial/behavior/` (Java) or `behavior/` (Python) for the generated
sources, plan and ID map. A verified case does not constitute a range proof.

## Future proof obligation

For `scope=examples`, check each proposed outcome against the trusted reference
and candidate. For `scope=all_in_domain`, additionally request the following
relation for a nonempty, constructible domain D.

```text
For every x in D, Obs(candidate, x) = Obs(reference, x)
Obs = tagged return or mapped error, plus selected post-state
```

The reference comes from the clause kind. A finite list of expected values
does not determine a general postcondition. The range example requests two
domains of 80 integer pairs each and supplies three concrete witnesses. A
successful replay leaves both universal claims `UNPROVED`. Example-only
clauses have status `NOT_REQUESTED`.

A future backend must bind numeric semantics, state aliasing, error mapping,
environment and termination assumptions. Check the same relation separately
within each language. Evaluate OpenJML or JBMC for supported Java operations
and symbolic execution for suitable Python functions. Retain assumptions,
bounds and counterexamples. Distinguish bounded results, unknowns and
unsupported operations from a proof. Reference equivalence only covers the
declared observations. Keep formal evidence separate from regression and
historical audit decisions.

## Replay from a checkout

Use a fresh Python 3.11 or 3.12 environment and JDK 17. Run trusted fixtures only.

```sh
python -m pip install '.[python-verify,behavior]' 'wheel==0.48.0'
python -m backportx setup --download --coverage
python examples/behavior/behavior.py examples/behavior/range.json
python examples/behavior/checks.py
python examples/behavior/discovery.py
python examples/behavior/replay.py --out out/behavior
```

Use a fresh output path. Supply `--tools DIR` for an existing tool directory.
The replay invokes the CLI on the same strict samples twice per language.
Only the correct patch should pass. The conflict, ineffective patch and
missing reference must retain their original rejection decisions.
