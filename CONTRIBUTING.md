# Contributing

A useful reproducer has three small Java trees, a description of the intended change, and a check that should stay green on the old API. Use original fixtures that may be distributed with this project. Keep upstream tests separate from the implementation.

1. Install the package in an isolated Python environment with `python -m pip install -e .`.
2. Run `python -m unittest discover -s tests` with JDK 17+ and Git installed. First run `python tools/install_japicmp.py` or use the offline setup in the README.
3. For verification changes, run all three examples in the README, starting with `python examples/test_run.py /path/to/junit-platform-console-standalone-1.11.4.jar`.
4. Include a negative test showing when the proposed behavior should stop for review.

Please keep the default path independent of hosted models. Keep tests and build logs out of model requests. When evaluating a new version, separate first attempts from reruns after inspecting outcomes. Report missing inputs and incompatible test environments along with successful cases.

## Generality is a design constraint

Define the class of changes and the verification evidence before looking at a candidate's outcome. Keep project names, commit IDs, test names, paths to local artifacts and per-sample expectations in the evaluation harness. Production decisions must follow reproducible source, binary, build or test facts. Avoid branches that recognize an individual sample or waive a failure for one repository.

For a new failure, isolate the general limitation first. Provide a repository-independent fixture and a negative case that would catch over-acceptance. If the evidence does not distinguish success from failure, return a review outcome and explain what is missing. Keep past benchmark scores intact.


## Product scope

Start with a known issue, an upstream change and a target release. Use program analysis to adapt that change and evaluate regression evidence. Keep repository-wide issue discovery and generic scanning outside the CLI. Prefer compiler metadata and established tools when they already provide the required facts.
