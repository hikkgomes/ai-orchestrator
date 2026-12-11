type Word = { value: string; start: number };

function words(text: string): Word[] {
    return Array.from(text.matchAll(/\S+/gu), match => ({
        value: match[0].normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}\p{M}]/gu, ""),
        start: match.index!
    })).filter(word => word.value);
}

function commonPrefix(a: Word[], b: Word[]): number {
    let count = 0;
    while (count < a.length && count < b.length && a[count].value === b[count].value) count++;
    return count;
}

function join(a: string, b: string): string {
    return [a.trim(), b.trim()].filter(Boolean).join(" ");
}

/**
 * Speech recognition snapshots are revisable hypotheses, not a document.
 * A recogniser can start a fresh utterance after a pause without a new
 * recording or a final-result event. Never replace earlier accepted
 * utterances with the latest sentence. In ambiguous cases retain the text
 * for the user to review rather than silently deleting it.
 */
export class DictationTranscript {
    private committed = "";
    private current = "";

    get text(): string { return join(this.committed, this.current); }

    accept(snapshot: string): string {
        let next = snapshot.trim();
        if (!next) return this.text;
        if (!this.current) {
            this.current = next;
            return this.text;
        }

        // Some engines return to a whole-recording snapshot after reporting
        // only its current utterance. Don't repeat already committed text.
        if (this.committed) {
            const stable = words(this.committed), incoming = words(next);
            if (stable.length && incoming.length > stable.length && commonPrefix(stable, incoming) === stable.length) {
                next = next.slice(incoming[stable.length].start).trim();
            }
        }

        const before = words(this.current), after = words(next);
        if (!after.length) return this.text;
        if (!before.length) {
            this.current = next;
            return this.text;
        }
        const prefix = commonPrefix(before, after);

        // Cumulative hypothesis: normal extensions and punctuation updates.
        if (prefix === before.length) {
            this.current = next;
            return this.text;
        }
        // A shorter prefix might be an interim rollback or the beginning of
        // another sentence with the same opening words. Hold the longer
        // hypothesis until there is enough evidence to revise or append.
        if (prefix === after.length) return this.text;

        // Allow ordinary recogniser corrections near the end of the current
        // utterance, but never let a substantial contraction erase it.
        const tail = before.length - prefix;
        if (prefix > 0 && tail <= Math.max(2, Math.floor(before.length * 0.15)) &&
            after.length >= before.length - Math.min(2, Math.floor(before.length * 0.15))) {
            this.current = next;
            return this.text;
        }
        // Engines sometimes expand an unfinished first word into the full
        // word. Treat that as a correction, not a new utterance.
        if (before.length === 1 && after[0].value.startsWith(before[0].value)) {
            this.current = next;
            return this.text;
        }

        // A recogniser may slide its window to the tail of the preceding
        // sentence. Preserve everything before that window and update only
        // its demonstrably overlapping words.
        for (let count = Math.min(before.length, after.length); count >= 2; count--) {
            const start = before.length - count;
            if (before.slice(start).every((word, i) => word.value === after[i].value)) {
                if (count === after.length) return this.text;
                this.committed = join(this.committed, this.current.slice(0, before[start].start));
                this.current = next;
                return this.text;
            }
        }

        // No sufficient overlap: a new recognition window. Seal the old
        // text so further hypotheses cannot overwrite it.
        this.committed = join(this.committed, this.current);
        this.current = next;
        return this.text;
    }
}
