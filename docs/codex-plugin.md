# BackportX desktop plugin

The [project-level skill](../README.md#enable-java-backport-checks-in-codex) works without a directory listing. This package makes the same workflow available across repositories through a desktop plugin. Choose one route in each environment to avoid duplicate suggestions.

## Build and inspect

From the BackportX checkout with Python 3.11 or later, run

```sh
python3 tools/package_plugin.py
unzip -l out/codex/backportx-0.2.0.zip
```

The build prints the archive's SHA-256. It includes the Codex manifest, SVG, license, privacy notice, and the three files of the reviewed Java verification skill. No Python runtime, project sources, customer examples, MCP server or hooks are bundled. The plugin and CLI have independent versions.

## Test before submitting

Use a disposable directory and a clean desktop profile. Extract the ZIP under `plugins/backportx/` in that directory, with `.codex-plugin/plugin.json` directly inside the plugin folder. Create `.agents/plugins/marketplace.json` in the disposable directory.

```json
{
  "name": "review-local",
  "interface": {"displayName": "BackportX local review"},
  "plugins": [{
    "name": "backportx",
    "source": {"source": "local", "path": "./plugins/backportx"},
    "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
    "category": "Developer Tools"
  }]
}
```

Add this local marketplace and install the plugin in the test profile. In a new local project session check that the skill appears once. With the CLI the corresponding commands from the disposable directory are

```sh
codex plugin marketplace add "$PWD"
codex plugin add backportx@review-local
codex plugin list --marketplace review-local
```

Try a trusted [existing Java patch](../REFERENCE.md#external-patch-verification) with a prepared test environment. Confirm that the report matches the supplied patch digest, identifies legacy regressions and separates missing evidence. Without authorization to run tests the skill must stop. A request to create a new patch from scratch falls outside the skill.

## Public directory checklist

1. Check the publisher identity and the public project, support and [privacy](../PRIVACY.md) links. Verify that they are public and accurate for the selected developer. Build again after changing any file.
2. In [OpenAI Platform](https://platform.openai.com/plugins), select the publishing organization and project. Use a verified individual or business identity with owner or Apps Management Write access.
3. Upload the ZIP as **Skills only**. The Codex manifest declares `requires_local_executor` because verification needs the local toolchain. If the field is rejected, confirm desktop submission access with OpenAI. Keep the local flag.
4. Resolve metadata and skill scan findings. Review the visible listing and attestations with the publisher. Submit for review and wait for approval. Publishing is a separate action.

A local marketplace install does not publish the plugin. A public listing does not ensure automatic selection. Changes to metadata or the skill require another package review. Adding an MCP server to an existing skills-only listing is currently unsupported.

[Desktop submission](https://developers.openai.com/plugins/deploy/desktop-only) · [Upload requirements](https://developers.openai.com/plugins/deploy/submission) · [Plugin guidelines](https://developers.openai.com/plugins/plugin-guidelines)
