# Inside a backport

[Back to the CLI](../README.md) · [Editable SVG](architecture.svg)

![The Java CLI repair workflow](architecture.png)

Read the first row from left to right. Follow the second row back to the report. The bottom row is the optional repair loop. Draft-only mode stops after generating a patch. The [Window example](../examples/README.md) runs classpath checks and illustrates the decisions without invoking the model or the historical audit.

## Where each decision lives

| Question | Implementation | Evidence to inspect |
| --- | --- | --- |
| What did the upstream change intend to fix? | [Contracts](../src/backportx/contracts.py) and [test selection](../src/backportx/precision.py) classify the API change and identify changed tests. | `contract.json` and the test plan |
| Does the old branch need this change? | [Applicability](../src/backportx/applicability.py) checks repeated results, test identity and exact source equality. | `applicability.json` in assessment mode |
| Which edits fit the older branch? | [Porting](../src/backportx/port.py) aligns declarations. [Dependency selection](../src/backportx/repair_scope.py) uses compiler feedback, available history and withdrawal checks. | `plan.json` and `candidate.patch` when generated |
| Which behaviors changed? | [Verification](../src/backportx/verify.py) compares baseline and candidate outcomes. [Historical acceptance](../src/backportx/acceptance.py) adds frozen test identities and additional checks. | `report.json` and, when enabled, `acceptance/decision.json` |
| Can another proposal help? | [Semantic repair](../src/backportx/semantic_agent.py) handles bounded model proposals. The [CLI](../src/backportx/cli.py) runs the local checks and selects the output. | `semantic.json` or `repair.json` where available |

## Who controls acceptance?

An upstream assertion can pass while a previously working caller fails. The [conflict example](../examples/README.md#2-a-caller-needs-the-old-behavior) reproduces that situation. New API additions have separate evidence requirements, including a check that the new method was actually exercised.

With `--deepseek-agent --repair` and the required verification inputs, the combined loop allows up to four model requests, including lookups, and at most two proposals. A repeated proposal may stop before compilation. A historical revision must clear both the normal verification checks and the historical checks. Missing evidence can block selection even when a target assertion passes.

Treat the report's `accepted` field as a decision about the supplied checks. It grants no release approval. A patch file may survive a failed run. Review the code, test scope, compatibility expectations and full downstream build before merging.

[Setup and flags](../REFERENCE.md) · [Historical workflow in Chinese](../HISTORY.md#联合语义修复) · [Model and test permissions](../SECURITY.md)
