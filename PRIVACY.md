# BackportX plugin privacy

This notice covers the BackportX plugin and its Java backport verification skill, maintained by [loserqing](https://github.com/loserqing). The workflow uses a local command-line verifier. The project operates no hosted verification endpoint, user database or analytics service for this plugin.

## Data used for verification

The agent and the verifier work with the patch, source snapshots or Git revisions, test and coverage configuration, compiled classes, dependencies and test results you select. These files and logs can include personal information such as author names, usernames in paths, or test data. They are used to reproduce an upstream change, compare maintenance behavior and report missing evidence.

The verifier writes local artifacts, including source extracts, tool output, file paths, hashes and test identifiers. It does not upload your project to the maintainer or call a model for the verification step. The host assistant may send prompts, files and command results to its model provider under your host settings and agreement. Local execution does not make the assistant offline.

## Other recipients

Installation and setup may contact npm, GitHub, skills.sh, PyPI and its file hosts, or Maven Central. These services may receive ordinary network and package request data such as IP address, client version and package name. Their own privacy and retention policies apply. The documented project install disables optional Skills CLI telemetry.

Java builds, tests, plugins and test agents can run code with your permissions, read local data or contact other services. Use reviewed inputs, a disposable environment without credentials and network restrictions appropriate to your project. Keep sensitive data out of test fixtures and shared reports.

## Retention, controls and support

No copy of verification data is retained by the maintainer through this workflow. Local files remain until you or your environment remove them. You control the inputs, installation permissions, output directories, and whether to share any results. Delete local review directories, cached tools and virtual environments when finished. Uninstalling the plugin does not delete those files or your host conversation history.

If you voluntarily open a [public issue](https://github.com/loserqing/BackportX/issues), your GitHub account name and posted content are visible to the public. Maintainers use that information for support. Posts can persist in the issue history until edited or removed under GitHub's controls. For privacy questions or removal requests, reference the issue number without reposting sensitive content. Never post private source, tokens or raw customer logs.
