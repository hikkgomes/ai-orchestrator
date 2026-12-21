import qrcode from "qrcode-generator";
import { providerName, modelLabel } from "./model-options";

type Value = Record<string, any>;
type Request = (path: string, init?: RequestInit, timeout?: number) => Promise<Value>;
export type DesktopBridge = {
    pickFolder?(options: { purpose: "open" | "parent"; initialPath?: string }): Promise<{ status: string; path?: string; message?: string }>;
    refreshSession?(): Promise<{ authenticated: boolean }>;
    copyText?(text: string): Promise<{ ok: boolean }>;
    voice?(request: { command: "speak" | "stopSpeech" | "startDictation" | "stopDictation" | "cancelDictation"; id: string; text?: string; language?: string }): Promise<unknown>;
    notify(options: { title: string; body: string; tag: string; conversationId?: string; nodeId?: string }): Promise<unknown> | unknown;
    requestNotifications(): Promise<unknown> | unknown;
    setBadge(count: number): Promise<unknown> | unknown;
    openExternal(url: string): Promise<unknown> | unknown;
};
declare global { interface Window { relayDesktop?: DesktopBridge } }
const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;
function el<K extends keyof HTMLElementTagNameMap>(tag: K, text = "", className = "") { const element = document.createElement(tag); element.textContent = text; element.className = className; return element; }
const toDate = (value: string | number) => new Date(typeof value === "number" && value < 1e12 ? value * 1000 : value);
const problemText = (error: unknown) => error instanceof Error ? error.message : String(error);
export const nodePath = (nodeId: string, path: string) => nodeId === "local" ? `/api${path}` : `/api/nodes/${encodeURIComponent(nodeId)}${path}`;

export class Connections {
    private generation = 0;
    private originClient: Value = {};
    private nodeClient: Value = {};
    private target = "local";
    private pairGeneration = 0;
    private expiryTimer: number | undefined;
    private subscription: PushSubscription | null = null;
    private registration: ServiceWorkerRegistration | null = null;
    constructor(private request: Request, private context: () => { nodeId: string; name: string; embedded: boolean; profiles: Value[]; nodes: Value[] }) {
        $("pair-device").onclick = () => this.openPairing(this.target);
        $("pair-host").onchange = () => this.pair();
        $("pair-refresh").onclick = () => this.pair();
        $("copy-pairing-url").onclick = () => this.copy("pairing-url", "Pairing link copied.");
        $("copy-pairing-code").onclick = () => this.copy("pairing-code", "Pairing code copied.");
        $("pairing-dialog").addEventListener("close", () => {
            this.pairGeneration++;
            this.clearPairing();
        });
        $("enable-notifications").onclick = () => this.enableNotifications();
        $("disable-notifications").onclick = () => this.disableNotifications();
        $("test-notifications").onclick = async () => {
            try {
                if (window.relayDesktop) await window.relayDesktop.notify({ title: "Relay", body: "Notifications are ready on this device.", tag: "relay-test" });
                else await this.request("/api/push/test", { method: "POST" });
                $("notification-status").textContent = "Test notification requested.";
            } catch (error) { $("notification-status").textContent = problemText(error); }
        };
    }

    async initialise(client: Value) {
        this.originClient = client;
        $("connect-phone").hidden = this.context().embedded || client.mode === "device";
        if (this.context().embedded || navigator.userAgent.includes("RelayAndroid/") || !("serviceWorker" in navigator)) return;
        try {
            this.registration = await navigator.serviceWorker.register("/service-worker.js", { scope: "/" });
            if ("PushManager" in window) {
                const subscription = await this.registration.pushManager.getSubscription();
                if (subscription) {
                    await this.request("/api/push/subscription", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ subscription: subscription.toJSON() }) });
                    this.subscription = subscription;
                }
            }
        } catch { /* Settings explains availability; chat can work without push. */ }
    }

    async open() {
        const context = this.context(), generation = ++this.generation;
        this.target = context.nodeId;
        $("settings-node-name").textContent = context.name;
        $("devices-list").replaceChildren(el("p", "Loading paired devices…", "small-note"));
        $("device-status").textContent = "";
        $<HTMLButtonElement>("pair-device").disabled = true;
        $("settings-error").textContent = "";
        $("provider-connections").replaceChildren();
        for (const profile of context.profiles) {
            const row = el("div", "", "connection-row");
            const description = el("div");
            description.append(el("strong", providerName(profile)), el("p", [modelLabel(profile, profile.model || ""), profile.catalogue_status === "ready" ? "Models available" : profile.catalogue_message || "Refresh models in Chat settings"].filter(Boolean).join(" · "), "small-note"));
            row.append(description); $("provider-connections").append(row);
        }
        if (!context.profiles.length) $("provider-connections").append(el("p", "Connection details will appear when this node is available.", "small-note"));
        $("device-settings").hidden = context.embedded;
        $("notification-settings").hidden = context.embedded || navigator.userAgent.includes("RelayAndroid/");
        $("embedded-settings-note").hidden = !context.embedded;
        $<HTMLDialogElement>("app-settings-dialog").showModal();
        if (context.embedded) return;
        this.renderNotificationStatus();
        try {
            const [client, result] = await Promise.all([this.request(nodePath(context.nodeId, "/client")), this.request(nodePath(context.nodeId, "/devices"))]);
            if (generation !== this.generation) return;
            this.nodeClient = client;
            $("settings-node-url").textContent = client.public_url || "Local connection";
            const owner = this.originClient.mode !== "device" && client.mode !== "device";
            $<HTMLButtonElement>("pair-device").disabled = !owner;
            $("pair-device-note").textContent = owner ? "Connect your phone or another browser to Relay." : "Manage paired devices from the owner app on your computer.";
            this.renderDevices(result.devices || [], generation);
        } catch (error) { if (generation === this.generation) { $("devices-list").replaceChildren(); $("settings-error").textContent = problemText(error); } }
    }

    private renderDevices(devices: Value[], generation: number) {
        const container = $("devices-list"); container.replaceChildren();
        for (const device of devices) {
            const row = el("div", "", "device-row"), detail = el("div");
            detail.append(el("strong", device.name || "Paired device"));
            const lastSeen = device.last_seen_at || device.last_seen || device.created_at || device.created;
            if (lastSeen) detail.append(el("p", `Last active ${toDate(lastSeen).toLocaleString()}`, "small-note"));
            row.append(detail);
            if (this.originClient.mode !== "device" && this.nodeClient.mode !== "device") {
                const revoke = el("button", "Revoke", "quiet danger");
                revoke.onclick = async () => {
                    revoke.disabled = true;
                    try {
                        await this.request(nodePath(this.target, `/devices/${encodeURIComponent(device.id)}`), { method: "DELETE" });
                        if (generation === this.generation) { row.remove(); $("device-status").textContent = "Device access revoked."; }
                    } catch (error) { $("device-status").textContent = problemText(error); revoke.disabled = false; }
                };
                row.append(revoke);
            }
            container.append(row);
        }
        if (!devices.length) container.append(el("p", "No paired devices yet.", "small-note"));
    }

    openPairing(preferred?: string) {
        const context = this.context();
        if (context.embedded || this.originClient.mode === "device") return;
        const select = $<HTMLSelectElement>("pair-host");
        select.replaceChildren();
        const available = context.nodes.filter(item => item.online !== false && item.status !== "offline");
        for (const item of context.nodes) {
            const option = el("option", item.name || item.id);
            option.value = item.id;
            option.disabled = !available.includes(item);
            if (option.disabled) option.textContent += " · offline";
            select.append(option);
        }
        // Pair through the available Linux host by default, rather than tying
        // phone access to the active chat or to a sleeping laptop.
        const target = available.find(item => item.id === preferred) ||
            available.find(item => item.platform === "linux" && item.public_url) ||
            available.find(item => item.id === context.nodeId) || available[0];
        select.value = target?.id || "";
        const settings = $<HTMLDialogElement>("app-settings-dialog");
        if (settings.open) settings.close();
        const dialog = $<HTMLDialogElement>("pairing-dialog");
        if (!dialog.open) dialog.showModal();
        void this.pair();
    }

    private clearPairing() {
        window.clearTimeout(this.expiryTimer);
        this.expiryTimer = undefined;
        $("pairing-result").hidden = true;
        $<HTMLImageElement>("pairing-qr").removeAttribute("src");
        $<HTMLInputElement>("pairing-url").value = "";
        $<HTMLInputElement>("pairing-code").value = "";
    }

    private async copy(id: string, message: string) {
        const field = $<HTMLInputElement>(id);
        try {
            if ((window as Value).relayDesktop?.copyText) await (window as Value).relayDesktop.copyText(field.value);
            else await navigator.clipboard.writeText(field.value);
            $("pairing-status").textContent = message;
        } catch {
            // WKWebView or a restrictive browser may not expose clipboard.write.
            field.focus();
            field.select();
            $("pairing-status").textContent = "Copy the selected text.";
        }
    }

    private async pair() {
        const generation = ++this.pairGeneration;
        const target = $<HTMLSelectElement>("pair-host").value;
        const item = this.context().nodes.find(item => item.id === target);
        const button = $<HTMLButtonElement>("pair-refresh");
        this.clearPairing();
        $("pairing-error").textContent = "";
        $("pairing-status").textContent = item ? `Creating a secure link for ${item.name || item.id}…` : "";
        button.disabled = true;
        try {
            if (!item) throw new Error("No execution host is available. Reconnect Relay and try again.");
            const result = await this.request(nodePath(target, "/devices/pairing"), { method: "POST" });
            if (generation !== this.pairGeneration) return;
            if (!result.url) throw new Error("This host has no public Relay address. Choose another host.");
            const url = new URL(result.url);
            if (url.protocol !== "https:" || url.username || url.password ||
                new URLSearchParams(url.hash.slice(1)).get("pair") !== result.code ||
                (item.public_url && url.origin !== new URL(item.public_url).origin)) {
                throw new Error("The host returned an invalid pairing link. Generate a new code.");
            }
            const expiry = toDate(result.expires_at);
            if (!Number.isFinite(expiry.getTime()) || expiry.getTime() <= Date.now()) throw new Error("This code has expired. Generate a new code.");
            const qr = qrcode(0, "M");
            qr.addData(url.href);
            qr.make();
            $<HTMLImageElement>("pairing-qr").src = qr.createDataURL(6, 24);
            $<HTMLInputElement>("pairing-code").value = result.code;
            $<HTMLInputElement>("pairing-url").value = url.href;
            $("pairing-address").textContent = url.origin;
            $("pairing-expiry").textContent = `Expires at ${expiry.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
            $("pairing-status").textContent = "Scan with your phone camera, open in Chrome and confirm.";
            $("pairing-result").hidden = false;
            this.expiryTimer = window.setTimeout(() => {
                if (generation !== this.pairGeneration) return;
                this.clearPairing();
                $("pairing-status").textContent = "This link has expired. Generate a new code.";
            }, expiry.getTime() - Date.now());
        } catch (error) {
            if (generation === this.pairGeneration) {
                $("pairing-status").textContent = "";
                $("pairing-error").textContent = problemText(error);
            }
        } finally {
            if (generation === this.pairGeneration) button.disabled = false;
        }
    }

    private renderNotificationStatus() {
        const supported = Boolean(window.relayDesktop || (this.registration && "PushManager" in window && this.originClient.push_public_key));
        $("enable-notifications").hidden = Boolean(this.subscription);
        $<HTMLButtonElement>("enable-notifications").disabled = !supported;
        $("disable-notifications").hidden = !this.subscription;
        $("test-notifications").hidden = !(this.subscription || window.relayDesktop);
        $("notification-status").textContent = this.subscription ? "Approvals and completion updates can reach this device when Relay is closed." : window.relayDesktop ? "Allow native alerts for approvals and completed work." : !supported ? "Push requires a secure connection and a supported browser. On iPhone, add Relay to your Home Screen, then open it there." : "Enable alerts for approvals and completed work, including when Relay is closed.";
    }

    private async enableNotifications() {
        const button = $<HTMLButtonElement>("enable-notifications"); button.disabled = true;
        try {
            if (window.relayDesktop) {
                const result: any = await window.relayDesktop.requestNotifications();
                $("notification-status").textContent = result === false || result === "denied" || result?.granted === false || result?.authorized === false ? "Notifications are disabled. Allow Relay in system notification settings." : result?.authorized === true ? "Notifications enabled. Send a test to check delivery." : "Notification permission requested. Send a test to check delivery.";
                return;
            }
            if (!this.registration || !this.originClient.push_public_key) throw new Error("Push is not configured for this Relay address.");
            const permission = await Notification.requestPermission();
            if (permission !== "granted") throw new Error("Notifications are disabled. Change this site's notification permission to enable them.");
            const value = this.originClient.push_public_key.replace(/-/g, "+").replace(/_/g, "/");
            const bytes = Uint8Array.from(atob(value.padEnd(Math.ceil(value.length / 4) * 4, "=")), character => character.charCodeAt(0));
            const registration = await navigator.serviceWorker.ready;
            const subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes });
            await this.request("/api/push/subscription", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ subscription: subscription.toJSON() }) });
            this.subscription = subscription;
            this.renderNotificationStatus();
        } catch (error) { $("notification-status").textContent = problemText(error); }
        finally { button.disabled = false; }
    }
    private async disableNotifications() {
        const button = $<HTMLButtonElement>("disable-notifications"); button.disabled = true;
        try {
            await this.request("/api/push/subscription", { method: "DELETE" });
            await this.subscription?.unsubscribe(); this.subscription = null;
            this.renderNotificationStatus();
        } catch (error) { $("notification-status").textContent = problemText(error); }
        finally { button.disabled = false; }
    }
}
