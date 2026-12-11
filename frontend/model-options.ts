import type { ChatSettings } from "./chat-state";

type Value = Record<string, any>;
type Overrides = ChatSettings["providers"];
type ModelOption = {
    id: string;
    label: string;
    description?: string;
    efforts: { value: string; label: string }[];
    default_effort?: string;
    availability: "available" | "configured" | "unavailable";
};

function el<K extends keyof HTMLElementTagNameMap>(tag: K, text = "", className = "") {
    const element = document.createElement(tag);
    element.textContent = text;
    element.className = className;
    return element;
}

export function providerName(profile: Value): string {
    return profile.provider_name || ({ agy: "Gemini", codex: "Codex", claude: "Claude", external: "Original chat" } as Record<string, string>)[profile.provider] || profile.provider;
}

export function modelLabel(profile: Value, model: string): string {
    return (profile.model_options || []).find((option: ModelOption) => option.id === model)?.label || model;
}

/** Model pins are independent of provider routing and belong to this chat. */
export class ModelChoices {
    private options: Value = {};
    private overrides: Overrides = {};

    constructor(private container: HTMLElement) {}

    load(options: Value, overrides: Overrides) {
        this.options = options;
        this.overrides = structuredClone(overrides);
        // Earlier chats could pin reasoning alone. Preserve the same model
        // explicitly rather than applying that reasoning to every Auto choice.
        for (const profile of options.profiles || []) {
            const selected = this.overrides[profile.provider];
            if (selected && !selected.model && selected.effort !== undefined)
                selected.model = profile.model;
        }
        this.render();
    }

    updateOptions(options: Value) { this.options = options; this.render(); }
    value(): Overrides { return structuredClone(this.overrides); }
    reset() { this.overrides = {}; this.render(); }

    validate(): string | null {
        for (const [provider, selected] of Object.entries(this.overrides)) {
            const profile = (this.options.profiles || []).find((item: Value) => item.provider === provider);
            const name = profile ? providerName(profile) : provider;
            const model = profile?.model_options?.find((item: ModelOption) => item.id === selected.model);
            if (!model || model.availability === "unavailable")
                return `${name}: choose an available model or Auto.`;
            if (selected.effort !== undefined && !model.efforts?.some((item: { value: string }) => item.value === selected.effort))
                return `${name}: choose a supported reasoning level for this model.`;
        }
        return null;
    }

    private render() {
        this.container.replaceChildren();
        for (const profile of this.options.profiles || [])
            this.container.append(this.renderProvider(profile));
        if (!this.options.profiles?.length)
            this.container.append(el("p", "Models are unavailable. Refresh to check your signed-in apps.", "model-notice"));
    }

    private renderProvider(profile: Value): HTMLElement {
        const provider = profile.provider as string;
        const name = providerName(profile);
        const coordinator = this.options.coordinator?.provider === provider;
        const models: ModelOption[] = profile.model_options || [];
        const selected = this.overrides[provider];
        const card = el("section", "", "model-provider");
        card.dataset.provider = provider;
        const heading = el("div", "", "model-provider-heading");
        const count = models.filter(item => item.availability === "available").length;
        const purpose = profile.catalogue_status === "stale" ? "Refresh needed" : profile.catalogue_status !== "ready" ? "Models unavailable" : coordinator ? "Your conversation" : `${count} model ${count === 1 ? "choice" : "choices"}`;
        heading.append(el("strong", name), el("span", purpose, "model-provider-purpose"));
        card.append(heading);

        const controls = el("div", "", "model-choice-fields");
        const modelField = el("label", "Model");
        const modelSelect = el("select");
        modelSelect.id = `chat-model-${provider}`;
        modelSelect.setAttribute("aria-label", `${name} model`);
        modelSelect.dataset.provider = provider;
        modelSelect.dataset.profileField = "model";
        const automatic = el("option", coordinator ? `Default · ${modelLabel(profile, profile.model)}` : "Auto · choose for each step");
        automatic.value = "";
        modelSelect.append(automatic);
        for (const model of models) {
            const suffix = model.availability === "unavailable" ? " · unavailable" : model.availability === "configured" ? " · saved configuration" : "";
            const option = el("option", model.label + suffix);
            option.value = model.id;
            option.disabled = model.availability === "unavailable";
            modelSelect.append(option);
        }
        if (selected?.model && !models.some(item => item.id === selected.model)) {
            const unavailable = el("option", `${selected.model} · unavailable`);
            unavailable.value = selected.model;
            unavailable.disabled = true;
            modelSelect.append(unavailable);
        }
        modelSelect.value = selected?.model || "";
        modelSelect.onchange = () => {
            if (modelSelect.value) {
                this.overrides[provider] = { model: modelSelect.value };
                // Some clients encode reasoning in the model ID. An explicit
                // empty effort keeps the configured effort from overriding it.
                if (models.find(item => item.id === modelSelect.value)?.efforts?.some(item => item.value === ""))
                    this.overrides[provider].effort = "";
            }
            else
                delete this.overrides[provider];
            this.render();
            document.getElementById(`chat-model-${provider}`)?.focus();
        };
        modelField.append(modelSelect);
        controls.append(modelField);

        const selectedModel = models.find(item => item.id === (selected?.model || (coordinator ? profile.model : "")));
        const efforts = selectedModel?.efforts || [];
        const effortField = el("label", "Reasoning");
        const effortSelect = el("select");
        effortSelect.id = `chat-effort-${provider}`;
        effortSelect.setAttribute("aria-label", `${name} reasoning`);
        effortSelect.dataset.provider = provider;
        effortSelect.dataset.profileField = "effort";
        const defaultEffort = efforts.find(item => item.value === selectedModel?.default_effort)?.label;
        const defaultLabel = !selected?.model ? coordinator ? "Default" : "Chosen with model" : efforts.some(item => item.value === "") ? efforts.find(item => item.value === "")!.label : efforts.length ? `Default${defaultEffort ? ` · ${defaultEffort}` : ""}` : "Included in model";
        const effortDefault = el("option", defaultLabel);
        effortDefault.value = "";
        effortSelect.append(effortDefault);
        for (const effort of efforts.filter(item => item.value)) {
            const option = el("option", effort.label || effort.value);
            option.value = effort.value;
            effortSelect.append(option);
        }
        if (selected?.effort !== undefined && !efforts.some(item => item.value === selected.effort)) {
            const invalid = el("option", `${selected.effort} · unavailable`);
            invalid.value = selected.effort;
            invalid.disabled = true;
            effortSelect.append(invalid);
        }
        effortSelect.value = selected?.effort ?? "";
        effortSelect.disabled = !selected?.model || !efforts.some(item => item.value);
        effortSelect.onchange = () => {
            const current = this.overrides[provider];
            if (!current?.model)
                return;
            if (effortSelect.value || efforts.some(item => item.value === ""))
                current.effort = effortSelect.value;
            else
                delete current.effort;
        };
        effortField.append(effortSelect);
        controls.append(effortField);
        card.append(controls);

        const invalid = selected?.model && (!selectedModel || selectedModel.availability === "unavailable");
        const invalidEffort = selected?.effort !== undefined && !efforts.some(item => item.value === selected.effort);
        const message = invalid ? "The saved model is unavailable. Choose another model or Auto; your saved choice has not been replaced." : invalidEffort ? "The saved reasoning level is unavailable for this model. Choose one of its listed levels." : profile.catalogue_message;
        if (message)
            card.append(el("p", message, "model-notice"));
        if (profile.catalogue_source || profile.catalogue_checked_at)
            heading.title = [profile.catalogue_source, profile.catalogue_checked_at ? `Checked ${profile.catalogue_checked_at}` : ""].filter(Boolean).join(" · ");
        return card;
    }
}
