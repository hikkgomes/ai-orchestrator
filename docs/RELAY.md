# Using Relay

## Install and start

Follow the [installation instructions](../README.md). On macOS, run `orch install-app` and open Relay in Applications. You can also use `orch open` in a local browser or install the Codex integration.

Sign into the official native AI clients on each execution host. Relay uses those sessions and their available models. The host must stay awake and connected while its workers run.

## Start a chat

Choose an execution host under **Run on**, then select **New chat**. A chat can start without a project. Use **Add project** to open an existing Git folder or **New project** to create one. Folder paths are interpreted on the selected host.

Use the attachment button for files and screenshots. Enter sends; Shift + Enter adds a line. Each uploaded attachment must be readable by the selected provider.

Switching hosts changes the workspace you are viewing. Existing tasks remain owned by their original host. Closing the interface does not cancel work.

## Voice

Use the microphone beside **Send** to dictate a message. Tap it again to stop, review the transcription, then send normally. Previously dictated sentences are retained if the speech recogniser starts a new recognition window. If recognition ends on its own, tap the microphone again to continue in the same draft. Click a reply's speaker button to read it aloud; click its stop button to stop playback. The speaker beside Send enables automatic read-aloud of new completed replies in the active chat. It does not replay old messages or read worker transcripts. Long code blocks are skipped in spoken replies.

Under **Settings → Voice on this device**, choose the speech language. Speech is handled on the device displaying Relay, regardless of which host executes the work. On macOS, microphone and speech recognition permissions are requested on first use; recognition prefers on-device processing when available. Browser recognition and synthesis depend on the browser and operating system, and browser speech services may use online processing. Relay does not store or upload microphone audio. If browser dictation is unavailable, use your keyboard's built-in dictation.

## Choose how the work runs

Leave **Auto** selected for the coordinator to choose planning, implementation and review. Use **Chat settings** or **Auto** beside the composer to configure models, supported reasoning levels and routing for the conversation. **Choose team** lets you specify the builder and reviewers. **Refresh models** reads the selected host's connected clients.

Use **This message → Use for next message** for a one-message override. It clears after sending. Existing work retains its original settings. Normal review can continue a compatible planner session; Astra's brief-only planning and a different review model always use separate sessions. Select **Fresh review conversation** for an independent review.

## Follow work and handle approvals

Work appears in the chat. **Details** contains changes, checks and collapsed worker discussions with their exact replies. Open the project-files button to browse files.

Relay uses existing native permission policies. The coordinator inspects the project; planners and reviewers may run permitted checks in the isolated task workspace without changing implementation source. Astra instead plans from the supplied brief, with repository tools disabled, and requests specific missing evidence from Neon. Native owner ask/deny rules remain in force. Live Claude task-role permission requests expose the actual requested action. **Allow once** or **Deny** applies to that action only. Other provider denials may require resolving access in the native client on the execution host and then selecting **Resume**. Resume alone grants no permission.

**Stop** preserves saved work. **Resume** continues after a resolved blocker. For ordinary authorised implementation, the coordinator can deliver verified local changes automatically. **Apply changes** remains available when a task was explicitly kept separate. Relay starts from the actual working tree, including staged and unstaged work, and preserves existing staging when applying changes to a dirty checkout. It reconciles independent source changes in a separate workspace and re-verifies before delivery. Relay asks the implementer to resolve merge conflicts in isolation; a genuinely unresolved conflict preserves both versions. Publishing or deployment requires its own permission.

## Connect a phone

Configure an HTTPS public address for a host as described in the [architecture guide](harness.md). Pair only trusted owner devices.

1. Open **Connect phone** in Relay's sidebar.
2. Select a host that stays awake and connected when you are away.
3. Scan the QR code using your phone camera, open its link in your browser and select **Connect device**.

The QR code includes the matching address and one-time code. If entering a code manually, use the exact address displayed in the pairing dialog. Codes expire and cannot be exchanged between hosts. A single pairing provides access to the configured execution nodes through the entry host. Only the local owner can manage or revoke paired devices.

On Android, use Chrome's **More → Install and create shortcut → Install**. On iPhone or iPad, use Safari's **Share → Add to Home Screen**. Launch the installed web app.

## Notifications

Open **Settings → Notifications on this device**, select **Enable notifications**, grant permission and use **Send test**. Confirm that the alert arrives and opens Relay, including when the interface is in the background.

Delivery depends on the selected host, device permissions and browser push service. Verify actual notification delivery on the physical device before relying on it. Remote work can continue without the Mac only when the execution and connection hosts remain available.

## Context and quota

Relay keeps project and conversation state. Store enduring project requirements in project documents, and temporary instructions in the chat or message override. It does not automatically import unrelated conversation history.

**Waiting for quota** preserves work until allowance returns. A provider switch must preserve the required quality and capabilities. Relay does not automatically purchase credits or enable paid fallback.

## Native clients and recovery

Codex, Claude Code and Antigravity remain usable directly. Each host keeps its own sign-ins. Relay does not copy provider credentials or change accounts to work around blockers.

If a provider's native sign-in expires, follow its official login flow on the execution host, then refresh models and verify a real provider call. Reauthentication does not resolve a file-permission denial.

Keep personal instructions, deployment notes, credentials, device state, endpoint addresses and machine-specific configuration outside the application repository. Never commit them to a public branch.
