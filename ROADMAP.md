# Directions under consideration

BackportX focuses on one maintenance task at a time. A maintainer supplies an upstream Java change and an older branch, then reviews the resulting diff and evidence. These are proposed directions without release dates.

1. **Make blocked runs easier to diagnose.** Identify the missing binary, fixture or test identity that prevents a comparison. Check progress by replaying the same inputs in a fresh environment.
2. **Measure the value of repair proposals.** Compare against the same local draft and frozen tests. Separate duplicate proposals, newly fixed assertions, new regressions and strict passes.
3. **Evaluate on unseen maintenance changes.** Freeze inputs, tool versions and acceptance criteria before the first run. Report blocked, already passing and conflicting cases separately. Preserve the original denominator.

The CLI leaves issue discovery, repository hosting, approval and deployment to the maintainer's existing tools. See [evaluation](EVALUATION.md) for the evidence behind these priorities.
