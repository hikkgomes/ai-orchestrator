import { fileURLToPath } from 'node:url';
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { JSDOM } from "jsdom";

const bundle = await build({
  entryPoints: [fileURLToPath(new URL("./markdown.ts", import.meta.url))],
  bundle: true, format: "iife", globalName: "HarnessMarkdown", write: false,
});

function render(role, text) {
  const dom = new JSDOM("<!doctype html><body></body>", { runScripts: "outside-only" });
  const renderer = dom.window.eval(bundle.outputFiles[0].text + "\nHarnessMarkdown;");
  const content = renderer.renderMessageContent(role, text);
  dom.window.document.body.append(content);
  return content;
}

test("assistant text displays headings, emphasis, code and tables", () => {
  const body = render("assistant", "### Result\n\n**Done** with `example.py`.\n\n| Check | Result |\n| --- | --- |\n| Tests | Passed |\n\n```py\nprint('<example>')\n```\n");
  assert.equal(body.querySelector("h3").textContent, "Result");
  assert.equal(body.querySelector("strong").textContent, "Done");
  assert.equal(body.querySelector("td").textContent, "Tests");
  assert.equal(body.querySelector("pre code").textContent.trim(), "print('<example>')");
});

test("assistant markup cannot load images, execute HTML or open active and local-file URLs", () => {
  const body = render("assistant", `[ordinary](https://example.com/docs) [local file](file:///Users/example/private.md) [active](javascript:alert(1))\n\n![image](https://example.com/track.png)\n\n<img src=x onerror=alert(1)><script>alert(1)</script><iframe src="https://example.com"></iframe><svg onload=alert(1)></svg><form><input name=x></form><a href="data:text/html,test" onclick="alert(1)" style="background:url(x)">data link</a>`);
  assert.equal(body.querySelectorAll("script,style,img,iframe,svg,math,form,input,object,embed").length, 0);
  for (const element of body.querySelectorAll("*")) {
    for (const attribute of element.attributes) assert.ok(!/^on|^style$|^src$/i.test(attribute.name));
  }
  const links = [...body.querySelectorAll("a")];
  assert.equal(links.filter(link => link.hasAttribute("href")).length, 1);
  assert.equal(links[0].href, "https://example.com/docs");
  assert.equal(links[0].target, "_blank");
  assert.equal(links[0].rel, "noopener noreferrer");
  assert.ok(body.textContent.includes("local file"));
  assert.ok(!body.textContent.includes("file:///"));
});

test("user and system messages remain escaped plain text", () => {
  const text = "### User text\n**Keep literal** <img src=x onerror=alert(1)>";
  for (const role of ["user", "system"]) {
    const body = render(role, text);
    assert.equal(body.textContent, text);
    assert.equal(body.children.length, 0);
    assert.ok(!body.classList.contains("markdown"));
  }
});
