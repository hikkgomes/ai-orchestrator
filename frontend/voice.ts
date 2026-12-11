import { renderMessageContent } from "./markdown";
import { DictationTranscript } from "./dictation";

type DictationEvent = { id: string; type: string; text?: string; error?: string };
type NativeVoice = (request: {
    command: "speak" | "stopSpeech" | "startDictation" | "stopDictation" | "cancelDictation";
    id: string;
    text?: string;
    language?: string;
}) => Promise<unknown>;
type Recognition = {
    lang: string; continuous: boolean; interimResults: boolean;
    onstart: (() => void) | null;
    onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
    onerror: ((event: { error: string }) => void) | null;
    onend: (() => void) | null;
    start(): void; stop(): void; abort(): void;
};
type SpeechWindow = Window & {
    SpeechRecognition?: new () => Recognition;
    webkitSpeechRecognition?: new () => Recognition;
};
type Recording = {
    id: string; scope: string; prefix: string; suffix: string;
    readOnly: boolean; recognition?: Recognition; timer?: number;
    stopping: boolean; transcript: DictationTranscript;
};
type Playback = { id: string; key: string; utterance?: SpeechSynthesisUtterance };
type Reply = { id?: string | number; role?: string; status?: string; content?: string };

const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;
const preferencesKey = "relay-voice-settings";
const errorText = (error: unknown) => error instanceof Error ? error.message : String(error);

function readPreferences(): { autoRead: boolean; language: string } {
    try {
        const value = JSON.parse(localStorage.getItem(preferencesKey) || "{}");
        return { autoRead: value.autoRead === true, language: typeof value.language === "string" ? value.language : "" };
    } catch { return { autoRead: false, language: "" }; }
}

function buttonIcon(button: HTMLButtonElement, name: string) {
    button.querySelector("use")?.setAttribute("href", "#icon-" + name);
}

/** Speak visible prose rather than Markdown syntax or entire code listings. */
export function spokenText(content: string): string {
    const body = renderMessageContent("assistant", content);
    for (const pre of body.querySelectorAll("pre")) pre.replaceWith(document.createTextNode("\nCode block omitted.\n"));
    for (const block of body.querySelectorAll("p,br,hr,li,h1,h2,h3,h4,h5,h6,blockquote,tr,th,td")) {
        block.append(document.createTextNode("\n"));
    }
    return (body.textContent || "").replace(/\s+/g, " ").trim();
}

/** Bound browser utterances so long replies do not stall the speech engine. */
export function speechChunks(text: string): string[] {
    const chunks: string[] = [];
    let remaining = text.trim();
    while (remaining.length > 200) {
        const prefix = remaining.slice(0, 200);
        const sentence = Math.max(prefix.lastIndexOf(". "), prefix.lastIndexOf("! "), prefix.lastIndexOf("? "));
        const space = prefix.lastIndexOf(" ");
        const end = sentence >= 60 ? sentence + 1 : space >= 60 ? space : prefix.length;
        chunks.push(remaining.slice(0, end).trim());
        remaining = remaining.slice(end).trimStart();
    }
    if (remaining) chunks.push(remaining);
    return chunks;
}

export class VoiceControls {
    private settings = readPreferences();
    private recording: Recording | null = null;
    private playback: Playback | null = null;
    private observedScope = "";
    private seen = new Set<string>();
    private blocked = false;
    private serial = 0;
    private readonly mic = $<HTMLButtonElement>("voice-mic");
    private readonly auto = $<HTMLButtonElement>("voice-auto");
    private readonly input = $<HTMLTextAreaElement>("message-input");
    private readonly language = $<HTMLSelectElement>("voice-language");
    private readonly status = $("voice-status");

    constructor(private context: () => { scope: string; embedded: boolean }, private changed: () => void) {
        this.mic.onclick = () => this.recording ? this.stopDictation() : this.startDictation();
        this.auto.onclick = () => {
            this.settings.autoRead = !this.settings.autoRead;
            this.savePreferences();
            if (this.settings.autoRead) {
                this.note("New replies in this chat will be read aloud.");
                this.play("voice-enabled", "Spoken replies enabled.");
            } else {
                this.stopPlayback();
                this.note("Automatic read-aloud is off.");
            }
            this.render();
        };
        this.language.value = this.settings.language;
        if (this.language.selectedIndex < 0) this.language.value = "";
        this.settings.language = this.language.value;
        this.language.onchange = () => {
            this.cancelAll();
            this.settings.language = this.language.value;
            this.savePreferences();
            this.render();
        };
        window.addEventListener("relay-voice", event => this.nativeEvent((event as CustomEvent<DictationEvent>).detail));
        document.addEventListener("visibilitychange", () => { if (document.hidden) this.cancelAll(); });
        this.render();
    }

    private get native(): NativeVoice | undefined { return window.relayDesktop?.voice; }
    private get recognizer() {
        const source = window as SpeechWindow;
        return source.SpeechRecognition || source.webkitSpeechRecognition;
    }
    get canSpeak() {
        return !this.context().embedded && Boolean(this.native || (window.speechSynthesis && typeof window.SpeechSynthesisUtterance === "function"));
    }
    get canDictate() {
        return !this.context().embedded && Boolean(this.native || this.recognizer);
    }
    get isRecording() { return this.recording !== null; }
    private get locale() { return this.settings.language || navigator.language || "en"; }

    private id() { return "voice-" + Date.now().toString(36) + "-" + (++this.serial); }
    private savePreferences() {
        try { localStorage.setItem(preferencesKey, JSON.stringify(this.settings)); } catch { /* Optional device preference. */ }
    }
    private note(message: string, error = false) {
        this.status.textContent = message;
        this.status.hidden = !message;
        this.status.classList.toggle("voice-error", error);
    }
    setBlocked(blocked: boolean) {
        this.blocked = blocked;
        this.render();
    }
    private render() {
        this.mic.hidden = !this.canDictate;
        this.mic.disabled = this.blocked;
        this.mic.setAttribute("aria-pressed", String(this.isRecording));
        this.mic.title = this.isRecording ? "Stop dictation" : "Dictate message";
        this.mic.setAttribute("aria-label", this.mic.title);
        buttonIcon(this.mic, this.isRecording ? "stop" : "mic");
        this.auto.hidden = !this.canSpeak;
        this.auto.disabled = this.isRecording;
        this.auto.setAttribute("aria-pressed", String(this.settings.autoRead));
        this.auto.title = this.settings.autoRead ? "Turn off automatic read-aloud" : "Read new replies aloud";
        this.auto.setAttribute("aria-label", this.auto.title);
        $("voice-settings").hidden = !this.canSpeak && !this.canDictate;
        $("voice-privacy").textContent = this.native
            ? "Uses macOS speech services. Dictation prefers on-device recognition when available."
            : "Uses browser and device speech services. Your browser may process speech online. Relay does not record or upload audio.";
        for (const button of document.querySelectorAll<HTMLButtonElement>("[data-voice-key]")) {
            const active = this.playback?.key === button.dataset.voiceKey;
            button.setAttribute("aria-pressed", String(active));
            button.title = active ? "Stop reading aloud" : "Read aloud";
            button.setAttribute("aria-label", button.title);
            buttonIcon(button, active ? "stop" : "speaker");
        }
    }

    /** Do not let a late microphone event insert into another chat or host. */
    private current(recording: Recording) {
        return this.recording === recording && recording.scope === this.context().scope;
    }
    private transcript(recording: Recording, text: string) {
        if (!this.current(recording)) return;
        const clean = recording.transcript.accept(text);
        if (!clean) return;
        const before = recording.prefix && !/\s$/.test(recording.prefix) ? " " : "";
        const after = recording.suffix && !/^[\s.,!?;:)]/.test(recording.suffix) ? " " : "";
        this.input.value = recording.prefix + before + clean + after + recording.suffix;
        const cursor = recording.prefix.length + before.length + clean.length;
        this.input.setSelectionRange(cursor, cursor);
        this.input.dispatchEvent(new Event("input", { bubbles: true }));
    }

    private startDictation() {
        if (this.blocked || this.recording || !this.canDictate) return;
        this.stopPlayback();
        const value = this.input.value;
        const start = this.input.selectionStart ?? value.length;
        const end = this.input.selectionEnd ?? start;
        const recording: Recording = {
            id: this.id(), scope: this.context().scope,
            prefix: value.slice(0, start), suffix: value.slice(end),
            readOnly: this.input.readOnly, stopping: false, transcript: new DictationTranscript()
        };
        this.recording = recording;
        this.input.readOnly = true;
        this.note(this.native ? "Requesting microphone access…" : "Requesting microphone access… Your browser may use an online speech service.");
        this.render(); this.changed();
        if (this.native) {
            void this.native({ command: "startDictation", id: recording.id, language: this.locale })
                .catch(error => this.finishDictation(recording, errorText(error)));
            return;
        }
        try {
            const Constructor = this.recognizer;
            if (!Constructor) throw new Error("Use your keyboard’s dictation feature.");
            const recognition = new Constructor();
            recording.recognition = recognition;
            recognition.lang = this.locale;
            recognition.continuous = true;
            recognition.interimResults = true;
            recognition.onstart = () => { if (this.current(recording)) this.note("Listening… Tap the microphone to stop."); };
            recognition.onresult = event => {
                const text = Array.from(event.results).map(result => (result[0]?.transcript || "").trim()).filter(Boolean).join(" ");
                this.transcript(recording, text);
            };
            recognition.onend = () => this.finishDictation(recording);
            recognition.onerror = event => {
                const message = event.error === "not-allowed" || event.error === "service-not-allowed"
                    ? "Microphone or speech access was denied. Allow it in your browser, or use keyboard dictation."
                    : event.error === "no-speech" ? "No speech detected. Try again."
                    : "Dictation is unavailable (" + event.error + "). You can use keyboard dictation instead.";
                this.finishDictation(recording, message);
            };
            recognition.start();
        } catch (error) { this.finishDictation(recording, errorText(error)); }
    }

    private stopDictation() {
        const recording = this.recording;
        if (!recording || recording.stopping) return;
        recording.stopping = true;
        this.note("Finishing dictation…");
        recording.timer = window.setTimeout(() => {
            if (this.recording === recording) this.cancelDictation("Dictation stopped. Review your message before sending.");
        }, 5000);
        try {
            if (this.native) void this.native({ command: "stopDictation", id: recording.id }).catch(error => this.finishDictation(recording, errorText(error)));
            else recording.recognition?.stop();
        } catch (error) { this.finishDictation(recording, errorText(error)); }
    }

    private finishDictation(recording: Recording, error?: string) {
        if (this.recording !== recording) return;
        window.clearTimeout(recording.timer);
        this.recording = null;
        this.input.readOnly = recording.readOnly;
        if (error) {
            try { recording.recognition?.abort(); } catch { /* Already stopped. */ }
            if (this.native) void this.native({ command: "cancelDictation", id: recording.id }).catch(() => {});
        }
        this.note(error || (recording.transcript.text ? "Dictation stopped. Your text is saved. Tap the microphone to continue, or review and send." : "No speech captured."), Boolean(error));
        this.render(); this.changed();
    }

    private cancelDictation(message?: string) {
        const recording = this.recording;
        if (!recording) return;
        this.recording = null;
        window.clearTimeout(recording.timer);
        this.input.readOnly = recording.readOnly;
        try {
            if (this.native) void this.native({ command: "cancelDictation", id: recording.id }).catch(() => {});
            else recording.recognition?.abort();
        } catch { /* Recording has already been detached. */ }
        this.note(message || "");
        this.render(); this.changed();
    }

    private nativeEvent(event: DictationEvent | undefined) {
        if (!event || !this.native) return;
        const recording = this.recording;
        if (recording && event.id === recording.id && this.current(recording)) {
            if (event.type === "dictation-ready" && !recording.stopping) this.note("Listening… Tap the microphone to stop.");
            else if (event.type === "dictation-result") this.transcript(recording, event.text || "");
            else if (event.type === "dictation-ended") this.finishDictation(recording);
            else if (event.type === "dictation-error") this.finishDictation(recording, event.error || "Dictation unavailable.");
        }
        const playing = this.playback;
        if (playing && playing.id === event.id) {
            if (event.type === "speech-ended") this.finishPlayback(playing);
            else if (event.type === "speech-error") this.finishPlayback(playing, event.error || "Read-aloud unavailable.");
        }
    }

    private finishPlayback(playing: Playback, error?: string) {
        if (this.playback !== playing) return;
        this.playback = null;
        this.note(error || "", Boolean(error));
        this.render();
    }
    private stopPlayback() {
        const playing = this.playback;
        if (!playing) return;
        this.playback = null;
        try {
            if (this.native) void this.native({ command: "stopSpeech", id: playing.id }).catch(() => {});
            else window.speechSynthesis.cancel();
        } catch { /* Stop only this page's playback. */ }
        this.note("");
        this.render();
    }
    private play(key: string, text: string) {
        if (!this.canSpeak || !text || this.isRecording) return;
        this.stopPlayback();
        const playing: Playback = { id: this.id(), key };
        this.playback = playing;
        this.note("Reading aloud…");
        this.render();
        if (this.native) {
            void this.native({ command: "speak", id: playing.id, text, language: this.locale })
                .catch(error => this.finishPlayback(playing, errorText(error)));
            return;
        }
        const chunks = speechChunks(text);
        const next = () => {
            if (this.playback !== playing) return;
            const chunk = chunks.shift();
            if (!chunk) { this.finishPlayback(playing); return; }
            try {
                const utterance = new SpeechSynthesisUtterance(chunk);
                utterance.lang = this.locale;
                const voices = window.speechSynthesis.getVoices();
                const language = this.locale.toLowerCase();
                const matching = voices.filter(voice => voice.lang.toLowerCase() === language);
                const related = voices.filter(voice => voice.lang.toLowerCase().split("-")[0] === language.split("-")[0]);
                const voice = matching.find(item => item.localService && item.default) || matching.find(item => item.localService)
                    || related.find(item => item.localService) || matching.find(item => item.default) || matching[0] || related[0];
                if (voice) utterance.voice = voice;
                playing.utterance = utterance;
                utterance.onend = next;
                utterance.onerror = event => this.finishPlayback(playing, event.error === "not-allowed"
                    ? "Tap Read aloud to allow your browser to play speech."
                    : "Could not read aloud. Check your device’s speech settings.");
                window.speechSynthesis.speak(utterance);
            } catch (error) { this.finishPlayback(playing, errorText(error)); }
        };
        next();
    }

    readButton(key: string, content: string): HTMLButtonElement | null {
        if (!this.canSpeak) return null;
        const button = document.createElement("button");
        button.className = "icon-button voice-read";
        button.type = "button";
        button.dataset.voiceKey = key;
        const active = this.playback?.key === key;
        button.title = active ? "Stop reading aloud" : "Read aloud";
        button.setAttribute("aria-label", button.title);
        button.setAttribute("aria-pressed", String(active));
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.classList.add("icon");
        svg.setAttribute("aria-hidden", "true");
        const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
        use.setAttribute("href", active ? "#icon-stop" : "#icon-speaker");
        svg.append(use); button.append(svg);
        button.onclick = () => {
            if (this.playback?.key === key) this.stopPlayback();
            else if (this.isRecording) this.note("Stop dictation before playing a reply.");
            else this.play(key, spokenText(content));
        };
        return button;
    }

    /** Baseline each opened chat; polling and navigation must not replay old replies. */
    observe(scope: string, messages: Reply[]) {
        const completed = messages.map((message, index) => ({ message, key: scope + ":message:" + (message.id ?? index) }))
            .filter(({ message }) => message.role === "assistant" && message.status === "completed" && Boolean(message.content));
        if (scope !== this.observedScope) {
            this.observedScope = scope;
            this.seen = new Set(completed.map(item => item.key));
            return;
        }
        const fresh = completed.filter(item => !this.seen.has(item.key));
        for (const item of completed) this.seen.add(item.key);
        const latest = fresh.at(-1);
        if (latest && this.settings.autoRead && !this.isRecording && !document.hidden)
            this.play(latest.key, spokenText(latest.message.content || ""));
    }

    cancelAll() {
        this.cancelDictation();
        this.stopPlayback();
        this.note("");
        this.observedScope = "";
        this.seen.clear();
    }
}
