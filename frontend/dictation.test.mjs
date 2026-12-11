import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const { outputFiles } = await build({ entryPoints: [fileURLToPath(new URL("dictation.ts", import.meta.url))], bundle: true, format: "esm", write: false });
const { DictationTranscript } = await import("data:text/javascript;base64," + Buffer.from(outputFiles[0].text).toString("base64"));

test("ordinary interim expansions and corrections do not duplicate speech", () => {
    const transcript = new DictationTranscript();
    for (const partial of ["We", "We should", "We should check", "We should check the test", "We should check the tests.", "We should check the tests."]) transcript.accept(partial);
    assert.equal(transcript.text, "We should check the tests.");
});

test("a shorter common opening cannot erase a complete previous sentence", () => {
    const transcript = new DictationTranscript();
    const first = "I think we should retain everything already spoken before the recogniser resets.";
    assert.equal(transcript.accept(first), first);
    assert.equal(transcript.accept("I think"), first);
    assert.equal(transcript.accept("I think another requirement is needed."), first + " I think another requirement is needed.");
});

test("overlapping sliding recognition windows preserve the earlier words", () => {
    const transcript = new DictationTranscript();
    transcript.accept("First preserve all the original text.");
    assert.equal(transcript.accept("the original text."), "First preserve all the original text.");
    assert.equal(transcript.accept("the original text. Then check the output."), "First preserve all the original text. Then check the output.");
    assert.equal(transcript.accept("Then check the output."), "First preserve all the original text. Then check the output.");
});

test("long dictation retains distinct utterances through multiple resets and interim revisions", () => {
    const transcript = new DictationTranscript();
    const sentences = Array.from({ length: 60 }, (_, i) =>
        `${i + 1} separate requirements must remain intact after every recogniser pause.`);
    const words = s => s.split(" ");
    for (const sentence of sentences) {
        const parts = words(sentence);
        for (let i = 1; i <= parts.length; i++) transcript.accept(parts.slice(0, i).join(" "));
    }
    assert.equal(transcript.text, sentences.join(" "));
});

test("the recogniser returning a full snapshot does not repeat committed utterances", () => {
    const transcript = new DictationTranscript();
    transcript.accept("Preserve the earlier sentence.");
    transcript.accept("Check the output.");
    assert.equal(transcript.accept("Preserve the earlier sentence. Check the output again."), "Preserve the earlier sentence. Check the output again.");
});

test("Unicode words and non-English text are retained across resets", () => {
    const transcript = new DictationTranscript();
    transcript.accept("É necessário guardar todo o texto.");
    transcript.accept("Después");
    transcript.accept("Después comprueba los resultados.");
    assert.equal(transcript.text, "É necessário guardar todo o texto. Después comprueba los resultados.");
});
