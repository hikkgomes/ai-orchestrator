# Relay workflow

This is the product contract, not a system prompt to prepend to every worker message.

## Conversation and routing

Neon is the user's conversational agent. It decides which work needs a plan, implementation, additional investigation or independent review, according to the task and the user's project, session and message overrides. An override takes precedence over an automatic choice. Quality takes priority over quota use, then speed.

Neon owns discovery, planning coordination, supervision and delivery. For non-coding queries that benefit from another specialist, Neon can issue a read-only consultation (`consult`) and answer the user using the verbatim specialist reply. For difficult architectural or integration decisions, Neon provides Astra with a compact factual brief, including exact constraints, relevant dependencies and uncertainties. Astra plans in a separate brief-only session with repository tools, subagents, plugins and MCP disabled. It asks Neon for precise missing evidence rather than repeating discovery. Neon checks the plan, divides work into independently verifiable increments (`split_units`) and proceeds within authorised scope. Sonnet is the implementation default; Sol is a good choice for bounded independent review. Role-specific model selections allow Astra and Sol to contribute through the same Codex subscription without sharing their native sessions. Reuse a relevant review conversation through corrections.

Sonnet implements agreed plans. Sol and Terra handle bounded analysis and verification; Opus and Fable advise on specific difficult problems only when justified and available within included usage. Specialists propose changes to Neon rather than independently expanding the agreed architecture or scope. Neon allocates work across available subscriptions; no new user-selectable planning modes or mandatory management hierarchy.

Standalone status questions use the selected conversational model in a separate read-only native session with recorded worker reports, review findings, check receipts and current controller activity. They do not acquire the task conversation lock, steer work, invalidate checks or change native task sessions and approvals. If the model is unavailable, Relay returns the actual controller operation and latest recorded evidence. Distinguish accepted increments from worker reports, open native calls from recent activity, and silence from a proven stall. Compound requests to change or continue work follow normal conversation routing.

When Neon requests a decision or pause, publish its existing reply once as the assistant message. Other blockers get either one coordinator explanation or one controller fallback notice, not both. Preserve detailed diagnostics in task evidence and keep historical messages unchanged.

## Direct discussion

Forward each agent's complete reply or question unchanged. Add only the next required action, such as "Implement this plan" or "Review these changes". Keep transport metadata, session identity and workflow state outside the message body. Do not repackage a reply as a coordinator's summary.

Provide access to the original request, constraints, accepted plan and relevant sources. Agents can challenge assumptions, discuss evidence and amend implementation details within scope. Discussion does not grant new permissions or silently change the required outcome. Continue useful progress; escalate a persistent blocker according to its cause instead of treating disagreement as automatic failure.

Planning and review can inspect relevant evidence and run permitted checks without editing implementation files, except Astra's brief-only planning which receives evidence from Neon. An implementer claiming completion with unresolved issues must continue. Unexpected changed paths require Neon's scope assessment against the original request before they can be committed. Required acceptance checks apply to the actual candidate, and their failure remains visible. Preserve exact vendor sessions and original messages across interruption and recovery.

Relay owns task history. Plans describe commit boundaries and workers leave edits for review, including when a native session resumes. If an implementer creates ordinary local commits on the isolated task branch, Relay saves their tip under `refs/relay/recovery/` and returns only that branch to the last accepted increment or the original task baseline. The transaction preserves the index and working files. Relay verifies the resulting tree, records the recovery in Details and runs fresh checks and required reviews without asking the user to resume. An already restored baseline needs no repair. Shared commits, unexpected branch changes, ambiguous history or a concurrent update require inspection. Relay reports the action needed once and keeps the Git diagnostics in Details.

## Host-specific development checks

The controller reads optional `[[routes]]` from `validation.toml` in its private data directory. Each matches one registered absolute `project` path and one exact root-level `argv`. A project file or worker cannot supply a runner. Owner-required checks, output assertions and explicit timeouts retain priority. A matching worker command can become a controller check. For discovered checks, `focused_argv` may run locally before the increment that explicitly owns `before_scope`. Relay requires the full command at that increment and on the final candidate. A failed check stays in the evidence. When the route changes, a paused candidate can go directly back through validation only if its tree, steering and recorded feedback still match.

The host owner sets `environment` and an absolute executable argument list in `runner`. Relay appends the candidate tree ID and streams a compressed Git archive on stdin. The runner must verify the tree, run the prescribed command in isolation, return success and print `Relay verified tree <id>` on a separate line. The supplied `python -m ai_orchestrator.harness.snapshot_check /absolute/path/to/profile.toml` receiver expects a private, existing parent `directory`, fixed `argv`, optional `pins` mapping trusted launcher paths to Git blob IDs and an optional `log_glob` for tool logs. It accepts regular files and directories only. Use authenticated transport and a trusted launcher that enforces the project's resource and credential boundaries. The temporary directory alone provides no process sandbox. These checks do not certify deployment or runtime acceptance.

## Review evidence

Every implementation and reconciliation review uses the locally installed Dissect diff workflow. A standalone audit of existing or whole-repository code uses Dissect full; a standalone change review uses Dissect diff with the requested Git base. The coordinator chooses the scope from the request, without new user-facing modes.

Relay runs Dissect's shared context builder before the reviewer, with the original user intent and exact Git scope. It retains the full report outside the checkout and provides a compact index and read-only references to the report and canonical skill instructions. Unchanged evidence is reused across reviewers and retries. A changed working tree, index, base, intent or skill invalidates it. The review receipt identifies the evidence used.

If Dissect reaches its default five-minute limit, Relay discards the incomplete output and retries the local build once with a 15-minute limit. It records the retry in Details and keeps the saved changes and passed checks. Explicit project limits still apply. Missing or invalid evidence and a second timeout block review. Relay reports the timeout once without asking a model to interpret old progress reports.

The reviewer follows Dissect's semantic workflow, traces relevant dependencies, falsifies candidates and verifies surviving findings. Deterministic matches are not findings, and unverified checks remain explicit. Relay does not automatically approve Dissect's optional dynamic command or mutation plans. Configured controller checks remain authoritative. Install both Dissect skills on every execution host that performs reviews.

## Context and resources

Persist conversations and project state needed for continuity. Do not build personal or cross-project memory, import unrelated history or turn exploratory ideas into requirements. Load task-relevant project rules and references selectively.

Use the available signed-in official clients without copying credentials or silently changing accounts. Use baseline subscription allowances only. Do not automatically consume credits, paid APIs or overages. If a provider is unavailable, switch only when the alternative can preserve the required quality and capabilities; otherwise retain state, wait and resume. Distinguish model-specific limits from whole-account exhaustion and avoid retrying an exhausted account through another model during the same recovery cycle. Show the actual route used. Persist native terminal token counters with the received worker reply, including failed or metadata-repair turns when the client reports them. Preserve the existing Codex subscription preflight windows in progress events. Do not estimate unreported usage, equate token counts with subscription units, or combine providers' cache and reasoning counters into a misleading total.

## Applications and execution

Provide a standalone Mac app, a lightweight installable Android client with native alerts, and authenticated browser access to the same conversations, approvals and results. The Android app uses the shared workspace UI and a device-scoped, acknowledged notification inbox; notifications never require another browser's permission. Support execution on the local Mac and configured remote execution hosts. Isolate parallel tasks in separate Git worktrees, serialise shared integration per repository and preserve work when a client disconnects. Route approval and completion notices to the active session and the user's available notification channel.

Collapse worker conversations by default while keeping their exact contents inspectable. Provide normal programming workspace capabilities without filling the interface with workflow narration or implementation detail. Native Codex, Claude Code and Antigravity remain usable independently with their ordinary capabilities.

Routine in-worktree reads, edits, searches and local development commands run autonomously without interrupting the user. Verified local changes apply automatically by default unless the user explicitly asks to leave them on a branch. Non-fatal worker errors route back to Neon to reason, adjust instructions or route, and continue; Relay pauses for the user only on missing credentials or quota with no quality-preserving fallback, unrecoverable Git or merge conflicts, unrequested destructive or external actions, or genuine product ambiguity.

Publication and deployment permissions depend on the prompt and project. When the user explicitly requests a push, PR or deployment, Relay honours it unless the optional "Confirm before publishing" toggle is enabled. A model reply cannot expand those permissions. Report verified outcomes and remaining limits without inventing success.
