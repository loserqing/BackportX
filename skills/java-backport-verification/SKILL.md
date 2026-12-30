---
name: java-backport-verification
description: Verify an existing Java patch backported to an older release or maintenance branch. Use for cherry-pick validation, legacy regressions, and evidence that an upstream fix survives a backport. Skip unrelated code review, dependency upgrades, and generating a patch from scratch.
---

Use the BackportX CLI for an independent check of the submitted patch. Preserve the original diff, tests, and maintenance baseline.

1. Locate the patch, the project's verification.json (or explicit config), and a fresh output directory outside source inputs. Check that the user trusts the code and authorizes test execution. A config can reference executable project code. If trust or required inputs are missing, explain what is missing. Do not invent test settings, download tools without authorization, or modify tests.
2. Check availability with `backportx verify --help`. If it is missing and the user permits installation, use Python 3.11+ in a fresh project-local virtual environment. Verify the source against https://github.com/loserqing/BackportX before installing. Install a published build with `python -m pip install "backportx==0.1.0a3"` or use a reviewed Git commit from that repository. Never substitute similarly named packages. Run `backportx doctor --verify`. When Java tooling is missing and downloads are authorized, use `backportx setup --download --coverage`. Keep the project's pinned test and coverage configuration.
3. For a trusted three-snapshot configuration run:
   ```sh
   backportx verify --patch change.patch --config verification.json --out out/verification --trust-tests --json
   ```
   Substitute the supplied paths. For a config containing only environment and target_coverage, also supply `--upstream COMMIT --target BASE` in the local Git repository. Use the unmodified maintenance revision. Never substitute a generated patch.
4. Read the JSON even for nonzero exits. Check schema `backportx.verify/v1` and match patch_sha256 to the submitted file. Only exit 0 and accepted=true support acceptance. Exit 3 requires review, exit 4 indicates a blocked run. Missing evidence or a missing report is inconclusive. Null fields are unknown. Keep legacy regressions separate from unavailable audit evidence. Inspect the linked report for test IDs and diagnostics.
5. Report the exact decision, relevant test outcomes, rollback evidence, remaining blockers and report path. Never treat a passing subset as complete evidence. Do not merge or publish automatically.
