type Value = Record<string, any>;

function el<K extends keyof HTMLElementTagNameMap>(tag: K, text = "", className = "") {
    const element = document.createElement(tag); element.textContent = text; element.className = className; return element;
}

function duration(date: string) {
    const parsed = Date.parse(date);
    if (!Number.isFinite(parsed)) return "";
    const seconds = Math.max(0, Math.floor((Date.now() - parsed) / 1000));
    if (seconds < 60) return seconds + "s";
    const minutes = Math.floor(seconds / 60);
    return minutes < 60 ? minutes + "m " + String(seconds % 60).padStart(2, "0") + "s" :
        Math.floor(minutes / 60) + "h " + minutes % 60 + "m";
}

export function updateActivityTimes() {
    for (const element of document.querySelectorAll<HTMLElement>("[data-activity-since]")) {
        const elapsed = duration(element.dataset.activitySince || "");
        element.textContent = elapsed ? (element.dataset.activityPrefix || "") + elapsed + (element.dataset.activitySuffix || "") : "";
    }
}

function time(date?: string, prefix = "", suffix = "") {
    const element = el("span", "", "activity-time");
    if (date) {
        element.dataset.activitySince = date;
        element.dataset.activityPrefix = prefix;
        element.dataset.activitySuffix = suffix;
        element.textContent = prefix + duration(date) + suffix;
    }
    return element;
}

export function activityCard(call: Value | undefined, options: { title: string; startedAt?: string; model?: string; pending?: boolean }) {
    const card = el("div", "", "activity-card");
    card.setAttribute("role", "status");
    const header = el("div", "", "activity-header");
    const glyph = el("span", "", "activity-glyph");
    glyph.setAttribute("aria-hidden", "true");
    if (options.pending !== false) glyph.classList.add("running");
    header.append(glyph, el("strong", options.title), time(call?.started_at || options.startedAt));
    card.append(header);
    if (call) {
        const model = call.observed_model || call.model || options.model;
        const label = [model, call.effort].filter(Boolean).join(" · ");
        if (label) card.append(el("p", label, "activity-model"));
        card.append(el("p", call.label || "Working…", "activity-current"));
        if (call.last_visible_update?.text) {
            card.append(el("p", String(call.last_visible_update.text).slice(0, 260), "activity-update"));
        }
        const recent: Value[] = call.recent || [];
        const noisy = new Set(["Tool returned a result", "Received response output"]);
        const prior = recent.slice(0, -1);
        const filtered = prior.some(item => !noisy.has(item.label)) ? prior.filter(item => !noisy.has(item.label)) : prior;
        if (filtered.length) {
            const history = el("ul", "", "activity-history");
            for (const item of filtered) {
                history.append(el("li", item.label + (item.count > 1 ? " ×" + item.count : "")));
            }
            card.append(history);
        }
        const meta = el("div", "", "activity-meta");
        meta.append(el("span", String(call.updates || 0) + " client updates"));
        if (call.last_update_at) meta.append(time(call.last_update_at, "Last update ", " ago"));
        else meta.append(el("span", "Starting…"));
        card.append(meta);
    } else {
        if (options.model) card.append(el("p", options.model, "activity-model"));
        card.append(el("p", options.pending === false ? "Waiting for availability." : "Working…", "activity-current"));
    }
    return card;
}
