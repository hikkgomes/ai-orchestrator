export type RoutingSettings = {
    mode: "auto" | "manual";
    implementer: string | null;
    reviewers: string[];
    planning: "auto" | "always" | "never";
    planner: string | null;
    review: "auto" | "required" | "none";
    independent_review: boolean;
    confirm_publish?: boolean;
};
export type ChatSettings = {
    routing: RoutingSettings;
    instructions: string;
    providers: Record<string, { model?: string; effort?: string }>;
};
export type Attachment = { id: string; name: string; content_type: string; size: number; url: string };
export type Draft = {
    key: string;
    projectId: string;
    message: string;
    title: string;
    settings: ChatSettings;
    promptOverrides: ChatSettings | null;
    attachments: Attachment[];
    updatedAt: string;
};
export const defaultSettings = (): ChatSettings => ({
    routing: { mode: "auto", implementer: null, reviewers: [], planning: "auto", planner: null, review: "auto", independent_review: false, confirm_publish: false },
    instructions: "", providers: {},
});
export function normaliseSettings(value?: Partial<ChatSettings>): ChatSettings {
    const defaults = defaultSettings();
    return { ...defaults, ...value, routing: { ...defaults.routing, ...value?.routing }, providers: value?.providers || {} };
}
/** Local drafts are isolated by execution node. Sent conversations belong to that node. */
export class ChatDrafts {
    private items: Record<string, Draft> = {};
    readonly storageKey: string;
    active = "";
    constructor(readonly nodeId = "local") {
        this.storageKey = nodeId === "local" ? "relay-chat-drafts-v1" : `relay-chat-drafts-v2:${encodeURIComponent(nodeId)}`;
        try {
            const saved = JSON.parse(localStorage.getItem(this.storageKey) || "null");
            if (saved && typeof saved.items === "object" && saved.items) {
                for (const [key, draft] of Object.entries(saved.items)) {
                    const value = draft as Draft;
                    if (value && typeof value.message === "string" && typeof value.projectId === "string" && value.settings?.routing)
                        this.items[key] = { ...value, settings: normaliseSettings(value.settings), promptOverrides: value.promptOverrides ? normaliseSettings(value.promptOverrides) : null, attachments: Array.isArray(value.attachments) ? value.attachments : [] };
                }
                if (typeof saved.active === "string" && this.items[saved.active]) this.active = saved.active;
            }
        } catch { /* Storage can be disabled by an embedded host. */ }
        if (!this.active) this.newChat();
    }
    save() { try { localStorage.setItem(this.storageKey, JSON.stringify({ active: this.active, items: this.items })); } catch { /* The current surface still keeps its drafts. */ } }
    get(key = this.active) { return this.items[key]; }
    ensure(key: string) { return this.items[key] ||= { key, projectId: "", message: "", title: "", settings: defaultSettings(), promptOverrides: null, attachments: [], updatedAt: new Date().toISOString() }; }
    newChat() { const key = `draft:${crypto.randomUUID()}`; this.ensure(key); this.active = key; this.save(); return key; }
    select(key: string) { this.ensure(key); this.active = key; this.save(); }
    update(key: string, patch: Partial<Draft>) { Object.assign(this.ensure(key), patch, { updatedAt: new Date().toISOString() }); this.save(); }
    migrate(from: string, conversationId: string) {
        const draft = this.ensure(from);
        this.items[conversationId] = { ...draft, key: conversationId };
        delete this.items[from];
        if (this.active === from) this.active = conversationId;
        this.save();
        return this.items[conversationId];
    }
    unsentChats() { return Object.values(this.items).filter(item => item.key.startsWith("draft:") && (item.message.trim() || item.projectId || item.settings.instructions || JSON.stringify(item.settings.routing) !== JSON.stringify(defaultSettings().routing) || Object.keys(item.settings.providers).length || item.title || item.attachments.length || item.promptOverrides)); }
}
