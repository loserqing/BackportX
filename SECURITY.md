# Working with code and test artifacts

Generation uses the files you select. Treat output as source code from a contributor, review the entire diff, and use a disposable checkout. The CLI never approves a deployment. It does not establish that a product is safe or that a security issue is fixed.

Verification runs supplied Java code, JUnit tests, test extensions and any explicitly configured test agent with your user permissions. The standalone CLI has no operating-system sandbox. Use a clean isolated build environment without credentials and with network access disabled when appropriate. A manifest is a trust decision. Validate its entire classpath, resources, test roots and tools before using it. Do not combine unreviewed remote code generation and local execution on sensitive machines.

The optional DeepSeek path sends selected method declarations, upstream additions, and related type context to the provider. Review source permissions before opting in. Keep API keys in the process environment, never in the source tree. Treat all output folders as private. Logs, JUnit XML, binary overlays, method names, patches and absolute paths may contain confidential information.

Before sharing a report, remove source and sensitive details. Use a minimal constructed example and give the CLI, JDK and Python versions. For sensitive reports, use private reporting if enabled by the repository owner. Do not put credentials, customer code or unpublished details in public issues.

When verifying new methods the CLI may repeatedly execute the same trusted tests with altered local copies of candidate classes. Use disposable test resources. Keep candidate/checks out of any deployable artifacts.

Object controls can re-run public constructors, record accessors and collection operations. The missing-method check uses a throwaway compiled class copy. Keep probes in a disposable test environment with no external side effects.

The optional `--deepseek-agent` mode sends additional production method excerpts, previous proposed method bodies, diagnostic categories and aggregate test outcomes to the model. It can execute verification repeatedly before the final run. Keep sensitive sources and test fixtures out of supplied production snapshots. Enforce isolation at the OS or container boundary. Method-scope checks do not sandbox generated code.

The optional GPT path uses a signed-in Codex CLI. Selected production code and, depending on mode, structured verification feedback can leave your machine. Review provider settings and permissions before enabling either provider. The bundled demo and CI checks require no hosted model credentials.
