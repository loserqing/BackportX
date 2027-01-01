# External tools and dependencies

The repository distributes BackportX under [Apache-2.0](LICENSE). Install dependencies separately. Their authors provide the corresponding terms and notices.

| Component | Version used by the demo | Role |
| --- | --- | --- |
| tree-sitter | 0.25.2 · MIT | Python bindings for parsing |
| tree-sitter-java | 0.23.5 · MIT | Java grammar |
| JDK | 17 | Java compilation and execution |
| Git | System installation | Diff and history operations |
| japicmp | 0.23.1 | API compatibility comparison |
| JUnit Platform Console standalone | 1.11.4 | Test discovery and execution |

[Python metadata](pyproject.toml) pins the parser packages. The [japicmp installer](tools/install_japicmp.py) checks the digest in [toolchain.py](src/backportx/toolchain.py). The [demo](examples/demo.py) verifies the JUnit JAR. Both accept a local file. This checkout includes no external JARs, project snapshots from the evaluation, or hosted model credentials.

The optional `behavior` extra uses jsonschema for proposal validation. Automatic mapping uses the existing Java compiler or the Python verifier’s Griffe dependency and Python standard library.

The optional Python verifier uses pytest for test execution, coverage.py for execution evidence and Griffe for API comparison. The [strict sample suite](docs/verification.md#strict-sample-suite) also uses wheel to build a local reference artifact.

Advanced workflows can use additional tools such as Maven Resolver, JaCoCo, PIT and RefactoringMiner. See the [reference](REFERENCE.md) for setup and the [handling guide](SECURITY.md) before enabling external services or test execution.
