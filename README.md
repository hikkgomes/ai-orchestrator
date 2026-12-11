# Relay

Start a chat, open a folder or create a project, and tell Gemini what you need. Relay keeps your messages, agent choices, progress, reviews and commits together in the native Mac app, Codex or a browser.

Each chat has its own instructions and agent settings. Let Gemini choose automatically, or select the builder and reviewer yourself. Choose each provider's model and supported reasoning level from your signed-in clients' current choices. Relay enforces independent review and runs approved checks before committing each change.

**[Read the user guide](docs/USER_GUIDE.md)** for conversations, projects, chat settings, longer work and recovery.

## Install from this checkout

Requires Python 3.11+, Git, and signed-in official `agy`, `codex` and `claude` clients. Node.js is needed only for frontend development; use Node 24 LTS, version 24.15 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/orch doctor
.venv/bin/orch install-service
.venv/bin/orch projects add /absolute/path/to/repo --name MyProject
.venv/bin/orch open
```

`install-service` installs a per-user macOS LaunchAgent. On other systems, run `orch serve` with your service manager. Work and conversation state are stored outside the source checkout. The execution host must be awake and online for its workers to run. On macOS, run `.venv/bin/orch install-app` to install Relay in /Applications, then open Relay from Finder.

Use [examples/harness-config.toml](examples/harness-config.toml) for global roles and policies. Save your chosen configuration as `~/Library/Application Support/ai-orchestrator/harness/config.toml` on macOS. Project-specific checks and acceptance requirements belong in the repository's `.harness.toml`; see [examples/project-harness.toml](examples/project-harness.toml).

## Use from Codex

Install the private local plugin using [integrations/codex/README.md](integrations/codex/README.md). It connects the existing daemon and adds the **Relay** workspace entrypoint. Its internal plugin identifier is retained so existing installations and saved work continue to connect. Once installed, open:

```text
codex://plugins/ai-harness@henrique-harness/app/harness_open_workspace
```

On macOS, pass that URL to `open`. Run `orch open` to use the same workspace in your local browser.

Inside Relay, use its **Gemini** message box and **Send** button. Messages go directly to the configured Google coordinator. The floating Codex **New chat / Do anything** composer belongs to the host app and uses its selected OpenAI model. Relay reserves the host's supplied safe area so the two controls do not overlap. Closing Relay does not cancel its work.

For a CLI-only connection, the stdio bridge can also be registered directly with `codex mcp add`. Avoid enabling both registrations for the same application.

## Use from Gemini

The server implements an HTTPS MCP endpoint with OAuth, PKCE and local owner approval. A public HTTPS transport must first be configured to forward to the local daemon while preserving the original Host header. Gemini developer-mode availability and Google's acceptance of the integration must be verified for the account.

Start or install the service with `--public-url https://YOUR-HOSTNAME`, then connect Gemini to `https://YOUR-HOSTNAME/mcp`. Approve the matching request in the local harness. Public access cannot register local folders or approve connections. This shares harness tasks and evidence, not the native conversation history of Codex or Gemini.

After connecting, select **AI Harness** in Gemini and ask it to list registered projects. Check the returned tool result before starting work. OAuth connection and tool discovery alone do not confirm that the selected Gemini model will invoke the tools.

[Google's current requirements](https://support.google.com/gemini/answer/17209137?hl=en) include being 18 or over and in the US, a personal Google Account, English, and History enabled. See [Developer Mode](https://developers.google.com/connected-apps/mcp/dev-mode/usage) for schema synchronisation and tool-call debugging.

## Everyday workflow

1. Select **New chat**, then open a folder, create a project or choose a recent project beside the message box.
2. Talk to Gemini. Ask a question or describe a change in the same conversation. There is no separate work-starting form. Optional chat settings control this conversation's agent choices and instructions.
3. Relay creates an isolated Git worktree, calls each step's builder, runs approved checks and obtains another provider's review.
4. Failed checks or reviews lead to bounded repair attempts. Missing access, authentication or required evidence blocks progress visibly.
5. Each completed increment becomes a commit. Use **Apply changes** to fast-forward a clean, unchanged source branch.

You can ask for status, steer running work, stop or resume it. The controller preserves the task, branch, evidence and exact vendor sessions. It does not silently push or deploy code.

Recent chats span projects. Switching chats does not stop other work. Different repositories can run concurrently up to the configured limit; additional work waits for a slot. Only one unfinished run owns a repository at a time.

## Routing knowledge

Chat settings are independent of global provider knowledge. Advanced provider guidance stores sources, dates and factual observations from saved run receipts. The coordinator considers that evidence in automatic mode; explicit chat choices are enforced by the controller. Run counts are not quality rankings.

Each run saves the chat settings, knowledge revision, chosen pairings and reasons used for its plan. Changes affect future work; they do not silently reroute an active implementation. Owner controls are available in the local browser and Codex panel and are not exposed through the remote Gemini connection.

## Useful commands

```sh
orch doctor
orch projects list
orch chat --project MyProject
orch status
orch task TASK_ID
orch events --task TASK_ID
orch steer TASK_ID 'Keep the existing public API'
orch cancel TASK_ID
orch resume TASK_ID
orch integrate TASK_ID
orch uninstall-service
```

Uninstalling the service retains conversations and task worktrees. `aio` is an alternative command name. The old experimental CLI workflow has been superseded by this service and panel; old `init`, `sync`, `update` and interactive-shell instructions do not apply.

## Development

```sh
.venv/bin/python -m pytest -q
cd frontend
npm ci
npm run check
npm test
npm run build
```

The build checks the final embedded JavaScript and writes the self-contained panel into the Python package. The frontend tests cover Markdown sanitisation, host layout insets, draft/chat separation, settings validation, project-bound actions and revision conflicts. See [docs/harness.md](docs/harness.md) for architecture, configuration, trust boundaries and recovery behaviour. `docs/legacy/` retains design notes and disabled presets from the previous CLI.
