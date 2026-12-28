import { defaultSettings, normaliseSettings, type ChatSettings } from "./chat-state";
import { ModelChoices, providerName } from "./model-options";

type Value = Record<string, any>;
type Call = (name: string, args?: Value) => Promise<Value>;
type Context = { key: string; scope?: string; projectId?: string; conversation?: Value; settings: ChatSettings; promptOverrides?: ChatSettings | null; options: Value; call?: Call };
const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;
function el<K extends keyof HTMLElementTagNameMap>(tag: K, text = "", className = "") { const element = document.createElement(tag); element.textContent = text; element.className = className; return element; }
function errorText(error: unknown) { return error instanceof Error ? error.message : String(error); }

export class ChatSettingsEditor {
    private target = "";
    private scope = "local";
    private revision = 0;
    private options: Value = {};
    private generation = 0;
    private refreshScope: Value = {};
    private prompt = false;
    private scopedCall: Call;
    private models = new ModelChoices($("chat-model-options"));

    constructor(private call: Call, private context: () => Context, private saved: (key: string, settings: ChatSettings | null, scope: string, prompt: boolean) => Promise<void> | void) {
        this.scopedCall = call;
        $("chat-settings-dialog").addEventListener("close", () => { this.generation++; });
        $("chat-settings-form").onsubmit = event => { event.preventDefault(); this.save(); };
        document.querySelectorAll<HTMLInputElement>('input[name="chat-routing-mode"]').forEach(input => { input.onchange = () => this.updateMode(); });
        $("chat-planning").onchange = () => this.updateMode();
        $("chat-review").onchange = () => this.updateMode();
        $("chat-refresh-models").onclick = () => this.refreshModels();
        $("chat-reset-models").onclick = () => {
            this.models.reset();
            $("chat-model-status").textContent = "Models reset to Auto. Save to apply.";
            $("chat-settings-error").textContent = "";
        };
        $("clear-prompt-settings").onclick = async () => {
            await this.saved(this.target, null, this.scope, true);
            this.dismiss();
        };
    }

    dismiss() { this.generation++; $<HTMLDialogElement>("chat-settings-dialog").close(); }

    async open(prompt = false) {
        const context = this.context();
        const request = ++this.generation;
        this.target = context.key;
        this.scope = context.scope || "local";
        this.scopedCall = context.call || this.call;
        this.prompt = prompt;
        this.refreshScope = context.conversation ? { conversation_id: context.key } : context.projectId ? { project_id: context.projectId } : {};
        $("chat-settings-error").textContent = "";
        $("chat-model-status").textContent = "";
        $("chat-settings-title").textContent = prompt ? "Next message" : "Chat settings";
        $("chat-settings-eyebrow").textContent = prompt ? "THIS MESSAGE ONLY" : "THIS CHAT ONLY";
        $("save-chat-settings").textContent = prompt ? "Use for next message" : "Save for this chat";
        $("clear-prompt-settings").hidden = !prompt;
        $("chat-settings-detail").textContent = prompt ? "Applied to your next message, then cleared after it is sent." : "Running work keeps the settings it started with.";
        $<HTMLDialogElement>("chat-settings-dialog").showModal();
        this.busy(true);
        $<HTMLTextAreaElement>("chat-instructions").value = "";
        $("settings-scope").textContent = "Loading settings…";
        $("chat-model-options").replaceChildren();
        $("chat-settings-form").querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>("input, textarea, select").forEach(input => { input.disabled = true; });
        try {
            const result = context.conversation && !prompt ? await this.scopedCall("harness_conversation_settings", { conversation_id: context.key }) : { settings: prompt ? context.promptOverrides || context.settings : context.settings, options: context.options, revision: 0 };
            if (request !== this.generation) return;
            this.revision = result.revision;
            this.options = result.options || {};
            const settings = normaliseSettings(result.settings || defaultSettings());
            $<HTMLTextAreaElement>("chat-instructions").value = settings.instructions;
            $("chat-settings-form").querySelector<HTMLInputElement>(`input[name="chat-routing-mode"][value="${settings.routing.mode}"]`)!.checked = true;
            $("chat-settings-form").querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>("input, textarea, select").forEach(input => { input.disabled = false; });
            $("settings-scope").textContent = prompt ? "Starts with this chat's choices. Changes apply once." : "Instructions, models and routing stay in this conversation.";
            if (result.validation_error) $("chat-settings-error").textContent = `Saved settings need updating: ${result.validation_error}`;
            renderTeam("chat", this.options.profiles || [], settings.routing.implementer, settings.routing.reviewers, this.options.required_reviewers || []);
            this.renderPlanner(settings.routing.planner);
            $<HTMLSelectElement>("chat-planning").value = settings.routing.planning;
            $<HTMLSelectElement>("chat-review").value = settings.routing.review;
            $<HTMLInputElement>("chat-independent-review").checked = settings.routing.independent_review;
            const confirmPublish = document.getElementById("chat-confirm-publish") as HTMLInputElement | null;
            if (confirmPublish) confirmPublish.checked = Boolean(settings.routing.confirm_publish);
            this.models.load(this.options, settings.providers);
            this.updateMode();
            this.busy(false);
            if ((this.options.profiles || []).some((profile: Value) => ["stale", "unavailable"].includes(profile.catalogue_status))) await this.refreshModels();
        } catch (problem) {
            if (request === this.generation) {
                $("chat-settings-form").querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>("input, textarea, select").forEach(input => { input.disabled = false; });
                this.busy(false);
                $("settings-scope").textContent = "Could not load settings.";
                $("chat-settings-error").textContent = errorText(problem);
            }
        }
    }

    private busy(value: boolean) {
        for (const id of ["save-chat-settings", "chat-refresh-models", "chat-reset-models"]) $<HTMLButtonElement>(id).disabled = value;
    }

    private renderPlanner(selected: string | null) {
        const select = $<HTMLSelectElement>("chat-planner");
        select.replaceChildren(el("option", "Auto · Neon chooses"));
        select.options[0].value = "";
        for (const profile of this.options.profiles || []) {
            if (profile.can_plan === false) continue;
            const option = el("option", providerName(profile)); option.value = profile.provider; select.append(option);
        }
        if (selected && ![...select.options].some(option => option.value === selected)) {
            const option = el("option", `${selected} · unavailable`); option.value = selected; option.disabled = true; select.append(option);
        }
        select.value = selected || "";
    }

    private updateMode() {
        const manual = document.querySelector<HTMLInputElement>('input[name="chat-routing-mode"]:checked')?.value === "manual";
        $("chat-manual-routing").hidden = !manual;
        $<HTMLSelectElement>("chat-planner").disabled = $<HTMLSelectElement>("chat-planning").value === "never";
        $<HTMLInputElement>("chat-independent-review").disabled = $<HTMLSelectElement>("chat-review").value === "none";
        $("chat-reviewers-field").hidden = $<HTMLSelectElement>("chat-review").value === "none";
    }

    private async refreshModels() {
        const generation = this.generation, call = this.scopedCall;
        if ($<HTMLButtonElement>("chat-refresh-models").disabled) return;
        this.busy(true);
        $("chat-model-status").textContent = "Checking your signed-in apps…";
        try {
            const result = await call("harness_refresh_models", this.refreshScope);
            if (generation !== this.generation) return;
            if (!result.options?.profiles) throw new Error("The model list could not be refreshed.");
            const team = readTeam("chat"), planner = $<HTMLSelectElement>("chat-planner").value;
            this.options = result.options;
            this.models.updateOptions(this.options);
            renderTeam("chat", this.options.profiles, team.implementer, team.reviewers, this.options.required_reviewers || []);
            this.renderPlanner(planner || null);
            this.updateMode();
            $("chat-settings-error").textContent = result.validation_error ? `Saved settings need updating: ${result.validation_error}` : "";
            $("chat-model-status").textContent = "Model list refreshed. Your unsaved choices are kept.";
        } catch (problem) {
            if (generation === this.generation) $("chat-model-status").textContent = `${errorText(problem)} Your current choices are kept.`;
        } finally { if (generation === this.generation) this.busy(false); }
    }

    private async save() {
        if ($<HTMLButtonElement>("save-chat-settings").disabled) return;
        const target = this.target, generation = this.generation, revision = this.revision, scope = this.scope, prompt = this.prompt, call = this.scopedCall;
        const manual = document.querySelector<HTMLInputElement>('input[name="chat-routing-mode"]:checked')!.value === "manual";
        const team = readTeam("chat");
        if (manual && !team.implementer) { $("chat-settings-error").textContent = "Choose a builder or use Auto."; return; }
        const problem = this.models.validate();
        if (problem) { $("chat-settings-error").textContent = problem; return; }
        const planning = $<HTMLSelectElement>("chat-planning").value as ChatSettings["routing"]["planning"];
        const review = $<HTMLSelectElement>("chat-review").value as ChatSettings["routing"]["review"];
        const confirmPublish = (document.getElementById("chat-confirm-publish") as HTMLInputElement | null)?.checked ?? false;
        const settings: ChatSettings = {
            instructions: $<HTMLTextAreaElement>("chat-instructions").value.trim(),
            routing: {
                mode: manual ? "manual" : "auto", implementer: manual ? team.implementer : null, reviewers: manual && review !== "none" ? team.reviewers : [],
                planning, planner: planning === "never" ? null : $<HTMLSelectElement>("chat-planner").value || null,
                review, independent_review: review !== "none" && $<HTMLInputElement>("chat-independent-review").checked,
                ...(confirmPublish ? { confirm_publish: true } : {}),
            }, providers: this.models.value(),
        };
        this.busy(true);
        $("chat-settings-error").textContent = "";
        try {
            if (!prompt && !target.startsWith("draft:")) await call("harness_update_conversation_settings", { conversation_id: target, settings, expected_revision: revision });
            await this.saved(target, settings, scope, prompt);
            if (generation === this.generation) $<HTMLDialogElement>("chat-settings-dialog").close();
        } catch (error) {
            if (generation === this.generation) $("chat-settings-error").textContent = `${errorText(error)} Your edits are still here.`;
        } finally { if (generation === this.generation) this.busy(false); }
    }
}

export function renderTeam(prefix: string, profiles: Value[], implementer?: string | null, reviewers: string[] = [], requiredReviewers: string[] = []) {
    const select = $<HTMLSelectElement>(`${prefix}-implementer`);
    select.disabled = false;
    select.replaceChildren();
    const placeholder = el("option", "Choose a provider"); placeholder.value = ""; select.append(placeholder);
    for (const profile of profiles.filter(item => item.can_implement)) { const option = el("option", providerName(profile)); option.value = profile.provider; select.append(option); }
    if (implementer && profiles.some(item => item.provider === implementer && item.can_implement)) select.value = implementer;
    const container = $(`${prefix}-reviewers`); container.replaceChildren();
    for (const profile of profiles.filter(item => item.can_review)) {
        const label = el("label", "", "provider-option"), input = el("input");
        input.type = "checkbox"; input.name = `${prefix}-reviewer`; input.value = profile.provider;
        input.checked = reviewers.includes(profile.provider) || requiredReviewers.includes(profile.provider);
        label.append(input, document.createTextNode(providerName(profile))); container.append(label);
    }
    const excludeAuthor = () => { for (const input of container.querySelectorAll<HTMLInputElement>("input")) {
        input.disabled = input.value === select.value || requiredReviewers.includes(input.value);
        if (input.value === select.value) input.checked = false; else if (requiredReviewers.includes(input.value)) input.checked = true;
    } };
    select.onchange = excludeAuthor; excludeAuthor();
}
export function readTeam(prefix: string) {
    return { implementer: $<HTMLSelectElement>(`${prefix}-implementer`).value, reviewers: [...document.querySelectorAll<HTMLInputElement>(`input[name="${prefix}-reviewer"]:checked`)].map(input => input.value) };
}
