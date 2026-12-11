# Relay workflow

This is the product contract, not a system prompt to prepend to every worker message.

## Conversation and routing

Neon is the user's conversational agent. It decides which work needs a plan, implementation, additional investigation or independent review, according to the task and the user's project, session and message overrides. An override takes precedence over an automatic choice. Quality takes priority over quota use, then speed.

Neon owns discovery, planning coordination, supervision and delivery. For difficult architectural or integration decisions, Neon provides Astra with a compact factual brief, including exact constraints, relevant dependencies and uncertainties. Astra plans in a separate brief-only session with repository tools, subagents, plugins and MCP disabled. It asks Neon for precise missing evidence rather than repeating discovery. Neon checks the plan, divides work into independently verifiable increments and proceeds within authorised scope. Sonnet is the implementation default; Sol is a good choice for bounded independent review. Role-specific model selections allow Astra and Sol to contribute through the same Codex subscription without sharing their native sessions. Reuse a relevant review conversation through corrections.

Sonnet implements agreed plans. Sol and Terra handle bounded analysis and verification; Opus and Fable advise on specific difficult problems only when justified and available within included usage. Specialists propose changes to Neon rather than independently expanding the agreed architecture or scope. Neon allocates work across available subscriptions; no new user-selectable planning modes or mandatory management hierarchy.

## Direct discussion

Forward each agent's complete reply or question unchanged. Add only the next required action, such as "Implement this plan" or "Review these changes". Keep transport metadata, session identity and workflow state outside the message body. Do not repackage a reply as a coordinator's summary.

Provide access to the original request, constraints, accepted plan and relevant sources. Agents can challenge assumptions, discuss evidence and amend implementation details within scope. Discussion does not grant new permissions or silently change the required outcome. Continue useful progress; escalate a persistent blocker according to its cause instead of treating disagreement as automatic failure.

Planning and review can inspect relevant evidence and run permitted checks without editing implementation files, except Astra's brief-only planning which receives evidence from Neon. An implementer claiming completion with unresolved issues must continue. Unexpected changed paths require Neon's scope assessment against the original request before they can be committed. Required acceptance checks apply to the actual candidate, and their failure remains visible. Preserve exact vendor sessions and original messages across interruption and recovery.

## Context and resources

Persist conversations and project state needed for continuity. Do not build personal or cross-project memory, import unrelated history or turn exploratory ideas into requirements. Load task-relevant project rules and references selectively.

Use the available signed-in official clients without copying credentials or silently changing accounts. Use baseline subscription allowances only. Do not automatically consume credits, paid APIs or overages. If a provider is unavailable, switch only when the alternative can preserve the required quality and capabilities; otherwise retain state, wait and resume. Distinguish model-specific limits from whole-account exhaustion and avoid retrying an exhausted account through another model during the same recovery cycle. Show the actual route used.

## Applications and execution

Provide a standalone Mac app and authenticated mobile access to the same conversations, approvals and results. Support execution on the local Mac and configured remote execution hosts. Keep one task owner for a repository, isolate concurrent writes and preserve work when a client disconnects. Route approval and completion notices to the active session and the user's available notification channel.

Collapse worker conversations by default while keeping their exact contents inspectable. Provide normal programming workspace capabilities without filling the interface with workflow narration or implementation detail. Native Codex, Claude Code and Antigravity remain usable independently with their ordinary capabilities.

Publication and deployment permissions depend on the prompt and project. A model reply cannot expand those permissions. Report verified outcomes and remaining limits without inventing success.
