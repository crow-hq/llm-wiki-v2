// Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later
// Small helpers shared by the page's modules.

export const $ = (s) => document.querySelector(s);
export const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
export const fmt = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(n);

export async function api(path, opts) {
  const r = await fetch(path, opts);
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(body.detail || body || r.statusText);
  return body;
}
export const post = (path, data) =>
  api(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(data) });

// A note is text from anywhere: no style, no form, no media that is fetched for the page, and no image from another site
// (it would tell that site who reads the note). A task list's checkboxes stay, switched off. Nor may a note look like or reach
// a control of the page: the page finds its buttons by data-* attributes, its elements by id and name, and styles by class,
// and none of the page's own anchors is made from a note (marked gives headings no id), so a note keeps none of them.
const UNSAFE = {
  USE_PROFILES: { html: true }, RETURN_DOM_FRAGMENT: true, ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false,
  FORBID_ATTR: ["style", "srcset", "poster", "formaction", "id", "name", "class", "for", "form", "list", "usemap", "accesskey", "tabindex",
    "contenteditable", "draggable", "popover", "popovertarget", "popovertargetaction", "role", "autofocus", "is", "slot", "inert"],
  FORBID_TAGS: ["style", "form", "button", "textarea", "select", "option", "optgroup", "datalist", "label", "fieldset", "legend", "output",
    "meter", "progress", "dialog", "map", "area", "video", "audio", "source", "picture", "track"],
};
const here = (src) => { // an image of this wiki: relative to it, or carried in the note itself
  if (/^data:image\//i.test(src)) return true;
  try { return new URL(src, location.href).origin === location.origin; } catch { return false; }
};

export function md(text) {
  const page = DOMPurify.sanitize(marked.parse(text || ""), UNSAFE);
  for (const input of page.querySelectorAll("input")) {
    if (input.type === "checkbox") input.disabled = true; else input.remove();
  }
  for (const img of page.querySelectorAll("img")) {
    if (here(img.getAttribute("src") || "")) continue;
    const alt = img.getAttribute("alt") || "", from = img.getAttribute("src") || "";
    if (/^https?:\/\//i.test(from)) { // the reader may follow it on purpose
      const a = document.createElement("a");
      a.href = from; a.target = "_blank"; a.rel = "noopener noreferrer"; a.textContent = alt || "image";
      img.replaceWith(a);
    } else img.replaceWith(document.createTextNode(alt));
  }
  const box = document.createElement("div");
  box.append(page);
  return box.innerHTML;
}
