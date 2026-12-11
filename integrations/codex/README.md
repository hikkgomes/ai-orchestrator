# Relay in Codex

This package connects the existing local controller to a supported Codex plugin
entrypoint. It starts only the stdio bridge, not another controller. It contains
no authentication tokens, provider credentials, hooks or instructions to relay
messages through Codex's native model.

The display name is **Relay**. Its existing `ai-harness@henrique-harness`
identifier stays stable, so upgrading does not create a second workspace or
replace saved conversations. Version 1.3.0 adds signed-in client model discovery
and separate provider, model and reasoning choices to each conversation's
settings. Folder opening and project creation remain beside the message box.
The bridge exposes 14 shared tools and eleven app-only controls for local owner
actions, including model refresh.

Worker invocations disable this plugin and its MCP connection only for that
worker. The MCP override keeps the transport locator reported by the official
client, because an enabled-only entry can shadow a plugin transport and prevent
Codex from starting. Global configuration and unrelated plugins remain intact.

The portable MCP configuration launches the contained executable
`./scripts/harness-mcp`. That generated script safely quotes the selected
`orch` and data-directory paths, then replaces itself with the stdio bridge.
It contains no credentials. Codex rejects absolute executable paths directly
in a portable `mcp.json` command.

Prepare the package with the installed executable and existing state directory:

```sh
python integrations/codex/prepare.py \
  --root /absolute/path/to/private-harness-catalog \
  --orch /absolute/path/to/ai-orchestrator-harness/.venv/bin/orch \
  --data-dir '/absolute/path/to/Library/Application Support/ai-orchestrator/harness'
```

Run the documented local installation commands from the user's normal Codex
environment, where Codex uses the same configuration as the desktop app:

```sh
codex plugin marketplace add /absolute/path/to/private-harness-catalog --json
codex plugin add ai-harness@henrique-harness --json
```

After the plugin is installed and enabled, disable any direct `ai-harness` MCP
registration to avoid duplicate tools. Do not remove unrelated MCP servers or
plugins. The plugin's MCP server key is `ai-harness`.

The installation result supplies the actual plugin identifier. For this catalog,
the documented global-entrypoint URL is:

```text
codex://plugins/ai-harness@henrique-harness/app/harness_open_workspace
```

Use the URL only after installation reports that identifier. Opening it does
not send a message to a native conversation. A desktop app refresh or restart
may be needed for marketplace changes; do not interrupt active sessions solely
to refresh the catalog.

The local panel and native Codex conversation are separate. Browser verification
of the same HTML does not establish that the native panel rendered successfully.
When Codex discovers the global workspace entrypoint, the plugin detail page
offers **Open plugin**. **Try now** opens the plugin's chat flow; it does not
confirm that the workspace was discovered.

Use Relay's **Gemini** message box. The floating **New chat / Do anything**
composer belongs to Codex. The plugin cannot remove it through the supported
SDK. Relay responds to the host's `safeAreaInsets`, including changes when that
composer expands or collapses, to keep its own controls clear.

**Open folder** uses the host's directory selection extension when advertised.
The installed client currently exposes ordinary elicitation without that
extension, so Relay uses a macOS folder picker. **Enter path** is always
available. Picker cancellation does not trigger a second dialog or an error.

## Official references

- [Local packaging and marketplace setup](https://developers.openai.com/plugins/build/plugins)
- [CLI plugin installation commands](https://learn.chatgpt.com/docs/developer-commands)
- [Local stdio configuration](https://developers.openai.com/plugins/deploy/desktop-only)
- [Global entrypoints and deep links](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#deep-links)

These are private local files. The public plugin submission process is not part
of this installation.
