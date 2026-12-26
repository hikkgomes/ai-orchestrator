# Relay engineering instructions

The active application is `src/ai_orchestrator/harness/`. `orch` and `aio` use its CLI. The confirmed workflow is documented in `docs/relay-contract.md`. Historical presets are not current requirements.

## Architecture

- Neon chooses the workflow within the user's task, project contract and explicit overrides. `controller.py` executes that workflow and owns task transitions, checks, review evidence, commits and integration.
- `providers.py` invokes the official subscription clients and preserves exact vendor sessions.
- `store.py` persists task state and receipts in SQLite; `workspaces.py` owns isolated Git worktrees.
- `config.py` supplies project-agnostic roles, policy and repository contracts.
- `server.py` and `oauth.py` expose authenticated MCP and local administration.
- `frontend/` contains the shared conversation interface; its bundle is packaged at `harness/web/panel.html`. Desktop, browser, mobile and MCP views use the same task state.
- `service.py` installs the per-user daemon; `bridge.py` connects Codex over stdio.

## Requirements

Keep project-specific behaviour in `.harness.toml`, never project-name branches in the controller. Preserve native Codex, Claude Code and Antigravity use outside Relay. Use the available signed-in official clients. Do not add credit or paid API fallbacks, copy credentials, or change account sign-in merely to avoid a blocker.

Forward agent replies and questions unchanged. Keep routing and status metadata separate from message text. Preserve the original request, accepted plan and decisions; do not replace them with a coordinator's paraphrase. Discussion may revise implementation details within scope, but does not expand permissions. Neon decides when stronger help or an independent review is useful.

Preserve user changes and isolate parallel writers. Workers follow their assigned scope; the integration owner handles shared commits and publication. Required checks and reviews apply to the exact candidate revision. Missing, stale or failed evidence remains visible and blocks the affected transition. Model claims and successful process exits are not acceptance evidence by themselves.

The controller owns execution. Markdown instructions guide model judgement and communication; they do not count as enforcement. Distinguish tested local code from pending deployment or production acceptance.

Isolate parallel tasks in separate Git worktrees and serialise shared integration per underlying Git repository. Preserve exact provider sessions, idempotency and recovery. Persist session and project state, not personal or cross-project memory. Exploratory ideas remain proposals until adopted. Do not import unrelated history into routing or prompts.

Remote access requires authentication and the same approval boundaries as local access. Keep administrative credentials and connection grants out of public responses. Registered folders are not an OS sandbox; project tests run with the execution user's permissions.

## Verification

Run the maintained Python suite with `.venv/bin/python -m pytest -q`. For frontend changes run `npm run check`, `npm test` and `npm run build` in `frontend/`, then verify the rendered interface. Include the rebuilt panel with source changes.

Use focused tests for message preservation, route overrides, session continuity, quota recovery, cancellation, stale evidence, authentication and execution-node ownership. Verify actual desktop/mobile and provider workflows separately from mocked tests. Do not weaken valid checks to make changes pass. Push and deploy only within task or established project authorisation.
