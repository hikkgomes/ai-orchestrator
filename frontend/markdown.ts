import DOMPurify from "dompurify";
import { Marked } from "marked";

const markdown = new Marked({ gfm: true, breaks: false });

export function renderMessageContent(role: string, text: string): HTMLDivElement {
  const body = document.createElement("div");
  body.className = "message-content";
  if (role !== "assistant") {
    body.textContent = text;
    return body;
  }
  body.classList.add("markdown");
  const html = markdown.parse(text, { async: false });
  const fragment = DOMPurify.sanitize(html, {
    ALLOWED_TAGS: [
      "p", "br", "strong", "em", "del", "s", "blockquote", "ul", "ol", "li",
      "h1", "h2", "h3", "h4", "h5", "h6", "hr", "pre", "code", "a",
      "table", "thead", "tbody", "tfoot", "tr", "th", "td", "sup", "sub",
    ],
    ALLOWED_ATTR: ["href", "title", "start"],
    ALLOWED_URI_REGEXP: /^(?:https?:\/\/|mailto:)/i,
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
    RETURN_DOM_FRAGMENT: true,
  });
  if (fragment) body.append(fragment);
  for (const link of body.querySelectorAll<HTMLAnchorElement>("a[href]")) {
    link.target = "_blank";
    link.rel = "noopener noreferrer";
  }
  return body;
}
