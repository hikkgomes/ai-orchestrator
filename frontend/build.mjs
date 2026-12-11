import { build } from "esbuild";
import { readFile, mkdir, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const root = new URL("./", import.meta.url);
const result = await build({
  entryPoints: [fileURLToPath(new URL("workspace.ts", root))],
  bundle: true,
  format: "esm",
  target: "es2022",
  minify: true,
  legalComments: "inline",
  write: false,
});
const script = result.outputFiles[0].text.replace(/<\/script/gi, "<\\/script");
const css = await readFile(new URL("workspace.css", root), "utf8");
const artwork = await readFile(new URL("../src/ai_orchestrator/harness/web/icon.svg", root), "utf8");
const mark = artwork.match(/<svg\b[^>]*>([\s\S]*?)<\/svg>/i)?.[1];
if (!mark) throw new Error("Relay artwork is missing.");
const shell = (await readFile(new URL("workspace.html", root), "utf8")).replace("<!-- BUNDLED_RELAY_MARK -->", () => mark);
// Callback replacements keep $&, $` and $' in dependency code literal.
const html = shell.replace("/* BUNDLED_STYLES */", () => css).replace("/* BUNDLED_SCRIPT */", () => script);
const scripts = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script\s*>/gi)];
if (scripts.length !== 1) throw new Error("The workspace must contain exactly one inline script.");
// Check the final HTML extraction, so interpolation/closing-tag errors fail the build.
execFileSync(process.execPath, ["--input-type=module", "--check"], { input: scripts[0][1] });
const destination = new URL("../src/ai_orchestrator/harness/web/", root);
await mkdir(destination, { recursive: true });
await writeFile(new URL("panel.html", destination), html);
console.log(`Built harness workspace (${Buffer.byteLength(html)} bytes).`);
