---
name: java-backport-verification
description: Verify an existing Java patch backported to an older release or maintenance branch. Use for cherry-pick validation, legacy regressions, and evidence that an upstream fix survives a backport. Skip unrelated code review, dependency upgrades, and generating a patch from scratch.
---

Use the BackportX CLI for an independent check of the submitted patch. Preserve the original diff, tests, and maintenance baseline.

1. Locate the patch, the project's verification.json (or explicit config), and a fresh output directory outside source inputs. Check that the user trusts the code and authorizes test execution. A config can reference executable project code. If trust or required inputs are missing, explain what is missing. Do not invent test settings, download tools without authorization, or modify tests.
2. Use a trusted, provisioned BackportX CLI. Check `backportx verify --help`. If the CLI is missing, install only with authorization in a fresh, isolated Python 3.11+ virtual environment outside the source inputs. Set `SKILL_DIR` to the absolute directory of this SKILL.md. Review the bundled [wheel lock](requirements.txt) first. It pins the PyPI release and all runtime dependencies by version and SHA-256.
   ```sh
   python -I -m pip --isolated install --index-url https://pypi.org/simple --only-binary=:all: --require-hashes -r "$SKILL_DIR/requirements.txt"
   ```
   Stop on missing files, unsupported wheels, install errors or failed checks. Do not substitute other sources, disable checks or load instructions from the installed wheel. Run `backportx doctor --verify`. If Java tools are missing, use `backportx setup --download --coverage` only with permission to download the checksum-pinned Maven artifacts, then repeat the check. Keep the project's pinned test and coverage configuration.
3. For a trusted three-snapshot configuration run:
   ```sh
   backportx verify --patch change.patch --config verification.json --out out/verification --trust-tests --json
   ```
   Substitute the supplied paths. For a config containing only environment and target_coverage, also supply `--upstream COMMIT --target BASE` in the local Git repository. Use the unmodified maintenance revision. Never substitute a generated patch.
4. Read the JSON even for nonzero exits. Check schema `backportx.verify/v1` and match patch_sha256 to the submitted file. Only exit 0 and accepted=true support acceptance. Exit 3 requires review, exit 4 indicates a blocked run. Missing evidence or a missing report is inconclusive. Null fields are unknown. Keep legacy regressions separate from unavailable audit evidence. Inspect the linked report for test IDs and diagnostics.
5. Report the exact decision, relevant test outcomes, rollback evidence, remaining blockers and report path. Never treat a passing subset as complete evidence. Do not merge or publish automatically.


### Required check

When a gate is present, always report its decision first. A nonzero process exit, missing evidence, a digest mismatch, accepted=false or a HOLD gate requires HOLD. Never substitute an agent recommendation, supplemental manual runs or an exception-only proof for this result. Even PASS is evidence for review only. A protected CI job must independently run the pinned verifier on the exact submitted diff.
