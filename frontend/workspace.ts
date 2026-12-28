import { App } from "@modelcontextprotocol/ext-apps";
import { renderMessageContent } from "./markdown";
import { VoiceControls } from "./voice";
import { MessageActions } from "./message-actions";
import { activityCard, updateActivityTimes } from "./live-activity";
import { Connections, nodePath } from "./connections";
import { applyHostLayout } from "./host-layout";
import { ChatDrafts, defaultSettings, normaliseSettings, type ChatSettings, type Attachment } from "./chat-state";
import { ChatSettingsEditor } from "./chat-settings";
import { modelLabel } from "./model-options";
type Value = Record<string, any>;
const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;
const embedded = window.parent !== window;
const launchParameters = new URLSearchParams(location.hash.slice(1));
let selectedNode = "local";
let drafts = new ChatDrafts(selectedNode);
const draftStores = new Map<string, ChatDrafts>([[selectedNode, drafts]]);
let nodes: Value[] = [{ id: "local", name: "This Mac", online: true }];
let client: Value = {};
const desktopSnapshots = new Map<string, Value>();
let desktopMonitorTimer: ReturnType<typeof setTimeout> | null = null;
let desktopMonitoring = false;
const uploading = new Map<string, number>();
const taskDiffs = new Map<string, Value>();
const expandedDisclosures = new Set<string>();
let filesRequest = 0;
const pendingOperations = new Map<string, {
    signature: string;
    id: string;
}>();
const sending = new Set<string>();
const taskActions = new Set<string>();
const openDetails = new Set<string>();
const taskDetails = new Map<string, Value>();
const taskDetailVersions = new Map<string, string>();
const taskDetailRequests = new Map<string, number>();
let host: App | null = null;
let snapshot: Value = { projects: [], conversations: [], tasks: [] };
let conversation: Value | null = null;
let selectionRevision = 0;
let snapshotRequest = 0;
let conversationRequest = 0;
let renderedVersion = "";
let cursor = 0;
let pollTimer: ReturnType<typeof setTimeout> | null = null;
let polling = false;
let stopped = false;
let failedPolls = 0;
let remoteConnections = false;
const nativeSessionLockKey = "relay-native-session-locked";
let nativeSessionExplicitlyLocked = false;
if (window.relayDesktop) {
    try { nativeSessionExplicitlyLocked = localStorage.getItem(nativeSessionLockKey) === "1"; }
    catch { nativeSessionExplicitlyLocked = true; }
}
let nativeSessionRefresh: Promise<boolean> | null = null;
let nativeSessionRevision = 0;
let nativeSessionRefreshEnabled = !nativeSessionExplicitlyLocked;
let consentRequests: Value[] = [];
type ProjectTarget = { key: string; nodeId: string; store: ChatDrafts };
let projectTarget: ProjectTarget | null = null;
let pickerBusy = false;
function node<K extends keyof HTMLElementTagNameMap>(tag: K, text = "", className = "") { const element = document.createElement(tag); element.textContent = text; element.className = className; return element; }
function icon(name: string) { const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"); svg.classList.add("icon"); svg.setAttribute("aria-hidden", "true"); const use = document.createElementNS("http://www.w3.org/2000/svg", "use"); use.setAttribute("href", `#icon-${name}`); svg.append(use); return svg; }
function errorText(error: unknown) { return error instanceof Error ? error.message : String(error); }
function banner(message = "") {
    const el = $("banner");
    if (!message) {
        el.replaceChildren();
        el.hidden = true;
        return;
    }
    const text = node("span", message);
    const close = node("button", "×", "banner-dismiss");
    close.type = "button";
    close.setAttribute("aria-label", "Dismiss notice");
    close.onclick = () => banner("");
    el.replaceChildren(text, close);
    el.hidden = false;
}
function isAbortError(error: unknown) {
    if (error instanceof DOMException && error.name === "AbortError") return true;
    const text = errorText(error).trim();
    return /^(?:fetch is aborted|the operation was aborted\.?|signal is aborted)/i.test(text);
}
function showError(error: unknown) {
    if (isAbortError(error)) return;
    banner(errorText(error));
}
function nodeName() { return nodes.find(item => item.id === selectedNode)?.name || nodes.find(item => item.id === selectedNode)?.label || selectedNode; }
function operationKey(key: string, nodeId = selectedNode) { return `${nodeId}:${key}`; }
function connection(online: boolean, text = online ? selectedNode === "local" && nodeName() === "This Mac" ? "Connected to your Mac" : `Connected to ${nodeName()}` : "Reconnecting") { $("connection-dot").className = `dot ${online ? "live" : "offline"}`; $("connection-status").textContent = text; }
function currentChat() { return (snapshot.conversations || []).find((item: Value) => item.id === drafts.active); }
function isDraft(key = drafts.active) { return key.startsWith("draft:"); }
function projectFor(key = drafts.active) { const id = (snapshot.conversations || []).find((item: Value) => item.id === key)?.project_id || drafts.get(key)?.projectId; return (snapshot.projects || []).find((item: Value) => item.id === id); }
function optionsFor(key = drafts.active) { return projectFor(key)?.conversation_options || snapshot.conversation_options || {}; }
function settingsFor(key = drafts.active): ChatSettings { return normaliseSettings((snapshot.conversations || []).find((item: Value) => item.id === key)?.settings || drafts.get(key)?.settings); }
function providerLabel(provider: string) { return provider === "agy" || provider === "google" ? "Gemini" : provider === "codex" ? "Codex" : provider === "claude" ? "Claude" : provider === "external" ? "Original chat" : provider || "Gemini"; }
function recordedName(provider: string, profile?: Value) { return [providerLabel(provider), profile?.label || profile?.model, profile?.effort].filter(Boolean).join(" · "); }
function recordedTeam(unit: Value) {
    const reviewers = unit.reviewers || unit.required_reviewers || [];
    const name = (provider: string, role: string) => recordedName(provider, unit.role_profiles?.[role + ":" + provider] || unit.provider_profiles?.[provider]);
    return [unit.planner ? name(unit.planner, "planner") + " plans" : "", name(unit.implementer, "implementer") + " builds", reviewers.length ? reviewers.map((provider: string) => name(provider, "reviewer")).join(", ") + " reviews" : ""].filter(Boolean).join(" · ");
}
const runningStates = ["queued", "planning", "implementing", "validating", "reviewing", "discussing", "running", "cancelling"];
function taskPriority(statusName: string) {
    if (statusName === "waiting_for_approval") return 0;
    if (runningStates.includes(statusName)) return 1;
    if (statusName === "ready") return 2;
    if (["blocked", "interrupted", "waiting_for_quota"].includes(statusName)) return 3;
    return 4;
}
function timestampValue(iso?: string | null) {
    const parsed = iso ? Date.parse(iso) : NaN;
    return Number.isNaN(parsed) ? 0 : parsed;
}
function status(value: string) {
    const labels: Record<string, string> = { queued: "Waiting", planning: "Planning", implementing: "Building", validating: "Checking", reviewing: "Reviewing", blocked: "Needs attention", interrupted: "Interrupted", ready: "Ready to apply", integrated: "Changes applied", cancelled: "Stopped", completed: "Done", processing: "Replying", discussing: "Discussing", waiting_for_quota: "Waiting for quota", waiting_for_approval: "Needs approval", cancelling: "Stopping" };
    const category = runningStates.includes(value) || value === "processing" ? "running" : ["blocked", "interrupted", "waiting_for_quota", "waiting_for_approval"].includes(value) ? "blocked" : ["ready", "integrated", "completed", "passed"].includes(value) ? "ready" : "";
    return node("span", labels[value] || value?.replaceAll("_", " ") || "Pending", `status ${category}`);
}
function requestId(key: string, payload: Value) {
    const signature = JSON.stringify(payload);
    let saved = pendingOperations.get(key);
    if (!saved) {
        try {
            saved = JSON.parse(sessionStorage.getItem(`relay-operation-${key}`) || "null");
        }
        catch { /* Store can be disabled. */ }
    }
    if (!saved || saved.signature !== signature)
        saved = { signature, id: crypto.randomUUID() };
    pendingOperations.set(key, saved);
    try {
        sessionStorage.setItem(`relay-operation-${key}`, JSON.stringify(saved));
    }
    catch { /* In-memory retry state remains. */ }
    return saved.id;
}
function requestCompleted(key: string, id: string) {
    if (pendingOperations.get(key)?.id === id) {
        pendingOperations.delete(key);
        try {
            sessionStorage.removeItem(`relay-operation-${key}`);
        }
        catch { /* Store can be disabled. */ }
    }
}
async function refreshNativeSession(revision: number) {
    if (!nativeSessionRefreshEnabled || embedded || client.mode === "device" || !window.relayDesktop?.refreshSession || location.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]", "::1"].includes(location.hostname)) return false;
    if (revision !== nativeSessionRevision) return true;
    if (!nativeSessionRefresh) {
        nativeSessionRefresh = window.relayDesktop.refreshSession().then(result => {
            if (!result.authenticated) throw new Error("The local session could not be refreshed.");
            nativeSessionRevision++;
            return nativeSessionRefreshEnabled;
        }).catch(() => false).finally(() => { nativeSessionRefresh = null; });
    }
    return nativeSessionRefresh;
}
async function localSessionExpired(path: string, response: Response, timeout: number) {
    if (response.status !== 401) return false;
    if (!path.startsWith("/api/nodes/")) return true;
    // A remote host can reject its own grant while this app's session is valid.
    const local = await fetch("/api/session", { credentials: "same-origin", signal: AbortSignal.timeout(timeout) });
    return local.status === 401;
}
async function localFetch(path: string, init: RequestInit = {}, timeout = 20000) {
    const revision = nativeSessionRevision;
    const request = () => fetch(path, { ...init, credentials: "same-origin", signal: AbortSignal.timeout(timeout) });
    let response = await request();
    let expired = await localSessionExpired(path, response, timeout);
    if (expired && path.startsWith("/api/") && !(path === "/api/session" && init.method && init.method !== "GET") && await refreshNativeSession(revision)) {
        response = await request();
        expired = await localSessionExpired(path, response, timeout);
    }
    const contentType = response.headers?.get?.("content-type") || "";
    const body = (!contentType || contentType.includes("json"))
        ? await response.json().catch(() => ({}))
        : { error: (await response.text?.().catch(() => "") || "").trim().slice(0, 200) };
    if (!response.ok) {
        if (expired) showUnlock();
        throw new Error(body.error || `Request failed (${response.status}).`);
    }
    return body;
}
async function callAt(nodeId: string, name: string, args: Value = {}): Promise<Value> {
    const discoversModels = ["harness_refresh_models", "harness_create_chat", "harness_conversation_settings", "harness_update_conversation_settings"].includes(name);
    const timeout = name === "harness_pick_folder" ? 180000 : discoversModels ? 90000 : name === "harness_create_project" ? 60000 : 20000;
    if (host) {
        const result = await host.callServerTool({ name, arguments: args }, { timeout });
        if (result.isError)
            throw new Error((result.content || []).filter(item => item.type === "text").map(item => item.text).join("\n") || "Relay could not complete this action.");
        return (result.structuredContent || {}) as Value;
    }
    return localFetch(nodePath(nodeId, `/tools/${encodeURIComponent(name)}`), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(args) }, timeout);
}
const call = (name: string, args: Value = {}) => callAt(selectedNode, name, args);
const connections = new Connections(localFetch, () => ({ nodeId: selectedNode, name: nodeName(), embedded, profiles: optionsFor().profiles || [], nodes }));
const voice = new VoiceControls(() => ({ scope: operationKey(drafts.active), embedded }), () => renderHeader());
const messageActions = new MessageActions($("messages"), (text, author) => {
    const input = $<HTMLTextAreaElement>("message-input");
    if (input.disabled) return;
    // A quote is only draft text; no message is sent without the user.
    const quoted = "> " + author + "\n" + text.split("\n").map(line => "> " + line).join("\n");
    input.value += (input.value ? (input.value.endsWith("\n") ? "\n" : "\n\n") : "") + quoted + "\n\n";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
}, showError, () => renderConversation());
setInterval(updateActivityTimes, 1000);
const chatSettings = new ChatSettingsEditor(call, () => {
    const nodeId = selectedNode;
    return { key: drafts.active, scope: nodeId, projectId: projectFor()?.id, conversation: currentChat(), settings: settingsFor(), promptOverrides: drafts.get().promptOverrides, options: optionsFor(), call: (name: string, args: Value = {}) => callAt(nodeId, name, args) };
}, async (key, settings, scope, prompt) => {
    const store = draftStores.get(scope);
    if (!store) return;
    store.update(key, prompt ? { promptOverrides: settings } : { settings: settings || defaultSettings() });
    if (scope !== selectedNode) return;
    if (!isDraft(key) && !prompt) await refresh();
    else { renderHeader(); renderNavigation(); }
});
function showUnlock() {
    voice.cancelAll();
    if (embedded) {
        connection(false);
        return;
    }
    $("unlock").hidden = false;
    $("workspace").hidden = true;
    const reconnect = document.getElementById("desktop-reconnect");
    if (reconnect) reconnect.hidden = !window.relayDesktop;
    nativeSessionRefreshEnabled = false;
    stopped = true;
    if (desktopMonitorTimer) clearTimeout(desktopMonitorTimer);
    if (pollTimer)
        clearTimeout(pollTimer);
}
async function unlock(token: string) {
    const session = await localFetch("/api/session", { method: "POST", headers: { Authorization: `Bearer ${token}` } });
    if (window.relayDesktop) localStorage.removeItem(nativeSessionLockKey);
    nativeSessionExplicitlyLocked = false;
    nativeSessionRefreshEnabled = true;
    remoteConnections = session.remote_connections === true;
    $<HTMLInputElement>("access-token").value = ""; $("unlock-error").textContent = "";
    await initialiseClient(); await start();
}
function saveDraft() { drafts.update(drafts.active, { message: $<HTMLTextAreaElement>("message-input").value }); }
function closeNavigation() { $("workspace").classList.remove("show-navigation"); $("menu-button").setAttribute("aria-expanded", "false"); }
function closeProjectPicker() { $("project-popover").hidden = true; $("project-chip").setAttribute("aria-expanded", "false"); }
function resizeComposer() { const input = $<HTMLTextAreaElement>("message-input"); input.style.height = "auto"; input.style.height = `${Math.max(76, Math.min(230, input.scrollHeight))}px`; }
let searchResults = new Map<string, Value>();
let searchIdentity = "", searchSignature = "", searchError = "";
let searchPending = false, searchGeneration = 0;
let searchTimer: ReturnType<typeof setTimeout> | undefined;
let searchMatchIndex = -1;
const collapsedProjects = new Set<string>();
try {
    for (const key of JSON.parse(localStorage.getItem("relay-collapsed-projects") || "[]")) {
        if (typeof key === "string") collapsedProjects.add(key);
    }
} catch { /* Optional sidebar preferences. */ }
function queryText() { return $<HTMLInputElement>("chat-search").value.trim(); }
function folded(text: unknown) { return String(text || "").toLocaleLowerCase(); }
function scheduleSearch() {
    const query = queryText(), nodeId = selectedNode;
    const identity = JSON.stringify([nodeId, query]);
    const signature = JSON.stringify([identity, (snapshot.conversations || []).map((chat: Value) => [chat.id, chat.updated_at, chat.latest_message?.id])]);
    if (signature === searchSignature) return;
    if (searchTimer) clearTimeout(searchTimer);
    const generation = ++searchGeneration;
    if (identity !== searchIdentity) { searchResults = new Map(); searchMatchIndex = -1; }
    searchIdentity = identity;
    searchSignature = signature;
    searchError = "";
    searchPending = Boolean(query);
    if (!query) { searchResults.clear(); return; }
    searchTimer = setTimeout(async () => {
        try {
            const response = await callAt(nodeId, "harness_search_conversations", { query });
            if (generation !== searchGeneration || nodeId !== selectedNode) return;
            if (!Array.isArray(response.results)) throw new Error("The execution host does not support full-history search yet.");
            searchResults = new Map(response.results.map((row: Value) => [row.conversation_id, row]));
        } catch (error) {
            if (generation !== searchGeneration || nodeId !== selectedNode) return;
            searchError = errorText(error);
        } finally {
            if (generation === searchGeneration && nodeId === selectedNode) {
                searchPending = false;
                renderNavigation();
                renderSearchNavigation(conversation?.id === drafts.active ? conversation.messages || [] : []);
            }
        }
    }, 140);
}
function parseDate(iso?: string | null): Date | null {
    if (!iso) return null;
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? null : date;
}
function dayKey(date: Date): string {
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}
function formatTime(iso?: string | null): string {
    const date = parseDate(iso);
    return date ? date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }) : "";
}
function formatDayHeading(iso?: string | null): string {
    const date = parseDate(iso);
    if (!date) return "";
    const now = new Date();
    const today = dayKey(now);
    const yesterday = dayKey(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1));
    const key = dayKey(date);
    if (key === today) return "Today";
    if (key === yesterday) return "Yesterday";
    return date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: date.getFullYear() === now.getFullYear() ? undefined : "numeric" });
}
function formatSidebarDate(iso?: string | null): string {
    const date = parseDate(iso);
    if (!date) return "";
    const now = new Date();
    const key = dayKey(date);
    if (key === dayKey(now)) return formatTime(iso);
    if (key === dayKey(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1))) return "Yesterday";
    return date.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}
function renderNavigation() {
    scheduleSearch();
    const query = folded(queryText());
    const rows = [...(snapshot.conversations || []).map((chat: Value) => ({ key: chat.id, title: chat.title || "Untitled chat", projectId: chat.project_id, updatedAt: chat.updated_at, status: chat.status, preview: typeof chat.latest_message === "string" ? chat.latest_message : chat.latest_message?.content || "", draft: false })), ...drafts.unsentChats().map(draft => ({ key: draft.key, title: draft.title || draft.message.trim().split("\n")[0].slice(0, 80) || "New chat", projectId: draft.projectId, updatedAt: draft.updatedAt, status: "draft", preview: draft.message, draft: true }))];
    rows.sort((a, b) => timestampValue(b.updatedAt) - timestampValue(a.updatedAt));
    const list = $("conversations");
    list.replaceChildren();
    const groups = new Map<string, { name: string; project?: Value; chats: typeof rows }>();
    let visible = 0;
    for (const chat of rows) {
        const project = (snapshot.projects || []).find((item: Value) => item.id === chat.projectId);
        if (query && !searchResults.has(chat.key) && !folded([chat.title, project?.name, chat.preview].join(" ")).includes(query)) continue;
        const groupKey = project?.id || chat.projectId || "general";
        if (!groups.has(groupKey)) groups.set(groupKey, { name: project?.name || (chat.projectId ? "Project" : "General"), project, chats: [] });
        groups.get(groupKey)!.chats.push(chat);
        visible++;
    }
    for (const [groupKey, group] of groups) {
        const section = node("section", "", "chat-group");
        const preferenceKey = operationKey("group:" + groupKey);
        const expanded = Boolean(query) || !collapsedProjects.has(preferenceKey);
        const toggle = node("button", "", "chat-group-toggle");
        toggle.type = "button";
        toggle.title = group.project?.path || group.name;
        toggle.setAttribute("aria-expanded", String(expanded));
        toggle.append(icon("chevron"), icon(group.project ? "folder" : "chat"), node("span", group.name, "chat-group-name"), node("span", String(group.chats.length), "chat-group-count"));
        toggle.onclick = () => {
            if (collapsedProjects.has(preferenceKey)) collapsedProjects.delete(preferenceKey);
            else collapsedProjects.add(preferenceKey);
            try { localStorage.setItem("relay-collapsed-projects", JSON.stringify([...collapsedProjects])); } catch {}
            renderNavigation();
        };
        section.append(toggle);
        const groupList = node("div", "", "chat-group-chats");
        groupList.hidden = !expanded;
        for (const chat of group.chats) {
            const button = node("button", "", `chat-item ${chat.key === drafts.active ? "selected" : ""}`);
            const title = node("span", chat.title, "chat-title");
            title.title = chat.title;
            const progress = (snapshot.tasks || [])
                .filter((task: Value) => task.conversation_id === chat.key && [...runningStates, "blocked", "interrupted", "ready", "waiting_for_quota", "waiting_for_approval"].includes(task.status))
                .sort((a: Value, b: Value) => taskPriority(a.status) - taskPriority(b.status) || timestampValue(b.updated_at) - timestampValue(a.updated_at))[0];
            const state = progress?.status || chat.status;
            const heading = node("span", "", "chat-item-heading");
            heading.append(title);
            const dateLabel = formatSidebarDate(chat.updatedAt);
            if (dateLabel) {
                const time = node("time", dateLabel, "chat-time");
                const full = parseDate(chat.updatedAt);
                if (full) {
                    time.dateTime = chat.updatedAt;
                    time.title = full.toLocaleString("en-GB");
                }
                heading.append(time);
            }
            if ([...runningStates, "processing", "blocked", "interrupted", "ready", "waiting_for_quota", "waiting_for_approval"].includes(state)) {
                const dot = status(state);
                dot.title = dot.textContent || "";
                dot.classList.add("chat-indicator");
                dot.setAttribute("aria-label", dot.title);
                heading.append(dot);
            }
            button.append(heading);
            const match = query ? searchResults.get(chat.key) : undefined;
            if (match?.snippet) {
                const excerpt = node("span", match.snippet, "chat-match");
                markMatches(excerpt, queryText());
                button.append(excerpt, node("span", `${match.match_count} matching message${match.match_count === 1 ? "" : "s"}`, "chat-project"));
            } else if (chat.draft) button.append(node("span", "Draft", "chat-project"));
            if (chat.key === drafts.active) button.setAttribute("aria-current", "page");
            button.onclick = async () => {
                const scope = selectedNode, term = queryText();
                try {
                    await selectChat(chat.key);
                    if (scope === selectedNode && term === queryText() && drafts.active === chat.key && match?.message_id) jumpToMessage(String(match.message_id));
                } catch (error) { showError(error); }
            };
            groupList.append(button);
        }
        section.append(groupList);
        list.append(section);
    }
    $("chat-count").textContent = rows.length ? String(query ? visible : rows.length) : "";
    if (searchPending) list.append(node("p", "Searching saved messages…", "empty-chat-list"));
    else if (searchError) list.append(node("p", "Message search unavailable: " + searchError, "empty-chat-list"));
    else if (!visible) list.append(node("p", query ? "No matching chats or messages." : "Your conversations will appear here.", "empty-chat-list"));
}
function markMatches(body: HTMLElement, query: string) {
    if (!query) return;
    // Search is literal text, not a regular expression or executable markup.
    const escaped = Array.from(query).map(character => "\\.^$*+?()[]{}|".includes(character) ? "\\" + character : character).join("");
    const pattern = new RegExp(escaped, "giu");
    const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    const nodes: Text[] = [];
    while (walker.nextNode()) nodes.push(walker.currentNode as Text);
    for (const text of nodes) {
        const value = text.data;
        const matches = [...value.matchAll(pattern)];
        if (!matches.length) continue;
        const fragment = document.createDocumentFragment();
        let cursor = 0;
        for (const match of matches) {
            const start = match.index!;
            fragment.append(document.createTextNode(value.slice(cursor, start)), node("mark", match[0], "search-highlight"));
            cursor = start + match[0].length;
        }
        fragment.append(document.createTextNode(value.slice(cursor)));
        text.replaceWith(fragment);
    }
}
function matchingMessages(messages: Value[]) {
    const query = folded(queryText());
    if (!query) return [];
    const remote = searchResults.get(drafts.active);
    const remoteIds = new Set((remote?.match_ids || (remote?.message_id ? [remote.message_id] : [])).map(String));
    return messages.filter((message: Value) => folded(message.content).includes(query) || remoteIds.has(String(message.id))).map((message: Value) => String(message.id));
}
function jumpToMessage(id: string) {
    const article = [...$("messages").querySelectorAll<HTMLElement>("article[data-message-id]")].find(element => element.dataset.messageId === id);
    if (!article) return;
    const messages = conversation?.id === drafts.active ? conversation.messages || [] : [];
    searchMatchIndex = matchingMessages(messages).indexOf(id);
    for (const element of $("messages").querySelectorAll(".search-current")) element.classList.remove("search-current");
    article.classList.add("search-current");
    article.scrollIntoView?.({ block: "center", behavior: "auto" });
    renderSearchNavigation(messages);
}
function renderSearchNavigation(messages: Value[]) {
    const bar = $("chat-search-navigation");
    const ids = matchingMessages(messages);
    bar.hidden = !queryText() || !ids.length;
    bar.replaceChildren();
    if (bar.hidden) return;
    const index = Math.max(0, Math.min(searchMatchIndex < 0 ? ids.length - 1 : searchMatchIndex, ids.length - 1));
    bar.append(node("span", `${index + 1} of ${ids.length} matching messages`, "search-position"));
    for (const [label, offset] of [["Previous", -1], ["Next", 1]] as const) {
        const button = node("button", label, "quiet");
        button.disabled = ids.length < 2;
        button.onclick = () => jumpToMessage(ids[(index + offset + ids.length) % ids.length]);
        bar.append(button);
    }
    const clear = node("button", "Clear", "quiet");
    clear.onclick = () => { $<HTMLInputElement>("chat-search").value = ""; renderNavigation(); renderConversation(); };
    bar.append(clear);
}
function externalChat() { return currentChat()?.provider === "external"; }
function renderHeader() {
    const chat = currentChat();
    const draft = drafts.get();
    const project = projectFor();
    const settings = settingsFor();
    const options = optionsFor();
    const provider = chat?.provider || options.coordinator?.provider || "agy";
    const identity = providerLabel(provider);
    const profile = (options.profiles || []).find((item: Value) => item.provider === provider);
    const model = settings.providers[provider]?.model ?? profile?.model ?? options.coordinator?.model;
    const selectedModel = provider === "external" || !model ? "" : modelLabel(profile || {}, model);
    $("conversation-title").textContent = chat?.title || draft.title || "New chat";
    $("conversation-subtitle").textContent = [project?.name, selectedModel || identity].filter(Boolean).join(" · ");
    $("rename-chat").hidden = !chat && !draft.message && !draft.title;
    $("project-files-button").hidden = !project;
    $<HTMLButtonElement>("attach-file").disabled = externalChat() || Boolean(uploading.get(operationKey(drafts.active)));
    $("composer-provider").textContent = identity;
    $("composer-provider-detail").textContent = selectedModel;
    const external = chat?.provider === "external";
    voice.setBlocked(external || sending.has(operationKey(drafts.active)));
    $<HTMLTextAreaElement>("message-input").disabled = external;
    $<HTMLTextAreaElement>("message-input").placeholder = external ? "Continue in this chat's original interface." : "Message Neon…";
    $<HTMLButtonElement>("send-message").disabled = external || voice.isRecording || sending.has(operationKey(drafts.active)) || (!draft.message.trim() && !draft.attachments.length) || Boolean(uploading.get(operationKey(drafts.active)));
    $("project-chip-label").textContent = project?.name || "Add project";
    $("project-chip").classList.toggle("attached", Boolean(project));
    $("project-chip").title = project?.path || "Choose a project for this chat";
    const customModels = Object.keys(settings.providers).length > 0;
    const customStages = settings.routing.planning !== "auto" || Boolean(settings.routing.planner) || settings.routing.review !== "auto" || settings.routing.independent_review || Boolean(settings.routing.confirm_publish);
    $("routing-chip-label").textContent = settings.routing.mode === "manual" ? "Custom team" : customModels ? "Custom models" : customStages ? "Custom workflow" : "Auto";
    $("routing-chip").title = ["Chat settings", settings.instructions ? "Custom instructions" : "", customModels ? "Custom models" : "", customStages ? "Custom workflow" : ""].filter(Boolean).join(" · ");
    const hasCustomSettings = Boolean(settings.instructions) || customModels || customStages || settings.routing.mode === "manual";
    $("routing-chip").classList.toggle("customised", hasCustomSettings);
    $("chat-settings-button").classList.toggle("customised", hasCustomSettings);
    $("prompt-chip").classList.toggle("customised", Boolean(draft.promptOverrides));
    $("prompt-chip-label").textContent = draft.promptOverrides ? "Message override" : "This message";
    $("draft-status").textContent = sending.has(operationKey(drafts.active)) ? "Sending…" : draft.message ? "Draft saved" : "";
    $("composer-hint").textContent = external ? "Start a new chat to talk to Neon here." : "Enter to send · Shift + Enter for a new line";
    $("project-context").textContent = project ? "" : "Project optional";
    renderAttachments();
}
function renderWelcome() {
    $("chat-search-navigation").hidden = true;
    const welcome = node("section", "", "welcome");
    const mark = node("div", "", "welcome-mark");
    mark.append(icon("spark"));
    welcome.append(mark, node("h2", "What’s on your mind?"), node("p", "Talk it through with Neon. Tell it what you want to understand, build or change."));
    $("messages").replaceChildren(welcome);
    $("messages").parentElement!.classList.add("empty-chat");
}
function renderConversation() {
    const chat = conversation?.id === drafts.active ? conversation : null;
    const tasks: Value[] = (snapshot.tasks || []).filter((task: Value) => task.conversation_id === drafts.active);
    const messages = chat?.messages || [];
    if (chat) voice.observe(operationKey(drafts.active), messages);
    const version = JSON.stringify([drafts.active, queryText(), messages, tasks, tasks.map(task => [openDetails.has(task.id), taskDetails.get(task.id), taskDiffs.get(task.id)]), [...taskActions]]);
    if (version === renderedVersion || messageActions.holds()) {
        renderLiveActivity();
        return;
    }
    renderedVersion = version;
    if (!messages.length && !tasks.length) {
        renderWelcome();
        renderLiveActivity();
        return;
    }
    const container = $("messages");
    const nearBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 120;
    const oldScroll = container.scrollTop;
    container.parentElement!.classList.remove("empty-chat");
    container.replaceChildren();
    const otherProjectTasks: Value[] = chat?.project_id
        ? (snapshot.tasks || []).filter((task: Value) => task.project_id === chat.project_id && task.conversation_id !== drafts.active && [...runningStates, "blocked", "waiting_for_quota", "waiting_for_approval"].includes(task.status))
        : [];
    const items = [...messages.map((message: Value, index: number) => ({ kind: "message", value: message, date: message.created_at || "", index })), ...tasks.map((task, index) => ({ kind: "work", value: task, date: task.created_at || "", index: messages.length + index }))];
    items.sort((a, b) => a.date.localeCompare(b.date) || a.index - b.index);
    for (const active of otherProjectTasks.slice(0, 1)) {
        const banner = node("aside", "", "project-task-banner");
        const top = node("div", "", "project-task-banner-top");
        top.append(status(active.status), node("strong", active.goal || "Project task"));
        if (active.conversation_id) {
            const jump = node("button", "Open task chat", "quiet");
            jump.type = "button";
            jump.onclick = () => { void selectChat(active.conversation_id); };
            top.append(jump);
        }
        banner.append(top);
        const detail = active.pending_action?.reason || active.error;
        if (detail) banner.append(node("p", String(detail).split("\n")[0].slice(0, 220), "small-note"));
        container.append(banner);
    }
    const latestUserMessage = [...messages].reverse().find((item: Value) => item.role === "user");
    const hasPermissionRetry = Boolean(latestUserMessage && latestUserMessage.status === "blocked" && messages.some((item: Value) => item.role === "system" && item.pending_action?.kind === "permission" && item.pending_action?.message_id === latestUserMessage.id));
    let lastDay = "";
    for (const item of items) {
        const parsed = parseDate(item.date);
        if (parsed) {
            const currentDay = dayKey(parsed);
            if (currentDay !== lastDay) {
                lastDay = currentDay;
                const divider = node("div", "", "day-divider");
                divider.append(node("span", formatDayHeading(item.date)));
                container.append(divider);
            }
        }
        if (item.kind === "work") {
            container.append(renderWork(item.value));
            continue;
        }
        const message = item.value;
        const role = message.role || "assistant";
        const article = node("article", "", `message ${role} ${["queued", "processing"].includes(message.status) ? "pending" : ""}`);
        article.dataset.messageId = String(message.id ?? item.index);
        const author = role === "user" ? "You" : role === "system" ? "Relay" : providerLabel(chat?.provider || "agy");
        const label = node("div", author, "message-label");
        if (role === "assistant")
            label.prepend(icon("spark"));
        const stamp = formatTime(message.created_at);
        if (stamp) {
            const time = node("time", stamp, "message-time");
            const full = parseDate(message.created_at);
            if (full) {
                time.dateTime = message.created_at;
                time.title = full.toLocaleString("en-GB");
            }
            label.append(time);
        }
        if (message.status && message.status !== "completed")
            label.append(status(message.status));
        const attachments = message.attachments || message.metadata?.attachments || [];
        if (role === "assistant" && message.status === "completed" && message.content) {
            const read = voice.readButton(operationKey(drafts.active) + ":message:" + (message.id ?? item.index), message.content);
            if (read) label.append(read);
        }
        article.append(label);
        if (message.content || role !== "user" || !attachments.length) {
            const body = renderMessageContent(role, message.content || (message.status === "processing" ? "Thinking…" : "Waiting…"));
            if (host || window.relayDesktop)
                body.addEventListener("click", event => {
                    const link = (event.target as Element).closest<HTMLAnchorElement>("a[href]");
                    if (!link || !body.contains(link))
                        return;
                    event.preventDefault();
                    if (window.relayDesktop) { window.relayDesktop.openExternal(link.href); return; }
                    host!.openLink({ url: link.href }).then(result => {
                        if (result.isError)
                            throw new Error("The host could not open this link.");
                    }).catch(showError);
                });
            markMatches(body, queryText());
            if (role === "assistant") {
                body.querySelectorAll("pre").forEach(pre => {
                    if (pre.querySelector(".code-copy-btn")) return;
                    const code = pre.querySelector("code")?.textContent || pre.textContent || "";
                    if (!code.trim()) return;
                    const btn = node("button", "Copy", "code-copy-btn");
                    btn.type = "button";
                    btn.onclick = async () => {
                        try {
                            if (window.relayDesktop?.copyText) await window.relayDesktop.copyText(code);
                            else await navigator.clipboard.writeText(code);
                            btn.textContent = "Copied";
                            setTimeout(() => { btn.textContent = "Copy"; }, 1400);
                        } catch { btn.textContent = "Failed"; }
                    };
                    pre.classList.add("has-copy");
                    pre.append(btn);
                });
            }
            article.append(body);
            messageActions.attach(article, label, body, String(message.content || ""), author, !externalChat());
        }
        if (role === "user" && chat && latestUserMessage?.id === message.id && ["blocked", "interrupted"].includes(message.status) && !hasPermissionRetry && !externalChat()) {
            const actions = node("div", "", "inline-actions message-retry-bar");
            const nodeId = selectedNode, conversationId = chat.id, messageId = message.id;
            const key = `${nodeId}:retry:${conversationId}:${messageId}`;
            const retry = node("button", taskActions.has(key) ? "Retrying…" : "Retry", "secondary message-retry-btn");
            retry.type = "button";
            retry.disabled = taskActions.has(key);
            retry.onclick = async () => {
                if (taskActions.has(key)) return;
                taskActions.add(key); renderConversation();
                try {
                    await callAt(nodeId, "harness_retry_message", { conversation_id: conversationId, message_id: messageId });
                    if (selectedNode === nodeId) await refresh();
                } catch (error) { if (selectedNode === nodeId) showError(error); }
                finally { taskActions.delete(key); if (selectedNode === nodeId) renderConversation(); }
            };
            actions.append(retry);
            article.append(actions);
        }
        const blocker = message.pending_action;
        if (role === "system" && blocker?.kind === "permission") {
            const panel = node("section", "", "conversation-blocker");
            const heading = node("strong", "Denied operations");
            panel.append(heading);
            for (const denial of blocker.denied_tools || []) {
                panel.append(node("pre", String(denial), "conversation-denial"));
            }
            if (!blocker.denied_tools?.length) panel.append(node("p", "The provider did not identify a specific operation."));
            panel.append(node("p", blocker.resolution || "Resolve the exact permission in the native client before retrying.", "small-note"));
            const latestUser = [...messages].reverse().find(item => item.role === "user");
            const latestBlocker = [...messages].reverse().find(item => item.role === "system" && item.pending_action?.kind === "permission");
            if (chat?.status === "blocked" && latestUser?.id === blocker.message_id && latestBlocker?.id === message.id) {
                const nodeId = selectedNode, conversationId = chat.id, messageId = blocker.message_id;
                const key = operationKey("retry-message:" + messageId, nodeId);
                const retry = node("button", taskActions.has(key) ? "Retrying…" : "Retry saved message", "secondary");
                retry.type = "button";
                retry.disabled = taskActions.has(key);
                retry.onclick = async () => {
                    if (taskActions.has(key)) return;
                    taskActions.add(key); renderConversation();
                    try {
                        await callAt(nodeId, "harness_retry_message", { conversation_id: conversationId, message_id: messageId });
                        if (selectedNode === nodeId) await refresh();
                    } catch (error) { if (selectedNode === nodeId) showError(error); }
                    finally { taskActions.delete(key); if (selectedNode === nodeId) renderConversation(); }
                };
                panel.append(retry);
            }
            article.append(panel);
        }
        if (attachments.length) { const files = node("div", "", "message-attachments"); for (const attachment of attachments) files.append(attachmentElement(attachment)); article.append(files); }
        container.append(article);
    }
    renderSearchNavigation(messages);
    renderLiveActivity();
    container.scrollTop = nearBottom ? container.scrollHeight : oldScroll;
}
let inspectedTaskId: string | null = null;
let dockTaskId: string | null = null;
let dockSignature = "";
let inspectorSignature = "";
let inspectorTab: "overview" | "changes" | "checks" | "agents" = "overview";
const closeInspectorBtn = document.getElementById("close-task-inspector");
if (closeInspectorBtn) closeInspectorBtn.onclick = () => {
    inspectedTaskId = null;
    inspectorSignature = "";
    dockSignature = "";
    renderTaskInspector();
    renderActiveWorkDock();
};
document.querySelectorAll<HTMLButtonElement>("#inspector-tabs .inspector-tab").forEach(button => {
    button.onclick = () => {
        inspectorTab = (button.dataset.tab as typeof inspectorTab) || "overview";
        inspectorSignature = "";
        document.querySelectorAll<HTMLButtonElement>("#inspector-tabs .inspector-tab").forEach(tab => {
            const active = tab === button;
            tab.classList.toggle("active", active);
            tab.setAttribute("aria-selected", String(active));
        });
        renderTaskInspector();
    };
});
function openInspector(task: Value, tab?: typeof inspectorTab) {
    inspectedTaskId = task.id;
    inspectorSignature = "";
    dockSignature = "";
    if (tab) {
        inspectorTab = tab;
        document.querySelectorAll<HTMLButtonElement>("#inspector-tabs .inspector-tab").forEach(button => {
            const active = button.dataset.tab === tab;
            button.classList.toggle("active", active);
            button.setAttribute("aria-selected", String(active));
        });
    }
    void loadTaskDetails(task).catch(showError);
    renderTaskInspector();
    renderActiveWorkDock();
}
function renderActiveWorkDock() {
    const dock = document.getElementById("active-work-dock");
    if (!dock) return;
    const activeStates = new Set([...runningStates, "waiting_for_approval", "waiting_for_quota", "blocked", "interrupted", "ready"]);
    const ownTasks: Value[] = (snapshot.tasks || [])
        .filter((t: Value) => t.conversation_id === drafts.active && activeStates.has(t.status))
        .sort((a: Value, b: Value) => taskPriority(a.status) - taskPriority(b.status) || timestampValue(b.updated_at) - timestampValue(a.updated_at));
    if (!ownTasks.length) {
        dockTaskId = null;
        if (!dock.hidden) {
            dock.hidden = true;
            dock.replaceChildren();
            dockSignature = "";
        }
        return;
    }
    const task = ownTasks.find(t => t.id === dockTaskId) || ownTasks[0];
    dockTaskId = task.id;
    const calls: Value[] = (snapshot.active_activity || []).filter((c: Value) => c.task_id === task.id);
    const live = calls[0];
    const nextSig = JSON.stringify([task.id, task.status, task.unit_index, task.updated_at, task.error, task.pending_action, task.progress, live, ownTasks.length, inspectedTaskId === task.id, taskActions.has(operationKey(task.id))]);
    if (nextSig === dockSignature && !dock.hidden) return;
    dockSignature = nextSig;
    dock.hidden = false;
    const isRunning = runningStates.includes(task.status);
    const tone = isRunning ? "running" : task.status === "ready" ? "ready" : "attention";
    dock.className = `active-work-dock tone-${tone}`;
    const currentUnit = (task.units || [])[task.progress?.current_unit_index ?? task.unit_index ?? 0] || (task.units || []).slice(-1)[0];
    const title = task.progress?.current_title || currentUnit?.title || task.goal || "Active task";

    const top = node("div", "", "dock-top");
    const left = node("div", "", "dock-summary");
    const glyph = node("span", "", `activity-glyph ${isRunning ? "running" : ""}`);
    glyph.setAttribute("aria-hidden", "true");
    left.append(glyph, status(task.status), node("strong", title.length > 110 ? `${title.slice(0, 109).trimEnd()}…` : title, "dock-title"));
    if (ownTasks.length > 1) {
        const idx = ownTasks.findIndex(t => t.id === task.id);
        const switcher = node("button", `${idx + 1}/${ownTasks.length} · +${ownTasks.length - 1} parallel`, "dock-pill dock-pill-btn");
        switcher.type = "button";
        switcher.title = "Switch active task";
        switcher.onclick = () => {
            const next = ownTasks[(idx + 1) % ownTasks.length];
            dockTaskId = next.id;
            dockSignature = "";
            if (inspectedTaskId) openInspector(next);
            else renderActiveWorkDock();
        };
        left.append(switcher);
    }
    top.append(left);

    const actions = node("div", "", "dock-actions");
    const inspectBtn = node("button", inspectedTaskId === task.id ? "Hide inspector" : "Inspector", "secondary dock-btn");
    inspectBtn.type = "button";
    inspectBtn.onclick = () => {
        if (inspectedTaskId === task.id) {
            inspectedTaskId = null;
            inspectorSignature = "";
            dockSignature = "";
            renderTaskInspector();
            renderActiveWorkDock();
        } else openInspector(task);
    };
    actions.append(inspectBtn);
    const liveApproval = task.pending_action?.kind === "tool_approval" && task.pending_action.live === true && task.pending_action.id;
    if (isRunning && task.status !== "cancelling") {
        const stopBtn = node("button", "Stop", "quiet dock-btn");
        stopBtn.type = "button";
        stopBtn.disabled = taskActions.has(operationKey(task.id));
        stopBtn.onclick = () => runTaskAction("harness_cancel_task", task.id);
        actions.append(stopBtn);
    } else if (!liveApproval && ["blocked", "interrupted", "cancelled", "waiting_for_quota", "waiting_for_approval"].includes(task.status)) {
        const resumeBtn = node("button", "Resume", "primary dock-btn");
        resumeBtn.type = "button";
        resumeBtn.disabled = taskActions.has(operationKey(task.id));
        resumeBtn.onclick = () => runTaskAction("harness_resume_task", task.id);
        actions.append(resumeBtn);
        if (task.status !== "cancelled") {
            const cancelBtn = node("button", "Cancel task", "quiet dock-btn");
            cancelBtn.type = "button";
            cancelBtn.disabled = taskActions.has(operationKey(task.id));
            cancelBtn.onclick = () => runTaskAction("harness_cancel_task", task.id);
            actions.append(cancelBtn);
        }
    } else if (task.status === "ready") {
        const applyBtn = node("button", "Apply changes", "primary dock-btn");
        applyBtn.type = "button";
        applyBtn.disabled = taskActions.has(operationKey(task.id));
        applyBtn.onclick = () => runTaskAction("harness_integrate_task", task.id);
        actions.append(applyBtn);
    }
    top.append(actions);

    const meta = node("div", "", "dock-meta");
    const total = task.progress?.total_units || (task.units || []).length || 0;
    const completed = task.progress?.completed_units || 0;
    if (total > 0) {
        const segs = node("div", "", "dock-segments");
        const activeIndex = Math.min(task.progress?.current_unit_index ?? completed, total - 1);
        for (let i = 0; i < total; i++) {
            const unitState = i < completed ? "done" : i === activeIndex && isRunning ? "active" : "pending";
            segs.append(node("span", "", `dock-seg ${unitState}`));
        }
        meta.append(segs, node("span", `Unit ${Math.min(activeIndex + 1, total)}/${total}`, "dock-unit-label"));
    }
    const liveModel = live?.observed_model || live?.model || (task.status === "implementing" && currentUnit?.implementer ? providerLabel(currentUnit.implementer) : "");
    if (liveModel) meta.append(node("span", liveModel, "dock-pill"));
    const liveText = live?.label || (task.pending_action?.reason ? String(task.pending_action.reason).split("\n")[0].slice(0, 140) : task.error ? String(task.error).split("\n")[0].slice(0, 140) : "");
    if (liveText) meta.append(node("span", liveText, "dock-live-text"));
    if (live?.last_update_at) {
        const since = node("span", "", "activity-time dock-since");
        since.dataset.activitySince = live.last_update_at;
        since.dataset.activityPrefix = "";
        since.dataset.activitySuffix = " ago";
        meta.append(since);
    }

    const parts: HTMLElement[] = [top, meta];
    if (liveApproval) {
        const approval = task.pending_action;
        const bar = node("div", "", "dock-approval");
        bar.append(node("strong", `${providerLabel(approval.provider)} requests ${approval.tool_name || "an action"}`));
        const buttons = node("div", "", "inline-actions");
        for (const [decision, label] of [["allow", "Allow once"], ["deny", "Deny"]]) {
            const btn = node("button", label, decision === "allow" ? "primary dock-btn" : "secondary dock-btn");
            btn.type = "button";
            btn.disabled = taskActions.has(operationKey(task.id));
            btn.onclick = () => resolveApproval(task.id, approval.id, decision);
            buttons.append(btn);
        }
        bar.append(buttons);
        if (approval.input && Object.keys(approval.input).length) {
            const preview = typeof approval.input === "string" ? approval.input : JSON.stringify(approval.input, null, 2);
            bar.append(node("pre", preview.slice(0, 400), "dock-approval-input"));
        }
        parts.push(bar);
    }
    dock.replaceChildren(...parts);
    updateActivityTimes();
}
function renderTaskInspector() {
    const panel = document.getElementById("task-inspector");
    const body = document.getElementById("inspector-body");
    if (!panel || !body) return;
    if (!inspectedTaskId) {
        if (!panel.hidden) { panel.hidden = true; inspectorSignature = ""; }
        return;
    }
    const summary = (snapshot.tasks || []).find((t: Value) => t.id === inspectedTaskId);
    if (!summary) {
        panel.hidden = true;
        inspectorSignature = "";
        return;
    }
    const full = taskDetails.get(summary.id) || summary;
    const diff = taskDiffs.get(summary.id);
    const live = (snapshot.active_activity || []).find((c: Value) => c.task_id === summary.id);
    const nextSig = JSON.stringify([summary.id, inspectorTab, summary.status, summary.updated_at, live, full.units, full.receipts?.length, full.discussion?.length, diff]);
    if (nextSig === inspectorSignature && !panel.hidden) return;
    inspectorSignature = nextSig;
    panel.hidden = false;
    const units: Value[] = full.units || [];
    const activeUnit = units[summary.progress?.current_unit_index ?? summary.unit_index ?? 0] || units.at(-1);
    const shortTitle = activeUnit?.title || summary.progress?.current_title || String(summary.goal || "Task details").trim().split("\n")[0];
    const titleEl = document.getElementById("inspector-title");
    if (titleEl) {
        titleEl.textContent = shortTitle.length > 100 ? `${shortTitle.slice(0, 99).trimEnd()}…` : shortTitle;
        titleEl.title = shortTitle;
    }
    const eyebrowEl = document.getElementById("inspector-eyebrow");
    if (eyebrowEl) {
        const total = summary.progress?.total_units || units.length;
        const current = Math.min((summary.progress?.current_unit_index ?? summary.unit_index ?? 0) + 1, Math.max(total, 1));
        const stateLabel = (status(summary.status).textContent || summary.status || "").toUpperCase();
        eyebrowEl.textContent = total ? `UNIT ${current} OF ${total} · ${stateLabel}` : stateLabel || "TASK INSPECTOR";
    }
    const items: HTMLElement[] = [];

    if (inspectorTab === "overview") {
        if (live || runningStates.includes(summary.status)) {
            items.push(activityCard(live, { title: status(summary.status).textContent || summary.status, startedAt: summary.updated_at, pending: runningStates.includes(summary.status) }));
        }
        if (summary.goal && String(summary.goal).trim() !== shortTitle) {
            const goalBox = disclosure(`inspector:${summary.id}:goal`, "Full task goal", "inspector-goal");
            goalBox.append(node("p", String(summary.goal).trim(), "small-note inspector-goal-text"));
            items.push(goalBox);
        }
        const checklist = node("div", "", "inspector-checklist");
        for (const [idx, unit] of (full.units || []).entries()) {
            const row = node("div", "", `inspector-unit status-${unit.status || "pending"}`);
            const mark = unit.status === "completed" ? "✓" : unit.status === "implementing" ? "●" : String(idx + 1);
            const head = node("div", "", "inspector-unit-head");
            head.append(node("span", mark, `inspector-mark ${unit.status || "pending"}`), node("strong", unit.title || `Unit ${idx + 1}`), status(unit.status || "pending"));
            row.append(head);
            if (unit.implementer) row.append(node("p", recordedTeam(unit), "work-team"));
            if (unit.commit) row.append(node("code", String(unit.commit).slice(0, 10)));
            checklist.append(row);
        }
        items.push(checklist);
    } else if (inspectorTab === "changes") {
        if (diff?.error) items.push(node("p", diff.error, "small-note"));
        else if (diff) {
            const files = node("div", "", "changed-files");
            for (const file of diff.files || []) files.append(node("div", `${file.status || "M"}  ${file.path}`, "changed-file"));
            items.push(files);
            items.push(diff.diff ? renderDiff(diff.diff) : node("p", "No working changes yet.", "small-note"));
        } else items.push(node("p", "Loading changes…", "small-note"));
    } else if (inspectorTab === "checks") {
        const receipts: Value[] = full.receipts || [];
        if (!receipts.length) items.push(node("p", "No check or review receipts recorded yet.", "small-note"));
        for (const [rIdx, receipt] of [...receipts].reverse().entries()) {
            const model = receipt.details?.model || receipt.details?.requested_model || receipt.requested_model;
            const cmd = Array.isArray(receipt.details?.argv) ? receipt.details.argv.join(" ") : "";
            const label = [receipt.kind || receipt.role || "Receipt", cmd || (receipt.provider ? providerLabel(receipt.provider) : ""), model, receipt.status].filter(Boolean).join(" · ");
            const card = disclosure(`inspector:${summary.id}:receipt:${receipt.id ?? rIdx}`, label, "inspector-receipt");
            card.append(node("pre", JSON.stringify(receipt, null, 2)));
            items.push(card);
        }
    } else if (inspectorTab === "agents") {
        const discussion: Value[] = full.discussion || [];
        if (!discussion.length) items.push(node("p", "Worker messages appear here once agents start.", "small-note"));
        for (const [mIdx, message] of discussion.entries()) {
            const usage = message.metadata?.native_usage;
            const usageText = usage && typeof usage === "object"
                ? Object.entries(usage).map(([k, v]) => `${k.replace(/_/g, " ")}: ${Number(v).toLocaleString()}`).join(", ")
                : "";
            const label = [providerLabel(message.provider), message.model, message.role, message.direction, usageText ? `tokens (${usageText})` : ""].filter(Boolean).join(" · ");
            const entry = disclosure(`inspector:${summary.id}:agent:${message.id ?? mIdx}`, label, "worker-inspector-entry");
            entry.append(node("pre", String(message.content || ""), "worker-message-content"));
            items.push(entry);
        }
    }
    body.replaceChildren(...items);
    updateActivityTimes();
}
function renderLiveActivity() {
    renderActiveWorkDock();
    renderTaskInspector();
    const container = $("messages");
    const chat = conversation?.id === drafts.active ? conversation : null;
    const calls: Value[] = (snapshot.active_activity || []).filter((call: Value) => call.conversation_id === drafts.active);
    const tasks: Value[] = (snapshot.tasks || []).filter((task: Value) => task.conversation_id === drafts.active);
    const roleLabels: Record<string, string> = { planner: "Planning", implementer: "Implementing", reviewer: "Reviewing", coordinator: "Coordinating" };
    for (const card of container.querySelectorAll<HTMLElement>(".work-card[data-task-id]")) {
        const task = tasks.find(item => item.id === card.dataset.taskId);
        if (!task) continue;
        const area = card.querySelector<HTMLElement>(".work-live-activity");
        if (!area) continue;
        const active = calls.filter(call => call.task_id === task.id);
        const signature = JSON.stringify([active, task.status, task.unit_index]);
        if (area.dataset.activitySignature === signature) continue;
        area.dataset.activitySignature = signature;
        area.replaceChildren();
        const running = runningStates.includes(task.status);
        if (!running && !active.length) { area.hidden = true; continue; }
        area.hidden = false;
        if (active.length) {
            for (const call of active) {
                area.append(activityCard(call, { title: providerLabel(call.provider) + " · " + (roleLabels[call.role] || "Working") }));
            }
        } else {
            area.append(activityCard(undefined, { title: status(task.status).textContent || "Working", startedAt: task.updated_at || task.created_at }));
        }
    }
    const pending = [...(chat?.messages || [])].reverse().find((message: Value) => ["queued", "processing", "waiting_for_quota"].includes(message.status));
    const reply = calls.find(call => !call.task_id || !tasks.some(task => task.id === call.task_id));
    let area = container.querySelector<HTMLElement>(".reply-live-activity");
    if (!pending && !reply) { area?.remove(); return; }
    if (!area) {
        const nearBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 120;
        area = node("section", "", "reply-live-activity");
        container.append(area);
        container.parentElement!.classList.remove("empty-chat");
        if (nearBottom) container.scrollTop = container.scrollHeight;
    }
    const signature = JSON.stringify([pending?.id, pending?.status, reply]);
    if (area.dataset.activitySignature === signature) return;
    area.dataset.activitySignature = signature;
    const waiting = pending?.status === "waiting_for_quota";
    area.replaceChildren(activityCard(reply, {
        title: waiting ? "Waiting for subscription quota" : pending?.status === "queued" && !reply ? "Message queued" : providerLabel(reply?.provider || chat?.provider || "agy") + " · Preparing reply",
        model: $("composer-provider-detail").textContent || "",
        startedAt: pending?.created_at,
        pending: !waiting,
    }));
}
function renderWork(task: Value) {
    const card = node("article", "", "work-card");
    card.dataset.taskId = task.id;
    const heading = node("div", "", "work-heading");
    const symbol = icon(task.status === "integrated" ? "check" : "spark");
    heading.append(symbol, status(task.status));
    const currentUnit = task.units?.[task.unit_index] || task.units?.at(-1);
    const title = currentUnit?.title || task.progress?.current_title || task.goal?.trim().split("\n")[0] || "Project work";
    card.append(heading, node("h3", title.length > 160 ? `${title.slice(0, 159).trimEnd()}…` : title, "work-title"));
    if (currentUnit?.implementer)
        card.append(node("p", recordedTeam(currentUnit), "work-team"));
    if (task.progress?.total_units) {
        const progress = node("div", "", "work-increment-progress");
        const total = task.progress.total_units;
        const completed = task.progress.completed_units || 0;
        const meter = node("progress");
        meter.max = total; meter.value = completed;
        meter.setAttribute("aria-label", "Completed implementation increments");
        progress.append(node("span", `Increment ${Math.min((task.progress.current_unit_index ?? completed) + 1, total)} of ${total} · ${completed} complete`), meter);
        card.append(progress);
    }
    card.append(node("div", "", "work-live-activity"));
    const approval = task.pending_action;
    const duplicatedInChat = (approval?.kind === "input" || approval?.kind === "wait") && approval?.reason && (conversation?.messages || []).some((m: Value) => m.role === "assistant" && m.content === approval.reason);
    const problem = approval?.kind === "permission"
        ? `${approval.provider ? providerLabel(approval.provider) : "The provider"} needs permission to continue. Review Details, resolve the required access in the provider client, then resume.`
        : duplicatedInChat ? "" : approval?.reason || task.error;
    if (problem) {
        const summary = String(problem).split("\n")[0];
        card.append(node("p", summary.length > 350 ? `${summary.slice(0, 349).trimEnd()}…` : summary, "work-problem"));
    }
    if (approval?.retry_at) card.append(node("p", `Retry after ${new Date(approval.retry_at).toLocaleString()}`, "small-note"));
    const liveApproval = approval?.kind === "tool_approval" && approval.live === true && approval.id;
    if (liveApproval) {
        const request = node("section", "", "approval-request");
        request.append(node("strong", `${providerLabel(approval.provider)} requests ${approval.tool_name || "an action"}`));
        request.append(node("pre", typeof approval.input === "string" ? approval.input : JSON.stringify(approval.input || {}, null, 2)));
        const choices = node("div", "", "inline-actions");
        for (const [decision, label] of [["allow", "Allow once"], ["deny", "Deny"]]) {
            const button = node("button", label, decision === "allow" ? "primary" : "secondary");
            button.disabled = taskActions.has(operationKey(task.id));
            button.onclick = () => resolveApproval(task.id, approval.id, decision);
            choices.append(button);
        }
        request.append(choices); card.append(request);
    }
    const controls = node("div", "", "work-controls");
    for (const [label, name, visible] of [["Stop", "harness_cancel_task", runningStates.includes(task.status) && task.status !== "cancelling"], ["Resume", "harness_resume_task", !liveApproval && ["blocked", "interrupted", "cancelled", "waiting_for_quota", "waiting_for_approval"].includes(task.status)], ["Apply changes", "harness_integrate_task", task.status === "ready"]] as [
        string,
        string,
        boolean
    ][]) {
        if (!visible)
            continue;
        const button = node("button", label, label === "Apply changes" ? "primary" : "secondary");
        button.disabled = taskActions.has(operationKey(task.id));
        button.onclick = () => runTaskAction(name, task.id);
        controls.append(button);
    }
    const inspectCard = node("button", inspectedTaskId === task.id ? "Hide inspector" : "Inspector", "quiet");
    inspectCard.type = "button";
    inspectCard.onclick = () => {
        if (inspectedTaskId === task.id) {
            inspectedTaskId = null;
            inspectorSignature = "";
            dockSignature = "";
            renderTaskInspector();
            renderActiveWorkDock();
            renderConversation();
        } else {
            openInspector(task);
        }
    };
    controls.append(inspectCard);
    const detail = node("button", openDetails.has(task.id) ? "Hide details" : "Details", "quiet");
    detail.setAttribute("aria-expanded", String(openDetails.has(task.id)));
    detail.onclick = async () => {
        if (openDetails.has(task.id)) {
            openDetails.delete(task.id);
            renderConversation();
            if ($<HTMLDialogElement>("other-work-dialog").open)
                renderOtherWork();
        }
        else {
            openDetails.add(task.id);
            renderConversation();
            if ($<HTMLDialogElement>("other-work-dialog").open)
                renderOtherWork();
            try {
                await loadTaskDetails(task);
            }
            catch (problem) {
                showError(problem);
            }
        }
    };
    controls.append(detail);
    card.append(controls);
    if (task.status === "ready")
        card.append(node("p", "Applies the reviewed changes locally. Nothing is pushed or deployed.", "small-note"));
    if (task.pending_acceptance?.length) {
        const notice = node("div", "", "acceptance-note");
        notice.append(node("strong", "Still to verify"), node("p", task.pending_acceptance.map((gate: Value) => gate.name || gate.description).join(" · ")));
        card.append(notice);
    }
    if (openDetails.has(task.id))
        card.append(renderWorkDetails(task));
    return card;
}
function renderWorkDetails(summary: Value) {
    const section = node("section", "", "work-details");
    const full = taskDetails.get(summary.id);
    if (!full) {
        section.append(node("p", "Loading details…", "small-note"));
        return section;
    }
    const task = { ...summary, ...full };
    const problems = [...new Set([task.error, task.pending_action?.reason].filter(Boolean).map(String))];
    if (problems.length) {
        const error = node("details", "", "receipt");
        error.append(node("summary", "What needs attention"));
        for (const problem of problems) error.append(node("pre", problem));
        section.append(error);
    }
    const changes = node("div", "", "work-changes");
    for (const unit of task.units || []) {
        const row = node("div", "", "work-change");
        row.append(node("strong", unit.title), status(unit.status));
        if (unit.commit)
            row.append(node("code", String(unit.commit).slice(0, 10)));
        if (unit.implementer)
            row.append(node("p", recordedTeam(unit), "work-team"));
        if (unit.routing_reason)
            row.append(node("p", unit.routing_reason));
        changes.append(row);
    }
    section.append(changes);
    const diff = taskDiffs.get(summary.id);
    const changesDetail = disclosure(`${summary.id}:diff`, "Changed files", "changes-disclosure");
    if (diff?.error) changesDetail.append(node("p", diff.error, "small-note"));
    else if (diff) {
        const files = node("div", "", "changed-files");
        for (const file of diff.files || []) files.append(node("div", `${file.status || "M"}  ${file.path}`, "changed-file"));
        changesDetail.append(files);
        if (diff.diff) changesDetail.append(renderDiff(diff.diff)); else changesDetail.append(node("p", "No working changes to show.", "small-note"));
        if (diff.truncated) changesDetail.append(node("p", "Preview shortened. The complete changes remain in the project.", "small-note"));
    }
    else changesDetail.append(node("p", "Loading changes…", "small-note"));
    section.append(changesDetail);
    const discussion: Value[] = full.discussion || [];
    const thread = disclosure(`${summary.id}:workers`, `Worker conversation${discussion.length ? ` · ${discussion.length}` : ""}`, "worker-thread");
    for (const message of discussion) {
        const entry = node("article", "", `worker-message ${message.direction || ""}`);
        const usage = message.metadata?.native_usage;
        const usageText = usage && typeof usage === "object"
            ? Object.entries(usage).map(([key, value]) => `${key.replace(/_/g, " ")}: ${Number(value).toLocaleString()}`).join(", ")
            : "";
        entry.append(node("div", [providerLabel(message.provider), message.model, message.role, message.direction, message.status, usageText ? `tokens (${usageText})` : ""].filter(Boolean).join(" · "), "worker-message-label"));
        const content = node("pre", String(message.content || ""), "worker-message-content");
        entry.append(content); thread.append(entry);
    }
    if (!discussion.length) thread.append(node("p", "Original worker messages appear here when work starts.", "small-note"));
    section.append(thread);
    for (const receipt of full.receipts || []) {
        const entry = node("details", "", "receipt");
        const model = receipt.details?.model || receipt.details?.requested_model || receipt.requested_model;
        const effort = receipt.details?.requested_effort ?? receipt.requested_effort;
        entry.append(node("summary", [receipt.role || receipt.kind || "Evidence", receipt.provider ? recordedName(receipt.provider, { model, effort }) : "", receipt.status].filter(Boolean).join(" · ")), node("pre", JSON.stringify(receipt, null, 2)));
        section.append(entry);
    }
    if (!full.receipts?.length)
        section.append(node("p", "Reviews and checks will appear here as work runs.", "small-note"));
    return section;
}
function disclosure(key: string, title: string, className = "") {
    const details = node("details", "", `receipt ${className}`);
    details.open = expandedDisclosures.has(key);
    details.append(node("summary", title));
    details.ontoggle = () => { if (!details.isConnected) return; if (details.open) expandedDisclosures.add(key); else expandedDisclosures.delete(key); };
    return details;
}
function renderDiff(text: string) {
    const pre = node("pre", "", "diff-preview");
    for (const line of text.split("\n")) { const span = node("span", line + "\n", line.startsWith("+") && !line.startsWith("+++") ? "diff-added" : line.startsWith("-") && !line.startsWith("---") ? "diff-removed" : line.startsWith("@@") ? "diff-hunk" : ""); pre.append(span); }
    return pre;
}
async function loadTaskDetails(task: Value) {
    const nodeId = selectedNode;
    const revision = (taskDetailRequests.get(task.id) || 0) + 1;
    taskDetailRequests.set(task.id, revision);
    const [detail, diff] = await Promise.allSettled([callAt(nodeId, "harness_task", { task_id: task.id }), callAt(nodeId, "harness_task_diff", { task_id: task.id })]);
    if (selectedNode !== nodeId || taskDetailRequests.get(task.id) !== revision) return;
    if (detail.status === "rejected") throw detail.reason;
    taskDetails.set(task.id, detail.value);
    taskDiffs.set(task.id, diff.status === "fulfilled" ? diff.value : { error: errorText(diff.reason) });
    taskDetailVersions.set(task.id, JSON.stringify(task));
    renderConversation();
    if ($<HTMLDialogElement>("other-work-dialog").open) renderOtherWork();
}
async function taskMutation(taskId: string, name: string, args: Value) {
    const nodeId = selectedNode, key = operationKey(taskId, nodeId);
    if (taskActions.has(key)) return;
    taskActions.add(key); renderConversation();
    if ($<HTMLDialogElement>("other-work-dialog").open) renderOtherWork();
    try {
        await callAt(nodeId, name, args);
        if (nodeId === selectedNode) await refresh();
    } catch (problem) { if (nodeId === selectedNode) showError(problem); }
    finally {
        taskActions.delete(key);
        if (nodeId === selectedNode) { renderConversation(); if ($<HTMLDialogElement>("other-work-dialog").open) renderOtherWork(); }
    }
}
function runTaskAction(name: string, taskId: string) { return taskMutation(taskId, name, { task_id: taskId }); }
function resolveApproval(taskId: string, approvalId: string, decision: string) { return taskMutation(taskId, "harness_resolve_approval", { approval_id: approvalId, decision }); }
async function selectChat(key: string, saveCurrent = true) {
    messageActions.clear(); searchMatchIndex = -1;
    voice.cancelAll();
    if (saveCurrent)
        saveDraft();
    selectionRevision++;
    conversationRequest++;
    conversation = null;
    inspectedTaskId = null;
    dockTaskId = null;
    dockSignature = "";
    inspectorSignature = "";
    renderedVersion = "";
    drafts.select(key);
    closeNavigation();
    closeProjectPicker();
    $<HTMLTextAreaElement>("message-input").value = drafts.get().message;
    resizeComposer();
    banner();
    renderNavigation();
    renderHeader();
    renderWelcome();
    if (isDraft()) renderLiveActivity();
    else { renderActiveWorkDock(); renderTaskInspector(); }
    if (!isDraft()) {
        const revision = selectionRevision;
        const request = ++conversationRequest;
        const result = await call("harness_conversation", { conversation_id: key });
        if (revision !== selectionRevision || request !== conversationRequest || drafts.active !== key)
            return;
        conversation = result;
        renderConversation();
    }
}
async function refresh() {
    const request = ++snapshotRequest;
    const nodeId = selectedNode;
    const next = await callAt(nodeId, "harness_open_workspace");
    if (request !== snapshotRequest || nodeId !== selectedNode)
        return;
    notifyChanges(next, nodeId);
    snapshot = next;
    if (!isDraft() && !(snapshot.conversations || []).some((chat: Value) => chat.id === drafts.active)) {
        saveDraft();
        voice.cancelAll();
        drafts.newChat();
        conversation = null;
        $<HTMLTextAreaElement>("message-input").value = "";
    }
    renderNavigation();
    renderHeader();
    $("other-work-button").hidden = !(snapshot.tasks || []).some((task: Value) => !task.conversation_id);
    if ($<HTMLDialogElement>("other-work-dialog").open)
        renderOtherWork();
    const key = drafts.active;
    const revision = selectionRevision;
    const read = ++conversationRequest;
    if (!isDraft(key)) {
        const result = await call("harness_conversation", { conversation_id: key });
        if (read !== conversationRequest || revision !== selectionRevision || key !== drafts.active)
            return;
        conversation = result;
    }
    renderConversation();
    await Promise.all((snapshot.tasks || []).filter((task: Value) => (openDetails.has(task.id) || inspectedTaskId === task.id) && taskDetailVersions.get(task.id) !== JSON.stringify(task)).map((task: Value) => loadTaskDetails(task).catch(() => {})));
    connection(true);
}
async function poll() {
    if (stopped || polling)
        return;
    if (document.hidden && !window.relayDesktop) {
        pollTimer = setTimeout(poll, 3000);
        return;
    }
    polling = true;
    const nodeId = selectedNode;
    try {
        const page = await callAt(nodeId, "harness_events", { after: cursor });
        if (nodeId !== selectedNode) return;
        cursor = page.next_cursor ?? cursor;
        if (page.events?.length || failedPolls)
            await refresh();
        if (remoteConnections && !embedded && client.mode !== "device")
            await refreshConnections();
        connection(true);
        if (failedPolls)
            banner();
        failedPolls = 0;
    }
    catch (problem) {
        if (nodeId !== selectedNode) return;
        failedPolls++;
        if (isAbortError(problem) && failedPolls < 2) return;
        connection(false);
        banner(`Connection interrupted. Your saved work is kept. ${errorText(problem)}`);
    }
    finally {
        polling = false;
        if (!stopped)
            pollTimer = setTimeout(poll, Math.min(1500 * (failedPolls + 1), 10000));
    }
}
async function start() {
    stopped = false;
    $("unlock").hidden = true;
    $("workspace").hidden = false;
    $<HTMLTextAreaElement>("message-input").value = drafts.get().message;
    await refresh();
    resizeComposer();
    if (remoteConnections && !embedded && client.mode !== "device")
        await refreshConnections();
    await followLaunch();
    cursor = snapshot.event_cursor || 0;
    startDesktopMonitor();
    if (pollTimer)
        clearTimeout(pollTimer);
    pollTimer = setTimeout(poll, 1000);
}
async function sendMessage() {
    if (voice.isRecording) return;
    saveDraft();
    const nodeId = selectedNode, store = drafts, initialKey = store.active;
    const draft = store.get(initialKey), message = draft.message.trim(), project = projectFor(initialKey);
    const settings = structuredClone(settingsFor(initialKey));
    const promptOverrides = draft.promptOverrides ? structuredClone(draft.promptOverrides) : null;
    const wireOverrides: Value | null = promptOverrides ? structuredClone(promptOverrides) : null;
    if (wireOverrides) for (const provider of Object.keys(settings.providers)) {
        if (!(provider in wireOverrides.providers)) wireOverrides.providers[provider] = null;
    }
    const attachments = structuredClone(draft.attachments);
    if ((!message && !attachments.length) || sending.has(operationKey(initialKey, nodeId)) || uploading.get(operationKey(initialKey, nodeId)) || externalChat()) return;
    let key = initialKey;
    sending.add(operationKey(key, nodeId)); renderHeader();
    try {
        if (isDraft(key)) {
            const payload = { project_id: project?.id || null, settings, ...(draft.title ? { title: draft.title } : {}) };
            const operation = operationKey(`create-chat:${key}`, nodeId), request = requestId(operation, payload);
            const created = await callAt(nodeId, "harness_create_chat", { ...payload, request_id: request });
            requestCompleted(operation, request);
            store.migrate(key, created.id); key = created.id; sending.add(operationKey(key, nodeId));
            if (nodeId === selectedNode) {
                snapshotRequest++;
                if (!snapshot.conversations.some((item: Value) => item.id === created.id)) snapshot.conversations.push(created);
                if (store.active === key) { selectionRevision++; conversation = created; voice.observe(operationKey(key), created.messages || []); renderNavigation(); renderHeader(); }
            }
        }
        const payload = { conversation_id: key, message, ...(wireOverrides ? { prompt_overrides: wireOverrides } : {}), ...(attachments.length ? { attachments } : {}) };
        const operation = operationKey(`send:${key}`, nodeId), request = requestId(operation, payload);
        await callAt(nodeId, "harness_send_message", { ...payload, request_id: request });
        requestCompleted(operation, request);
        const current = store.get(key);
        store.update(key, { message: current.message.trim() === message ? "" : current.message, attachments: current.attachments.filter(item => !attachments.some(sent => sent.id === item.id)), promptOverrides: JSON.stringify(current.promptOverrides) === JSON.stringify(promptOverrides) ? null : current.promptOverrides });
        if (nodeId === selectedNode) {
            if (store.active === key) { $<HTMLTextAreaElement>("message-input").value = store.get(key).message; resizeComposer(); banner(); }
            await refresh();
        }
    } catch (problem) { if (nodeId === selectedNode) showError(problem); }
    finally { sending.delete(operationKey(initialKey, nodeId)); sending.delete(operationKey(key, nodeId)); if (nodeId === selectedNode) { renderNavigation(); renderHeader(); } }
}
function openProjectPicker(prompt = "Open a folder or start something new.") {
    saveDraft();
    const target = { key: drafts.active, nodeId: selectedNode, store: drafts };
    projectTarget = target;
    const project = projectFor();
    const savedChat = Boolean(currentChat()?.project_id);
    $("project-popover").hidden = false;
    $("project-chip").setAttribute("aria-expanded", "true");
    $("project-prompt").textContent = savedChat ? "This chat stays with its project. Start a new chat to use another folder." : prompt;
    for (const id of ["open-folder", "new-project", "enter-project-path"])
        $<HTMLButtonElement>(id).disabled = savedChat || pickerBusy;
    $("picker-status").textContent = "";
    $("remove-project").hidden = savedChat || !project;
    const recent = $("recent-projects");
    recent.replaceChildren();
    $("recent-projects-section").hidden = savedChat || !snapshot.projects?.length;
    for (const item of (snapshot.projects || []).slice().sort((a: Value, b: Value) => String(b.created_at).localeCompare(String(a.created_at)))) {
        const button = node("button", "", "recent-project");
        button.append(icon("folder"), node("span", item.name), node("small", item.path || ""));
        button.onclick = () => attachProject(item, target).catch(error => { if (currentProjectTarget(target)) showError(error); });
        recent.append(button);
    }
    positionProjectPicker();
}
function positionProjectPicker() {
    const popover = $("project-popover");
    if (popover.hidden)
        return;
    const anchor = $("project-chip").getBoundingClientRect();
    const style = getComputedStyle(document.documentElement);
    const inset = (edge: string) => Number.parseFloat(style.getPropertyValue(`--host-${edge}`)) || 0;
    const top = inset("top") + 12, bottom = innerHeight - inset("bottom") - 12;
    const left = inset("left") + 12, right = innerWidth - inset("right") - 12;
    const above = anchor.top - top - 8, below = bottom - anchor.bottom - 8;
    const placeAbove = above >= 300 || above > below;
    const width = Math.min(380, Math.max(100, right - left));
    popover.style.position = "fixed";
    popover.style.bottom = "auto";
    popover.style.width = `${width}px`;
    popover.style.left = `${Math.max(left, Math.min(anchor.left, right - width))}px`;
    popover.style.maxHeight = `${Math.max(80, placeAbove ? above : below)}px`;
    const height = popover.getBoundingClientRect().height;
    popover.style.top = `${Math.max(top, Math.min(placeAbove ? anchor.top - height - 8 : anchor.bottom + 8, bottom - height))}px`;
}
window.addEventListener("resize", positionProjectPicker);
function currentProjectTarget(target: ProjectTarget) { return target === projectTarget && target.nodeId === selectedNode && target.key === drafts.active; }
async function attachProject(project: Value, target: ProjectTarget) {
    const { key, nodeId, store } = target;
    let result: Value | undefined;
    if (!isDraft(key)) {
        result = await callAt(nodeId, "harness_attach_conversation_project", { conversation_id: key, project_id: project.id });
    }
    store.update(key, { projectId: project.id });
    if (nodeId !== selectedNode) return;
    if (result) {
        const index = snapshot.conversations.findIndex((item: Value) => item.id === key);
        if (index >= 0) snapshot.conversations[index] = { ...snapshot.conversations[index], ...result, project_id: project.id };
        if (conversation?.id === key) conversation = { ...conversation, ...result, project_id: project.id };
    }
    if (!(snapshot.projects || []).some((item: Value) => item.id === project.id))
        snapshot.projects.push(project);
    renderNavigation();
    if (key === drafts.active) {
        renderHeader();
        if (currentProjectTarget(target)) {
            closeProjectPicker();
            $<HTMLTextAreaElement>("message-input").focus();
        }
    }
}
async function pickFolder(purpose: "open" | "parent") {
    const target = projectTarget;
    if (pickerBusy || !target)
        return;
    pickerBusy = true;
    const statusElement = purpose === "open" ? $("picker-status") : $("create-project-status");
    statusElement.textContent = `Choose a folder on ${nodeName()}…`;
    const button = $<HTMLButtonElement>(purpose === "open" ? "open-folder" : "choose-project-parent");
    button.disabled = true;
    try {
        const result = target.nodeId === "local" && window.relayDesktop?.pickFolder ? await window.relayDesktop.pickFolder({ purpose }) : await callAt(target.nodeId, "harness_pick_folder", { purpose });
        if (result.status === "cancelled") {
            if (currentProjectTarget(target)) statusElement.textContent = "Folder selection cancelled.";
            return;
        }
        if (result.status !== "selected") {
            if (currentProjectTarget(target)) statusElement.textContent = result.message || "Folder picker unavailable. You can enter the path instead.";
            return;
        }
        if (purpose === "parent") {
            if (!currentProjectTarget(target)) return;
            $<HTMLInputElement>("create-project-parent").value = result.path;
            statusElement.textContent = "";
        }
        else {
            if (currentProjectTarget(target)) statusElement.textContent = "Opening project…";
            await attachProject(await callAt(target.nodeId, "harness_open_project", { path: result.path }), target);
        }
    }
    catch (problem) {
        if (currentProjectTarget(target)) statusElement.textContent = errorText(problem);
    }
    finally {
        pickerBusy = false;
        button.disabled = false;
    }
}
$("message-form").onsubmit = event => { event.preventDefault(); sendMessage(); };
$<HTMLTextAreaElement>("message-input").oninput = () => { saveDraft(); resizeComposer(); renderHeader(); if (isDraft()) renderNavigation(); };
$<HTMLTextAreaElement>("message-input").onkeydown = event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        sendMessage();
    }
};
$("new-chat").onclick = () => { voice.cancelAll(); saveDraft(); const key = drafts.newChat(); selectChat(key, false).catch(showError); $<HTMLTextAreaElement>("message-input").focus(); };
$("chat-search").oninput = () => { messageActions.clear(); renderNavigation(); renderConversation(); };
$("project-chip").onclick = () => $("project-popover").hidden ? openProjectPicker() : closeProjectPicker();
$("close-project-popover").onclick = closeProjectPicker;
$("open-folder").onclick = () => pickFolder("open");
$("choose-project-parent").onclick = () => pickFolder("parent");
$("remove-project").onclick = () => { if (projectTarget) projectTarget.store.update(projectTarget.key, { projectId: "" }); closeProjectPicker(); renderHeader(); renderNavigation(); };
$("enter-project-path").onclick = () => { closeProjectPicker(); $("path-error").textContent = ""; $<HTMLDialogElement>("path-dialog").showModal(); };
$("new-project").onclick = () => { closeProjectPicker(); $("create-project-error").textContent = ""; $<HTMLDialogElement>("create-project-dialog").showModal(); };
$("path-form").onsubmit = async (event) => {
    event.preventDefault();
    const target = projectTarget;
    if (!target) return;
    const button = (event.target as HTMLFormElement).querySelector<HTMLButtonElement>('button[type="submit"]')!;
    button.disabled = true;
    try {
        const project = await callAt(target.nodeId, "harness_open_project", { path: $<HTMLInputElement>("project-path").value.trim() });
        await attachProject(project, target);
        if (currentProjectTarget(target)) {
            $<HTMLDialogElement>("path-dialog").close();
            $<HTMLFormElement>("path-form").reset();
        }
    }
    catch (problem) {
        if (currentProjectTarget(target)) $("path-error").textContent = errorText(problem);
    }
    finally {
        button.disabled = false;
    }
};
$("create-project-form").onsubmit = async (event) => {
    event.preventDefault();
    const target = projectTarget;
    if (!target) return;
    const button = (event.target as HTMLFormElement).querySelector<HTMLButtonElement>('button[type="submit"]')!;
    button.disabled = true;
    const payload = { parent_path: $<HTMLInputElement>("create-project-parent").value.trim(), name: $<HTMLInputElement>("create-project-name").value.trim() };
    const operation = operationKey(`create-project:${target.key}`, target.nodeId);
    const request = requestId(operation, payload);
    try {
        const project = await callAt(target.nodeId, "harness_create_project", { ...payload, request_id: request });
        requestCompleted(operation, request);
        await attachProject(project, target);
        if (currentProjectTarget(target)) {
            $<HTMLDialogElement>("create-project-dialog").close();
            $<HTMLFormElement>("create-project-form").reset();
        }
    }
    catch (problem) {
        if (currentProjectTarget(target)) $("create-project-error").textContent = errorText(problem);
    }
    finally {
        button.disabled = false;
    }
};
$("chat-settings-button").onclick = () => chatSettings.open().catch(showError);
$("routing-chip").onclick = () => chatSettings.open().catch(showError);
$("prompt-chip").onclick = () => chatSettings.open(true).catch(showError);
$("rename-chat").onclick = () => { $<HTMLInputElement>("chat-title").value = currentChat()?.title || drafts.get().title || ""; $("rename-error").textContent = ""; $<HTMLDialogElement>("rename-dialog").showModal(); };
$("rename-form").onsubmit = async (event) => {
    event.preventDefault();
    const key = drafts.active;
    const title = $<HTMLInputElement>("chat-title").value.trim();
    const button = (event.target as HTMLFormElement).querySelector<HTMLButtonElement>('button[type="submit"]')!;
    button.disabled = true;
    try {
        if (isDraft(key))
            drafts.update(key, { title });
        else
            await call("harness_update_conversation_title", { conversation_id: key, title });
        $<HTMLDialogElement>("rename-dialog").close();
        await refresh();
    }
    catch (problem) {
        $("rename-error").textContent = errorText(problem);
    }
    finally {
        button.disabled = false;
    }
};
$("app-settings-button").onclick = () => { closeNavigation(); connections.open().catch(showError); };
$("connect-phone").onclick = () => { closeNavigation(); connections.openPairing(); };
function renderOtherWork() {
    const list = $("other-work-list");
    list.replaceChildren();
    for (const task of (snapshot.tasks || []).filter((item: Value) => !item.conversation_id))
        list.append(renderWork(task));
}
$("other-work-button").onclick = () => { $<HTMLDialogElement>("app-settings-dialog").close(); $<HTMLDialogElement>("other-work-dialog").showModal(); renderOtherWork(); };
$("guide-button").onclick = () => { closeNavigation(); $<HTMLDialogElement>("guide-dialog").showModal(); };
$("menu-button").onclick = () => { const open = $("workspace").classList.toggle("show-navigation"); $("menu-button").setAttribute("aria-expanded", String(open)); };
$("sidebar-scrim").onclick = closeNavigation;
document.querySelectorAll<HTMLButtonElement>("[data-close]").forEach(button => { button.onclick = () => $<HTMLDialogElement>(button.dataset.close!).close(); });
document.addEventListener("keydown", event => {
    if (event.key === "Escape")
        closeProjectPicker();
    const target = event.target as HTMLElement;
    if (event.key === "?" && !["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) && !document.querySelector("dialog[open]")) {
        event.preventDefault();
        $<HTMLDialogElement>("guide-dialog").showModal();
    }
});
document.addEventListener("click", event => {
    const target = event.target as Node;
    if (!$("project-popover").contains(target) && !$("project-chip").contains(target))
        closeProjectPicker();
});
const desktopReconnect = document.getElementById("desktop-reconnect");
if (desktopReconnect) desktopReconnect.onclick = async () => {
    $("unlock-error").textContent = "";
    try {
        if (window.relayDesktop) localStorage.removeItem(nativeSessionLockKey);
        nativeSessionExplicitlyLocked = false;
        nativeSessionRefreshEnabled = true;
        if (await refreshNativeSession(nativeSessionRevision)) {
            await initialiseClient();
            await start();
            return;
        }
        location.reload();
    } catch (problem) {
        $("unlock-error").textContent = errorText(problem);
    }
};
$("unlock-form").onsubmit = async (event) => {
    event.preventDefault();
    try {
        await unlock($<HTMLInputElement>("access-token").value.trim());
    }
    catch (problem) {
        $("unlock-error").textContent = errorText(problem);
    }
};
$("lock-workspace").onclick = async () => {
    voice.cancelAll();
    try {
        saveDraft();
        if (window.relayDesktop) localStorage.setItem(nativeSessionLockKey, "1");
        nativeSessionExplicitlyLocked = true;
        nativeSessionRefreshEnabled = false;
        // Delete the session after any in-flight renewal has installed its cookie.
        await nativeSessionRefresh;
        await localFetch("/api/session", { method: "DELETE" });
        showUnlock();
    }
    catch (problem) {
        showError(problem);
    }
};
async function refreshConnections() {
    const result = await localFetch("/api/oauth/requests");
    if (JSON.stringify(result.requests) === JSON.stringify(consentRequests))
        return;
    consentRequests = result.requests || [];
    const button = $("connections-button");
    button.hidden = consentRequests.length === 0;
    button.textContent = `${consentRequests.length} connection request${consentRequests.length === 1 ? "" : "s"}`;
    const container = $("connection-requests");
    container.replaceChildren();
    for (const request of consentRequests) {
        const card = node("section", "", "task-section receipt");
        card.append(node("h3", request.client_name), node("p", `Match code ${request.verification_code} to the code in your connection tab.`, "small-note"), node("p", `Callback: ${request.redirect_uri}`, "small-note"), node("p", `Access: ${(request.scopes || []).join(", ")}`, "small-note"), node("p", `Server: ${request.resource}`, "small-note"));
        const controls = node("div", "", "dialog-actions");
        for (const [decision, label] of [["deny", "Deny"], ["approve", "Approve"]]) {
            const action = node("button", label, decision === "approve" ? "primary" : "secondary");
            action.onclick = async () => {
                action.disabled = true;
                try {
                    await localFetch(`/api/oauth/requests/${encodeURIComponent(request.id)}/${decision}`, { method: "POST" });
                    $("connections-error").textContent = "";
                    await refreshConnections();
                }
                catch (error) {
                    $("connections-error").textContent = errorText(error);
                }
                finally {
                    action.disabled = false;
                }
            };
            controls.append(action);
        }
        card.append(controls);
        container.append(card);
    }
    if (!consentRequests.length)
        container.append(node("p", "No pending connection requests.", "small-note"));
}
$("connections-button").onclick = () => $<HTMLDialogElement>("connections-dialog").showModal();
async function initialiseClient() {
    const [clientResult, nodeResult] = await Promise.allSettled([localFetch("/api/client"), localFetch("/api/nodes")]);
    if (clientResult.status === "fulfilled") client = clientResult.value;
    if (nodeResult.status === "fulfilled" && Array.isArray(nodeResult.value.nodes) && nodeResult.value.nodes.length) {
        nodes = nodeResult.value.nodes.map((item: Value) => ({ ...item, id: item.id === client.node_id || item.local === true ? "local" : item.id, name: item.name || item.label || item.id }));
        if (!nodes.some(item => item.id === "local")) nodes.unshift({ id: "local", name: client.platform === "darwin" ? "This Mac" : client.name || "This node", online: true });
    }
    let saved = launchParameters.get("node") || "local";
    try { saved = launchParameters.get("node") || localStorage.getItem("relay-active-node") || "local"; } catch { /* Optional local preference. */ }
    if (nodes.some(item => item.id === saved)) selectedNode = saved;
    drafts = draftStores.get(selectedNode) || new ChatDrafts(selectedNode);
    draftStores.set(selectedNode, drafts);
    renderNodes();
    await connections.initialise(client);
}
function renderNodes() {
    const select = $<HTMLSelectElement>("node-select"); select.replaceChildren();
    for (const item of nodes) {
        const option = node("option", `${item.name || item.id}${item.online === false || item.status === "offline" ? " · offline" : ""}`);
        option.value = item.id; select.append(option);
    }
    select.value = selectedNode;
}
async function switchNode(nodeId: string) {
    if (nodeId === selectedNode) return;
    if (!nodes.some(item => item.id === nodeId)) throw new Error("That execution node is not connected here.");
    messageActions.clear(); searchMatchIndex = -1;
    voice.cancelAll();
    saveDraft();
    projectTarget = null;
    snapshotRequest++; conversationRequest++; selectionRevision++; filesRequest++;
    if (pollTimer) clearTimeout(pollTimer);
    document.querySelectorAll<HTMLDialogElement>("dialog[open]").forEach(dialog => dialog.close());
    chatSettings.dismiss();
    selectedNode = nodeId;
    try { localStorage.setItem("relay-active-node", nodeId); } catch { /* Optional preference. */ }
    drafts = draftStores.get(nodeId) || new ChatDrafts(nodeId); draftStores.set(nodeId, drafts);
    conversation = null; snapshot = { projects: [], conversations: [], tasks: [] }; cursor = 0;
    inspectedTaskId = null; dockTaskId = null; dockSignature = ""; inspectorSignature = "";
    taskDetails.clear(); taskDiffs.clear(); taskDetailRequests.clear(); taskDetailVersions.clear(); openDetails.clear(); expandedDisclosures.clear();
    renderedVersion = "";
    $<HTMLTextAreaElement>("message-input").value = drafts.get().message;
    closeNavigation(); closeProjectPicker(); renderNodes(); renderNavigation(); renderHeader(); renderWelcome(); renderLiveActivity(); resizeComposer(); banner();
    connection(false, `Connecting to ${nodeName()}…`);
    try { await refresh(); cursor = snapshot.event_cursor || 0; }
    catch (error) { showError(error); connection(false, `${nodeName()} unavailable`); }
    finally { if (!stopped) pollTimer = setTimeout(poll, 1000); }
}
$("node-select").onchange = () => switchNode($<HTMLSelectElement>("node-select").value).catch(showError);

function attachmentUrl(attachment: Value, nodeId = selectedNode) {
    return nodePath(nodeId, `/attachments/${encodeURIComponent(attachment.id)}/content`);
}
function attachmentElement(attachment: Value, removable = false) {
    const item = node("div", "", "attachment-card");
    if (String(attachment.content_type).startsWith("image/") && !embedded) {
        const image = node("img"); image.src = attachmentUrl(attachment); image.alt = attachment.name; image.loading = "lazy"; item.append(image);
    } else item.append(icon("attachment"));
    const content = node("span", "", "attachment-label");
    if (!embedded) { const link = node("a", attachment.name || "Attachment"); link.href = attachmentUrl(attachment); link.target = "_blank"; link.rel = "noopener noreferrer"; content.append(link); }
    else content.append(node("strong", attachment.name || "Attachment"));
    content.append(node("small", formatBytes(attachment.size || 0)));
    item.append(content);
    if (removable) {
        const remove = node("button", "", "icon-button"); remove.type = "button"; remove.title = `Remove ${attachment.name}`; remove.setAttribute("aria-label", remove.title); remove.append(icon("close"));
        remove.onclick = () => { drafts.update(drafts.active, { attachments: drafts.get().attachments.filter(value => value.id !== attachment.id) }); renderHeader(); renderNavigation(); };
        item.append(remove);
    }
    return item;
}
function formatBytes(bytes: number) { return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(1)} MB` : bytes >= 1024 ? `${Math.ceil(bytes / 1024)} KB` : `${bytes} bytes`; }
function renderAttachments() {
    const container = $("attachment-previews"); container.replaceChildren();
    for (const attachment of drafts.get().attachments) container.append(attachmentElement(attachment, true));
    container.hidden = !drafts.get().attachments.length;
    const count = uploading.get(operationKey(drafts.active)) || 0;
    if (count) { $("attachment-status").hidden = false; $("attachment-status").textContent = `Uploading ${count} file${count === 1 ? "" : "s"}…`; }
    else { $("attachment-status").hidden = true; $("attachment-status").textContent = ""; }
}
function fileData(file: File): Promise<string> {
    return new Promise((resolve, reject) => { const reader = new FileReader(); reader.onerror = () => reject(new Error(`Could not read ${file.name}.`)); reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || ""); reader.readAsDataURL(file); });
}
async function uploadFiles(files: File[]) {
    if (!files.length || externalChat()) return;
    const store = drafts, key = drafts.active, nodeId = selectedNode, operation = operationKey(key, nodeId);
    uploading.set(operation, (uploading.get(operation) || 0) + files.length); renderHeader();
    const problems: string[] = [];
    for (const file of files) {
        try {
            const limit = embedded ? 700 * 1024 : 20 * 1024 * 1024;
            if (file.size > limit) throw new Error(`${file.name}: the attachment limit here is ${embedded ? "700 KB in the embedded app" : "20 MB"}.`);
            const payload = { name: file.name, content_type: file.type || "application/octet-stream", data: await fileData(file) };
            const result = embedded ? await callAt(nodeId, "harness_upload_attachment", payload) : await localFetch(nodePath(nodeId, "/attachments"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }, 90000);
            if (!result.id) throw new Error(`The upload of ${file.name} was not confirmed.`);
            const attachment = { ...result, url: attachmentUrl(result, nodeId) } as Attachment;
            store.update(key, { attachments: [...store.get(key).attachments, attachment] });
        } catch (error) { problems.push(errorText(error)); }
        finally { const remaining = (uploading.get(operation) || 1) - 1; if (remaining) uploading.set(operation, remaining); else uploading.delete(operation); if (selectedNode === nodeId) { renderHeader(); renderNavigation(); } }
    }
    if (problems.length && selectedNode === nodeId) banner(problems.join(" "));
}
$("attach-file").onclick = () => $<HTMLInputElement>("attachment-input").click();
$("attachment-input").onchange = () => { const input = $<HTMLInputElement>("attachment-input"); const files = Array.from(input.files || []); input.value = ""; uploadFiles(files).catch(showError); };
$("message-input").addEventListener("paste", event => { const files = Array.from((event as ClipboardEvent).clipboardData?.files || []); if (files.length) { event.preventDefault(); uploadFiles(files).catch(showError); } });
$("message-form").addEventListener("dragover", event => { if ((event as DragEvent).dataTransfer?.types.includes("Files")) { event.preventDefault(); $("message-form").classList.add("drag-active"); } });
$("message-form").addEventListener("dragleave", () => $("message-form").classList.remove("drag-active"));
$("message-form").addEventListener("drop", event => { const files = Array.from((event as DragEvent).dataTransfer?.files || []); if (files.length) { event.preventDefault(); $("message-form").classList.remove("drag-active"); uploadFiles(files).catch(showError); } });

async function browseFiles(path = "", file = false) {
    const project = projectFor(); if (!project) return;
    const generation = ++filesRequest, nodeId = selectedNode;
    $("files-title").textContent = project.name;
    $("files-error").textContent = "";
    if (!$<HTMLDialogElement>("files-dialog").open) $<HTMLDialogElement>("files-dialog").showModal();
    try {
        const result = await callAt(nodeId, file ? "harness_project_file" : "harness_project_files", { project_id: project.id, path });
        if (generation !== filesRequest || nodeId !== selectedNode) return;
        if (file) {
            const content = node("pre", String(result.content || ""), "file-content");
            $("file-view").replaceChildren(node("h3", result.path || path), content);
            if (result.truncated) $("file-view").append(node("p", "Preview shortened. The complete file remains in the project.", "small-note"));
            return;
        }
        const crumbs = $("files-breadcrumbs"); crumbs.replaceChildren();
        const root = node("button", project.name, "quiet"); root.onclick = () => browseFiles().catch(showError); crumbs.append(root);
        const segments = String(result.path || path).split("/").filter(Boolean);
        segments.forEach((segment, index) => { const button = node("button", segment, "quiet"); button.onclick = () => browseFiles(segments.slice(0, index + 1).join("/")).catch(showError); crumbs.append(node("span", "/"), button); });
        const list = $("files-list"); list.replaceChildren();
        if (path) { const up = node("button", "..", "file-entry"); up.onclick = () => browseFiles(path.split("/").slice(0, -1).join("/")).catch(showError); list.append(up); }
        for (const entry of (result.entries || []).slice().sort((a: Value, b: Value) => Number(b.kind === "directory") - Number(a.kind === "directory") || a.name.localeCompare(b.name))) {
            const directory = ["directory", "dir"].includes(entry.kind);
            const button = node("button", "", "file-entry"); button.append(icon(directory ? "folder" : "files"), node("span", entry.name)); button.title = entry.path;
            button.onclick = () => browseFiles(entry.path, !directory).catch(showError); list.append(button);
        }
        if (!result.entries?.length) list.append(node("p", "This folder is empty.", "small-note"));
    } catch (error) { if (generation === filesRequest) $("files-error").textContent = errorText(error); }
}
$("project-files-button").onclick = () => { $("file-view").replaceChildren(node("p", "Choose a file to preview it.", "small-note")); browseFiles().catch(showError); };

async function followLaunch() {
    const conversationId = launchParameters.get("conversation"), taskId = launchParameters.get("task");
    launchParameters.delete("conversation"); launchParameters.delete("task"); launchParameters.delete("node");
    if (conversationId && snapshot.conversations.some((item: Value) => item.id === conversationId)) await selectChat(conversationId);
    if (taskId) {
        const task = snapshot.tasks.find((item: Value) => item.id === taskId);
        if (task) {
            if (task.conversation_id && task.conversation_id !== drafts.active) await selectChat(task.conversation_id);
            else if (!task.conversation_id) $<HTMLDialogElement>("other-work-dialog").showModal();
            openDetails.add(taskId); await loadTaskDetails(task);
        }
    }
}
function notifyChanges(next: Value, nodeId: string) {
    if (!window.relayDesktop) return;
    const previous = desktopSnapshots.get(nodeId);
    desktopSnapshots.set(nodeId, next);
    const attention = ["blocked", "interrupted", "waiting_for_approval"];
    const important = [...attention, "ready", "integrated", "waiting_for_quota"];
    const count = [...desktopSnapshots.values()].reduce((sum, state) => sum + (state.tasks || []).filter((task: Value) => attention.includes(task.status)).length, 0);
    window.relayDesktop.setBadge(count);
    if (!previous) return;
    const shouldNotify = (conversationId: string) => document.hidden || nodeId !== selectedNode || conversationId !== drafts.active;
    for (const task of next.tasks || []) {
        const before = (previous.tasks || []).find((item: Value) => item.id === task.id);
        if (before?.status === task.status || !important.includes(task.status) || !shouldNotify(task.conversation_id)) continue;
        const title = attention.includes(task.status) ? "Relay needs your attention" : task.status === "waiting_for_quota" ? "Relay is waiting for quota" : "Relay work completed";
        window.relayDesktop.notify({ title, body: task.pending_action?.reason || task.goal || "Open Relay for details.", tag: `relay-${task.id}-${task.status}`, conversationId: task.conversation_id, nodeId });
    }
    for (const chat of next.conversations || []) {
        const before = (previous.conversations || []).find((item: Value) => item.id === chat.id);
        const latest = chat.latest_message;
        if (!latest || latest.id === before?.latest_message?.id || latest.role !== "assistant" || latest.status !== "completed" || !shouldNotify(chat.id)) continue;
        // Task state already supplied the useful completion/approval notification.
        if ((next.tasks || []).some((task: Value) => task.conversation_id === chat.id && important.includes(task.status) && (previous.tasks || []).find((item: Value) => item.id === task.id)?.status !== task.status)) continue;
        window.relayDesktop.notify({ title: "Neon has replied", body: chat.title || "Open Relay to read the reply.", tag: `relay-chat-${chat.id}`, conversationId: chat.id, nodeId });
    }
}
function startDesktopMonitor() {
    if (!window.relayDesktop || stopped) return;
    if (desktopMonitorTimer) clearTimeout(desktopMonitorTimer);
    void monitorDesktopNodes();
}
async function monitorDesktopNodes() {
    if (!window.relayDesktop || stopped || desktopMonitoring) return;
    desktopMonitoring = true;
    try {
        await Promise.allSettled(nodes.filter(item => item.id !== selectedNode && item.enabled !== false).map(async item => {
            const next = await localFetch(nodePath(item.id, "/tools/harness_open_workspace"), { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }, 5000);
            if (!stopped) notifyChanges(next, item.id);
        }));
    } finally { desktopMonitoring = false; if (!stopped) desktopMonitorTimer = setTimeout(monitorDesktopNodes, 5000); }
}
async function openFromDeepLink(detail: { nodeId?: string; conversationId?: string; taskId?: string }) {
    try {
        if (detail.nodeId && detail.nodeId !== selectedNode) await switchNode(detail.nodeId === client.node_id ? "local" : detail.nodeId);
        if (detail.conversationId) await selectChat(detail.conversationId);
        if (detail.taskId) {
            openDetails.add(detail.taskId);
            const target = (snapshot.tasks || []).find((item: Value) => item.id === detail.taskId) || { id: detail.taskId };
            void loadTaskDetails(target).catch(showError);
            renderConversation();
        }
    } catch (error) { showError(error); }
}
window.addEventListener("relay-open-conversation", async (event: Event) => {
    await openFromDeepLink((event as CustomEvent).detail || {});
});
window.addEventListener("hashchange", async () => {
    if (!location.hash) return;
    const params = new URLSearchParams(location.hash.slice(1));
    const nodeId = params.get("node") || undefined;
    const conversationId = params.get("conversation") || undefined;
    const taskId = params.get("task") || undefined;
    if (!nodeId && !conversationId && !taskId) return;
    history.replaceState(null, "", location.pathname + location.search);
    await openFromDeepLink({ nodeId, conversationId, taskId });
});
$("pair-form").onsubmit = async event => {
    event.preventDefault();
    const button = $("pair-form").querySelector<HTMLButtonElement>('button[type="submit"]')!;
    button.disabled = true;
    button.textContent = "Connecting…";
    $("pair-error").textContent = "";
    let accepted = false;
    try {
        await localFetch("/api/pair", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code: $<HTMLInputElement>("pair-code").value.trim(), name: $<HTMLInputElement>("device-name").value.trim() }) });
        accepted = true;
        // A successful POST alone does not establish that the browser retained
        // the secure device cookie. Verify it before entering the workspace.
        await localFetch("/api/client");
        $("pair-error").textContent = ""; $<HTMLInputElement>("pair-code").value = "";
        launchParameters.delete("pair");
        if (location.search) history.replaceState(null, "", location.pathname);
        await initialiseClient(); await start();
    } catch (error) {
        $("pair-error").textContent = accepted
            ? "Relay accepted the code, but this browser could not open the session. Open the link directly in Chrome, allow cookies for this site and try a fresh code."
            : `${errorText(error)} Open the matching address shown in Connect phone, or scan a fresh QR code.`;
    } finally { button.disabled = false; button.textContent = "Connect device"; }
};
const pairParameters = new URLSearchParams(location.search);
const pairCode = $<HTMLInputElement>("pair-code");
pairCode.value = launchParameters.get("pair") || pairParameters.get("pair") || pairParameters.get("code") || "";
$("pair-target").textContent = location.host;
$("pair-instructions").textContent = pairCode.value
    ? "Your one-time code is ready. Confirm to connect this device."
    : "On your computer, open Relay → Connect phone. Scan the QR code or enter the code for this address.";
$<HTMLInputElement>("device-name").value = /iPhone|iPad/.test(navigator.userAgent) ? "My iPhone or iPad" : /Android/.test(navigator.userAgent) ? "My Android" : "My browser";
$("local-unlock").hidden = !["127.0.0.1", "localhost", "[::1]", "::1"].includes(location.hostname);

async function initialise() {
    if (embedded) {
        $("lock-workspace").hidden = true;
        host = new App({ name: "Relay", version: "1.3.0" });
        host.onhostcontextchanged = context => { applyHostLayout(context); positionProjectPicker(); };
        await host.connect();
        applyHostLayout(host.getHostContext() || {});
        $("node-picker").hidden = true;
        await start();
    }
    else {
        let token = new URLSearchParams(location.hash.slice(1)).get("token");
        if (location.hash)
            history.replaceState(null, "", location.pathname + location.search);
        if (token) {
            try {
                await unlock(token);
            }
            finally {
                token = null;
            }
        }
        else if (nativeSessionExplicitlyLocked) {
            showUnlock();
        }
        else {
            const session = await localFetch("/api/session");
            remoteConnections = session.remote_connections === true;
            await initialiseClient();
            await start();
        }
    }
}
window.addEventListener("pagehide", () => {
    voice.cancelAll();
    saveDraft();
    stopped = true;
    if (desktopMonitorTimer) clearTimeout(desktopMonitorTimer);
    if (pollTimer)
        clearTimeout(pollTimer);
});
window.addEventListener("pageshow", event => {
    if (event.persisted) {
        stopped = false;
        startDesktopMonitor();
        refresh().then(poll).catch(showError);
    }
});
function syncOnWake() {
    if (!stopped && !document.hidden) {
        void refresh().then(() => {
            if (failedPolls) {
                failedPolls = 0;
                banner();
            }
            if (!polling && !stopped) {
                if (pollTimer) clearTimeout(pollTimer);
                pollTimer = setTimeout(poll, 1000);
            }
        }).catch(() => {});
    }
}
document.addEventListener("visibilitychange", syncOnWake);
window.addEventListener("focus", syncOnWake);
window.addEventListener("online", syncOnWake);
initialise().catch(problem => {
    if (embedded) {
        $("workspace").hidden = false;
        connection(false, "Connection unavailable");
        showError(problem);
    }
    else {
        showUnlock();
        if (!errorText(problem).includes("Unlock this workspace"))
            $("unlock-error").textContent = errorText(problem);
    }
});
