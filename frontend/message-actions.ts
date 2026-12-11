type MessageRecord = { article: HTMLElement; body: HTMLElement; text: string; author: string; canQuote: boolean };

function button(text: string, action: () => void, label = text) {
    const element = document.createElement("button");
    element.type = "button";
    element.textContent = text;
    element.setAttribute("aria-label", label);
    element.title = label;
    element.addEventListener("click", action);
    return element;
}

export class MessageActions {
    private records = new WeakMap<HTMLElement, MessageRecord>();
    private menu: HTMLElement | null = null;
    private held = false;
    private feedback: HTMLElement | null = null;
    private feedbackTimer: ReturnType<typeof setTimeout> | null = null;
    private selectionFrame = 0;

    constructor(private container: HTMLElement, private quote: (text: string, author: string) => void,
                private error: (error: unknown) => void, private release: () => void) {
        container.addEventListener("contextmenu", event => {
            const record = this.recordAt(event.target);
            if (!record) return;
            event.preventDefault();
            const selected = this.selection();
            this.open(record, selected?.record === record ? selected.text : "", event.clientX, event.clientY, false);
        });
        document.addEventListener("selectionchange", () => {
            cancelAnimationFrame(this.selectionFrame);
            this.selectionFrame = requestAnimationFrame(() => {
                const selected = this.selection();
                if (selected) {
                    this.held = true;
                    // Do not replace an explicitly opened context menu.
                    if (this.menu?.dataset.mode === "context") return;
                    const rect = typeof selected.range.getBoundingClientRect === "function" ? selected.range.getBoundingClientRect() : selected.record.body.getBoundingClientRect();
                    this.open(selected.record, selected.text, rect.left, rect.bottom + 5, true);
                } else {
                    if (this.menu?.dataset.mode === "selection") this.dismiss();
                    else if (this.held && !this.menu) { this.held = false; this.release(); }
                }
            });
        });
        document.addEventListener("pointerdown", event => {
            if (this.menu && !this.menu.contains(event.target as Node)) this.dismiss();
        });
        document.addEventListener("keydown", event => {
            if (event.key === "Escape" && this.menu) {
                event.preventDefault();
                this.clear();
                this.release();
            }
        });
        container.addEventListener("scroll", () => { if (this.menu) this.dismiss(); }, { passive: true });
    }

    private recordAt(target: EventTarget | Node | null) {
        const element = target instanceof Element ? target : target instanceof Node ? target.parentElement : null;
        const article = element?.closest<HTMLElement>("article.message");
        return article && this.container.contains(article) ? this.records.get(article) : undefined;
    }

    private selection() {
        const selection = document.getSelection();
        if (!selection || selection.isCollapsed || !selection.rangeCount) return null;
        const record = this.recordAt(selection.anchorNode);
        if (!record || record !== this.recordAt(selection.focusNode) ||
            !record.body.contains(selection.anchorNode) || !record.body.contains(selection.focusNode)) return null;
        const text = selection.toString();
        return text.trim() ? { record, text, range: selection.getRangeAt(0) } : null;
    }

    holds() { return Boolean(this.menu || this.selection()); }

    clear() {
        cancelAnimationFrame(this.selectionFrame);
        this.menu?.remove();
        this.menu = null;
        if (this.selection()) document.getSelection()?.removeAllRanges();
        this.held = false;
    }

    private dismiss() {
        this.menu?.remove();
        this.menu = null;
        if (!this.selection()) {
            this.held = false;
            this.release();
        }
    }

    attach(article: HTMLElement, label: HTMLElement, body: HTMLElement, text: string, author: string, canQuote: boolean) {
        if (!text.trim()) return;
        const record = { article, body, text, author, canQuote };
        this.records.set(article, record);
        const actions = document.createElement("span");
        actions.className = "message-actions";
        const copy = button("Copy", () => this.copy(record.text), "Copy message");
        actions.append(copy);
        if (canQuote) actions.append(button("Quote", () => this.insert(record, record.text), "Quote message in reply"));
        label.append(actions);
    }

    private open(record: MessageRecord, selected: string, x: number, y: number, selectionMode: boolean) {
        this.menu?.remove();
        const menu = document.createElement("div");
        menu.className = "message-context-menu" + (selectionMode ? " selection-actions" : "");
        menu.dataset.mode = selectionMode ? "selection" : "context";
        menu.setAttribute("role", "group");
        menu.setAttribute("aria-label", selected ? "Selected text actions" : "Message actions");
        // Preserve the selected range until the chosen action consumes it.
        menu.addEventListener("pointerdown", event => event.preventDefault());
        if (selected) {
            menu.append(button("Copy selection", () => this.copy(selected)));
            if (record.canQuote) menu.append(button("Quote selection", () => this.insert(record, selected)));
        }
        if (!selectionMode) {
            menu.append(button("Copy message", () => this.copy(record.text)));
            if (record.canQuote) menu.append(button("Quote message", () => this.insert(record, record.text)));
        }
        this.menu = menu;
        document.body.append(menu);
        const rect = menu.getBoundingClientRect();
        menu.style.left = Math.max(8, Math.min(x, innerWidth - rect.width - 8)) + "px";
        menu.style.top = Math.max(8, Math.min(y, innerHeight - rect.height - 8)) + "px";
        if (!selectionMode && !selected) menu.querySelector("button")?.focus({ preventScroll: true });
    }

    private insert(record: MessageRecord, text: string) {
        this.clear();
        try { this.quote(text, record.author); this.release(); }
        catch (error) { this.error(error); }
    }

    private async copy(text: string) {
        try {
            if (window.relayDesktop?.copyText) {
                const result = await window.relayDesktop.copyText(text);
                if (!result.ok) throw new Error("Relay could not copy the text.");
            } else if (navigator.clipboard?.writeText) {
                await navigator.clipboard.writeText(text);
            } else {
                const temporary = document.createElement("textarea");
                temporary.value = text;
                temporary.style.position = "fixed";
                temporary.style.opacity = "0";
                document.body.append(temporary);
                temporary.select();
                try {
                    if (!document.execCommand?.("copy")) throw new Error("Clipboard access is unavailable. Select the text and use your device's Copy command.");
                } finally { temporary.remove(); }
            }
            this.clear();
            this.feedback?.remove();
            const feedback = document.createElement("div");
            feedback.className = "message-action-feedback";
            feedback.setAttribute("role", "status");
            feedback.textContent = "Copied to clipboard";
            document.body.append(feedback);
            this.feedback = feedback;
            if (this.feedbackTimer) clearTimeout(this.feedbackTimer);
            this.feedbackTimer = setTimeout(() => feedback.remove(), 1800);
            this.release();
        } catch (error) { this.error(error); }
    }
}
