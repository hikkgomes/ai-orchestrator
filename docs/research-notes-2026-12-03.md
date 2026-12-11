# Relay: host layout and routing research

Checked on 3 December 2026. These findings support the Relay update; they do not establish comparative model performance.

## Native Codex composer

OpenAI's [app UI guide](https://developers.openai.com/plugins/build/chatgpt-ui) explicitly keeps the native composer over fullscreen apps. Its [MCP extensions specification](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#display-modes) says entrypoints use fullscreen already. A fullscreen request therefore does not remove the extra composer.

The installed `@modelcontextprotocol/ext-apps` 2.0.4 declarations provide `getHostContext()`, `onhostcontextchanged`, `containerDimensions` and `safeAreaInsets`. They also provide `requestDisplayMode()`, whose requested mode remains subject to host support. No supported host-composer hide or collapse method was found in the SDK or the OpenAI extension reference.

Read-only inspection of the installed Mac application's `webview.asar`, asset `webview/assets/async/141674.17375cab38.js`, establishes the relevant implementation detail: its MCP host derives the bottom safe-area inset from `composerOverlayReservePx` for fullscreen or an active composer overlay. It passes those insets through initialisation and host-context updates. The navigation header has a separate top inset.

**Implementation recommendation:** read the initial host context and subscribe to changes. Apply the reported finite, non-negative bottom inset to Relay's own layout. Use zero outside the embedded host. Do not patch the desktop application, inspect its parent DOM, or substitute a guessed composer height. Verify the resulting layout in the actual desktop frame, including after resizing or collapsing host UI. The shipped code confirms the capability; inspection alone does not measure a particular live frame's inset.

Relay's own message box goes directly to the configured Google coordinator. The native Codex composer keeps its own selected model and host behaviour. Labels should make that distinction clear.

## Provider guidance to retain as dated notes

Each row is advisory prompt guidance, checked on the date above. It is not a mandate to assign that provider to the role.

| Provider and role | Guidance | Primary source |
| --- | --- | --- |
| Codex, implementation | Give the desired outcome, verification evidence, constraints, allowed scope and blocked stop condition. | [Using Goals in Codex](https://developers.openai.com/cookbook/examples/codex/using_goals_in_codex) |
| Codex, review | Supply the intended behaviour and selected diff. Request prioritised, actionable findings with supporting code or tests, without modifying the candidate. | [Code review](https://learn.chatgpt.com/docs/code-review?surface=app) |
| Claude, implementation | Explain the symptom, relevant code and definition of fixed. Supply project knowledge the code cannot reveal and a concrete acceptance check. | [Claude Code best practices](https://code.claude.com/docs/en/best-practices) |
| Claude, review | Review against the specification and relevant edge cases. Keep correctness gaps separate from optional style preferences. | [Review against your spec](https://code.claude.com/docs/en/best-practices#review-against-your-spec) |
| Gemini, coordination | Make the goal, scope, constraints and acceptance criteria explicit. Ground unfamiliar APIs in the repository's manifests or primary documentation. | [Antigravity prompting](https://antigravity.google/docs/learn/prompting) |
| Gemini, structured replies | Specify the output format. Use a small, consistent example when necessary and adjust from observed results. | [Gemini prompt design](https://aistudio.google.com/docs/prompting-strategies) |

OpenAI's [model-selection guidance](https://developers.openai.com/api/docs/guides/model-selection) recommends treating its guidance as a starting point and experimenting with model and reasoning settings for the workflow. It also distinguishes availability, tools and limits by product and version. This supports evaluating actual results instead of maintaining an unsupported universal provider ranking.

## Routing recommendations

- Record the user's Claude-author/Codex-review preference as a preference. Let the coordinator choose another allowed combination when the task and evidence justify it, with a recorded reason.
- Enforce different-provider review and candidate-specific checks in the controller. Prompt wording cannot replace those gates.
- Keep user preferences, dated provider documentation and local run evidence distinguishable. A high count of reviews or findings does not establish that one model is better.
- Refresh local evidence from receipts automatically and on demand. Do not present that operation as a web documentation refresh.
- Update official guidance after checking the linked source and relevant client/model version. Apply updated guidance to new work; preserve existing task snapshots.
- If a selected provider cannot run, report the blocker. An unannounced provider substitution would hide a failed stage and make its evidence harder to interpret.
