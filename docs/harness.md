# Relay operation and architecture

## Responsibilities

The Python controller owns durable state, task/worktree ownership, provider calls, validation, required reviews, adaptive repair, granular commits and task-authorised integration. The Google coordinator reasons about the user's request and proposes structured actions. Markdown instructions remain context for judgement and style.

The Codex panel calls MCP tools directly. It does not depend on GPT relaying each message. The local browser panel uses the same server and data. A remote Gemini connection can create external conversations and control the same tasks through authenticated MCP; native vendor chat histories are separate.

Google Antigravity (`agy`) coordinates conversations. In automatic mode, it selects an allowed implementer and a different reviewer for each increment using the request, versioned guidance and factual run observations. In manual mode, the controller enforces the conversation's selected pairing. Each increment records its actual route and reason. Executable locations and allowed model options are owner configuration; a conversation or repository cannot replace a configured client executable.

## Conversations and projects

The interface starts with an unbound draft. **New chat** does not select a project automatically. The composer can open a folder, create a project or use a recent project. A first send creates the conversation atomically with its selected project and chat settings; an idempotency key prevents duplicate conversations after a connection failure.

Opening a folder registers its existing Git repository without changing its files. Creating a project makes a new empty directory and a signed empty initial commit with the owner's Git identity. It never adopts an existing directory, stages pre-existing files or disables signing. Failed creation leaves any created folder intact with an actionable error. The native bridge uses the documented OpenAI directory picker only when the host advertises that extension. Otherwise the Mac service uses the operating-system folder picker; direct path entry remains available.

Each conversation stores its own instructions, automatic or manual provider routing and model/effort selections. Model choices are discovered through the configured official clients: Codex app-server `model/list`, Claude Code's SDK initialisation response and Google Antigravity's `models` command. These operations submit no model turn. Each model carries its own supported reasoning choices, source and availability. Google reasoning variants remain exact model identifiers.

Discovery runs concurrently with a bounded timeout for each provider. The controller checks on startup and before new work; snapshots and event polling never launch clients. The app can explicitly refresh the catalogue. Saved lists are marked stale after a restart, a detected client/profile change or expiry, and failed discovery remains visible. Owner-configured `[session_options.<provider>]` alternatives and the current provider configuration remain labelled as configured rather than falsely verified. Credentials and executables cannot be overridden through chat settings. A revision check prevents concurrent settings edits from overwriting one another.

Settings are captured for each queued turn and each newly started implementation. Editing a conversation does not reroute a turn already being answered or work already running. New chats start independently. The coordinator provider remains fixed for a conversation so that vendor session identifiers are never reused across providers.

The sidebar lists conversations across projects, with search, titles and status. Implementation progress and evidence appear inside the associated chat. Existing work created through the CLI or another client remains accessible through the advanced background-work view without inventing conversation messages.

## Adaptive routing and knowledge

Advanced provider knowledge exposes owner preferences, sourced and dated notes, and observations from local provider receipts. Notes can describe strengths, limitations, preferences or provider-specific prompting styles. Relevant prompting styles are included in the assigned provider's instructions. They cannot waive controller checks, independent review or commit ownership. These global defaults are separate from the visible **Chat settings** for an individual conversation.

The coordinator reads the current guidance and available models when planning. The controller validates its choices against `[routing].allowed_implementers`, `allowed_reviewers` and any additional `required_reviewers`. It rejects self-review and routes with no independent reviewer. Explicit chat model pins take precedence over a coordinator proposal. Unpinned coding providers can use a different model and supported reasoning level for each increment. Each increment records its resolved provider profiles, and model changes use separate worker sessions. A provider failure blocks the recorded route; it does not silently substitute another model.

Knowledge revisions are saved in SQLite. Owner edits use an expected revision to prevent lost updates. Run observations refresh before planning and when a task finishes, blocks or stops. They count recorded attempts, outcomes and distinct tasks by provider, model and role; differing tasks and retries make them unsuitable as a quality ranking. **Refresh evidence** does not fetch new web sources or rewrite owner notes.

Every task saves its guidance and route snapshot. Editing preferences affects future plans. Existing tasks retain their routes, required reviewers and provider sessions when resumed. Tasks created before adaptive routing retain their original recorded review policy.

## State and recovery

macOS data lives in `~/Library/Application Support/ai-orchestrator/harness/`. Other systems use `~/.local/share/ai-orchestrator/harness/`. `--data-dir` selects another store.

SQLite holds conversations, messages, tasks, units, events, provider receipts and knowledge revisions. Task worktrees remain under the data directory. Session IDs are persisted as soon as the official client reports them. Reopening an interface reads existing state. A resumed provider call uses its exact saved session; failed resumption does not silently create a replacement conversation.

A stopped or interrupted task retains its changes and evidence. Resume continues from its recoverable state. Already completed implementation is not repeated solely because the required reviewer was unavailable. Changed candidates invalidate earlier acceptance evidence. The controller stops its known process groups during cancellation/recovery without killing unrelated client sessions.

The per-user macOS service is `local.ai-orchestrator.harness`. Logs are in the data directory's `logs/`. `orch doctor` checks configuration, executable versions, available official authentication checks and daemon health without model calls. The Google client has no separate auth-status verb, so a requested turn establishes its login status.

## Work, checks and commits

A task starts from the actual selected Git working tree, including staged and unstaged changes and non-ignored untracked files. Relay creates a local baseline and isolated task worktree without stashing, resetting, staging or committing the original checkout. One actively running task owns the repository; blocked tasks keep their independent worktree without preventing unrelated work.

The coordinator divides the goal into coherent increments and chooses suitable planning, implementation, review and checks. Predicted file lists guide work rather than forbidding necessary in-scope edits. Explicit project requirements still apply, and review covers actual changed files.

After implementation, the controller runs checks itself and obtains each required independent review. Receipts identify the provider, requested/observed model information available from the client, session, candidate tree and source commit. A successful exit alone is insufficient: malformed results, denied tools, incomplete review coverage or missing evidence block acceptance.

Failed checks or review findings trigger corrections and discussion while useful progress continues. Accepted increments get individual commits. Workers do not create unreviewed delivery history.

Ordinary authorised implementation can integrate automatically; **Apply changes** remains for tasks explicitly kept separate. An unchanged clean source fast-forwards. Existing staged or unstaged work stays intact when applying verified changes to a dirty source. If the source changes, Relay reconciles in isolation, resolves ordinary conflicts through the implementer and re-verifies the resulting tree. Real unresolved conflicts preserve both versions. Relay never automatically publishes private task branches.

## Validation contract

`[validation].discover = true` finds recognised commands in existing project tooling, including `package.json` typecheck/lint/test scripts and configured pytest projects. Owner-authored `[[validation.checks]]` entries are combined with discovery and take precedence on duplicate argument-list/working-directory identities.

Coordinator and remote proposals select approved commands; they do not authorise arbitrary commands. The controller preserves the owner's timeout and output assertions. New tooling introduced by a worker cannot silently expand the current task's approved commands. Add an intentional new command to `.harness.toml` before starting work that needs it.

```toml
[policy]
require_checks = true

[validation]
discover = false

[[validation.checks]]
argv = ["python3", "-m", "pytest", "-q"]
cwd = "."
timeout_seconds = 300
expect_stdout = "passed"
reject_output = "SKIPPED"
```

Arguments are passed without a shell. The command working directory stays within the task worktree. This is a command trust policy, not an operating-system sandbox: approved checks execute project code with the service user's permissions. Register only repositories you intend the service to work on.

Set `require_checks = true` where no code unit should be accepted without a check. With the default false, units without discoverable/configured checks explicitly record that no checks ran; they do not manufacture a passing result.

## Runtime acceptance

Local code readiness and deployment acceptance are separate. A project can declare required acceptance gates:

```toml
[[acceptance.gates]]
name = "Deployment smoke test"
environment = "Linux production host"
description = "Run the deployed service smoke test and inspect its output."
required = true
```

These requirements remain visible as pending. The controller does not execute remote deployment checks or provide an operation to record their external completion. Track that verification separately. `ready` and `integrated` describe code state, not completion of those gates.

## Interfaces and authentication

The local daemon binds only to loopback. `orch open` opens the panel with a one-time bootstrap presentation of the local bearer credential in the URL fragment. The fragment is exchanged for an HttpOnly, SameSite browser cookie and removed from the address. It is not sent to the server in a URL or access log. The credential itself remains a reusable private owner credential, not an OAuth access token.

The Codex stdio bridge reads the private local connection settings and forwards MCP tools/resources through the maintained SDK. The panel resource advertises both global and thread entrypoints. Native Codex model selection and native conversation history are unchanged.

The bridge additionally exposes nineteen app-only owner tools covering routing knowledge, folder/project actions, chat creation/settings/search/rename, message retries, live approvals, attachments, diffs, file browsing and model discovery. They call the private authenticated local HTTP API. The public MCP catalogue does not contain these tools, and OAuth credentials cannot invoke the local API. Public task results expose their routing decisions and revision numbers, not the full private guidance snapshot.

The private plugin is `ai-harness@henrique-harness`; its global entrypoint is `codex://plugins/ai-harness@henrique-harness/app/harness_open_workspace`. See [the local plugin instructions](../integrations/codex/README.md) for installation. `orch open` opens the same workspace in a local browser. Verify native rendering separately from the bridge handshake.

Remote access requires an independently configured HTTPS reverse proxy. Start the daemon with `--public-url https://YOUR-HOSTNAME` and forward to `http://127.0.0.1:8765`, preserving the public Host header. Public hosts accept OAuth discovery, registration, consent and authenticated MCP. They cannot use local owner APIs or the local credential.

OAuth uses PKCE, exact registered redirect matching, single-use codes, resource-bound access tokens, stable refresh tokens and revocation. A new connection waits for local owner approval. Compare the matching code and inspect the callback, resource and scope in the local panel. The remote consent page never asks for the local owner token. Tokens and grants are stored privately; bearer values are hashed in the durable OAuth store.

[Google's current custom-app requirements](https://support.google.com/gemini/answer/17209137?hl=en) include being 18 or over and in the US, a personal Google Account, English, and History enabled. [Developer Mode](https://developers.google.com/connected-apps/mcp/dev-mode/usage) exposes schema synchronisation and tool-call events. OAuth and schema discovery must be checked separately from a model actually invoking a tool.

For native Mac and mobile use, see [Using Relay](RELAY.md). Remote browser devices use short-lived, single-use pairing links and revocable device cookies rather than the local owner credential. Pairing management remains owner-only. Configured peer connections allow a paired device to switch execution hosts without changing the owner of existing work. Deployment addresses, local permissions, account selection and verification records belong outside the source checkout.

## Development and protocol references

Run `.venv/bin/python -m pytest -q` for the maintained suite. In `frontend/`, use Node 24 LTS (24.15 or newer), then run `npm ci`, `npm run check`, `npm test` and `npm run build`. The frontend tests cover Markdown sanitisation, host layout insets, draft/chat separation, settings validation, project-bound actions and revision conflicts; the build parses the final embedded JavaScript. The resulting self-contained HTML is package data and needs no CDN or Node.js runtime to serve it.

References for the integration boundaries:

- [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp)
- [OpenAI app UI](https://developers.openai.com/plugins/build/chatgpt-ui)
- [OpenAI directory selection extension](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#resource-selection)
- [MCP Apps SDK](https://apps.extensions.modelcontextprotocol.io/api/classes/app.App.html)
- [Antigravity headless client](https://antigravity.google/docs/cli/headless/)
- [Claude Code headless client](https://code.claude.com/docs/en/headless)
- [Google custom MCP connections](https://developers.google.com/connected-apps/mcp/dev-mode)
- [Google OAuth requirements](https://developers.google.com/connected-apps/mcp/oauth)
