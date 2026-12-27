// Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later
// The page: sidebar tree, notes, questions, filing by drop/pick/paste, and routing.

import { $, api, esc, fmt, md, post } from "./util.js";
import { leaveGraph, refreshGraph, showGraph } from "./graph.js";
import { showAreas } from "./areas.js";
import { showMemory } from "./memory.js";
import { enqueue, startQueue } from "./queue.js";
import { loadSettings, showSettings } from "./settings.js";
import { answerBlock, endCard, leaveVoyage, loadVoyage, recordedFor, replayCard, showVoyage, voyageSeen, wireAnswers } from "./voyage.js";
import { deepField, loadD3 } from "./deepfield.js";

const open = new Set(JSON.parse(localStorage.getItem("okf-open") || "[]"));
let tree = null, current = "", noModel = false, missing = [], settingsView = null; // noModel: a key is missing (said in `missing`), so the wiki can be read but not asked
let voyage; // the voyage the wiki carries (`voyage.js`): undefined until looked for, null when it has none
const findVoyage = async () => (voyage === undefined ? (voyage = await loadVoyage(tree.notes).catch(() => null)) : voyage);


// -- sidebar -----------------------------------------------------------------
async function loadTree() {
  tree = await api("/tree");
  $("#tree").replaceChildren(renderFolder(tree, true));
  highlight();
}
function renderFolder(f, isRoot) {
  const box = document.createElement("div");
  const kids = document.createElement("div");
  kids.className = "kids";
  for (const sub of f.subfolders) kids.append(renderFolder(sub, false));
  for (const n of f.notes) {
    const b = document.createElement("button");
    b.className = "note-link"; b.textContent = n.title; b.title = n.summary; b.dataset.path = n.path;
    if (n.state) { b.dataset.state = n.state; b.title = `${n.state}. ${n.summary}`; } // changed by a later document (`agents.arcs`)
    b.onclick = () => (location.hash = "#/note/" + n.path);
    kids.append(withButtons(b, [[`Delete the note ${n.title}`, "trash", () => deleteNote(n)]]));
  }
  if (isRoot) {
    if (!f.subfolders.length && !f.notes.length) kids.innerHTML = '<div class="empty">Empty — drop a file to start.</div>';
    kids.style.display = "block"; kids.style.border = "0"; kids.style.marginLeft = "0";
    return kids;
  }
  box.className = "folder" + (open.has(f.path) ? " open" : "");
  const row = document.createElement("button");
  row.className = "row";
  row.innerHTML = `<span class="tri">▶</span><span></span><span class="count">${countNotes(f)}</span>`;
  row.children[1].textContent = f.path.split("/").pop();
  row.onclick = () => {
    box.classList.toggle("open");
    box.classList.contains("open") ? open.add(f.path) : open.delete(f.path);
    localStorage.setItem("okf-open", JSON.stringify([...open]));
  };
  box.append(withButtons(row, [[`New folder in ${f.path}`, "plus", () => newFolder(f.path)], [`Edit the description of ${f.path}`, "edit", () => describeFolder(f)], [`Delete the folder ${f.path}`, "trash", () => deleteFolder(f)]]));
  if (f.description) { const d = document.createElement("div"); d.className = "desc"; d.textContent = f.description; box.append(d); }
  box.append(kids);
  return box;
}
function withButtons(el, buttons) { // a sidebar row with its buttons ([label, icon, onClick]), shown on hover
  const line = document.createElement("div"), acts = document.createElement("span");
  line.className = "line"; acts.className = "acts";
  for (const [label, icon, onClick] of buttons) {
    const b = document.createElement("button");
    b.className = icon; b.title = label; b.setAttribute("aria-label", label); b.innerHTML = ICONS[icon]; b.onclick = onClick;
    acts.append(b);
  }
  line.append(el, acts);
  return line;
}
const findFolder = (f, path) => f.path === path ? f : f.subfolders.map((s) => findFolder(s, path)).find(Boolean);
const countNotes = (f) => f.notes.length + f.subfolders.reduce((s, x) => s + countNotes(x), 0);
const countFolders = (f) => f.subfolders.length + f.subfolders.reduce((s, x) => s + countFolders(x), 0);
function highlight() {
  document.querySelectorAll(".note-link").forEach((b) => b.classList.toggle("active", b.dataset.path === current));
}
function reveal(path) { // open every folder above a note
  const parts = path.split("/").slice(0, -1);
  parts.forEach((_, i) => open.add("/" + parts.slice(0, i + 1).join("/")));
  localStorage.setItem("okf-open", JSON.stringify([...open]));
}

async function loadUsage() {
  const u = await api("/usage");
  const total = Math.max(u.llm.total_tokens, u.classifier.total_tokens, 1);
  for (const [k, l] of [["llm", u.llm], ["clf", u.classifier]]) {
    $("#bar-" + k).style.width = (100 * l.total_tokens / total) + "%";
    $("#num-" + k).innerHTML = `<em>${fmt(l.total_tokens)}</em> · ${l.calls} calls · ${fmt(l.input_tokens)} in / ${fmt(l.output_tokens)} out`;
  }
}

// -- views -------------------------------------------------------------------
function show(html, wide = false) { $("#view").className = wide ? "wide" : ""; $("#view").innerHTML = `<article>${html}</article>`; $("#view").scrollTop = 0; }

const ICONS = {
  folder: '<svg viewBox="0 0 24 24" fill="none" stroke="#f5a524" stroke-width="1.6"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
  note: '<svg viewBox="0 0 24 24" fill="none" stroke="#ff4d2e" stroke-width="1.6"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h6"/></svg>',
  search: '<svg viewBox="0 0 24 24" fill="none" stroke="#7aa2ff" stroke-width="1.6"><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/></svg>',
  trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/></svg>',
  edit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16z"/><path d="M13.5 6.5l4 4"/></svg>',
  plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M12 10v6M9 13h6"/></svg>',
};

function home() {
  current = ""; highlight();
  const notes = countNotes(tree), folders = countFolders(tree);
  const title = notes ? `${notes} note${notes === 1 ? "" : "s"},<br><em>all in their place.</em>` : `An empty wiki,<br><em>ready to grow.</em>`;
  const nudge = noModel ? `<div class="notice">You can browse the notes and the brain. To ask questions and add notes: ${esc(missing.join(" ")) || "choose a model"} <a href="#/settings">Open the settings</a>.</div>` : "";
  show(`${nudge}<div class="hero">
      <div class="words">
        <div class="crumbs">YOUR WIKI</div>
        <h2>${title}</h2>
        <p>Drop documents anywhere on this page: the librarian reads each one, picks its folder (or makes a new one), merges it with what the wiki already knows and links related notes.</p>
        <div class="actions"><button class="btn" type="button" data-new-note>+ Write a note</button><label class="btn ghost" for="files">↑ Add files</label><a class="btn ghost" href="#/graph">Open the brain</a>${notes || folders ? '<button class="btn danger" type="button" data-empty>Empty the wiki</button>' : ""}</div>
      </div>
      <div class="art" role="img" aria-label="A crow at night, the mascot of CROW"></div>
    </div>
    <div class="cards">
      <div class="card">${ICONS.folder}<div><b>${folders} folder${folders === 1 ? "" : "s"}</b><span>New ones appear when nothing fits, or make your own with + Folder in the sidebar.</span></div></div>
      <div class="card">${ICONS.note}<div><b>Notes and files</b><span>Write a note with + Note, or drop text, Markdown, HTML, PDF, Word, PowerPoint, Excel or OpenDocument files: a spreadsheet gives a note per sheet. PDFs need a text layer.</span></div></div>
      <div class="card">${ICONS.search}<div><b>Ask anything</b><span>Answers cite the notes they come from: click one to read it.</span></div></div>
    </div>`, true);
  findVoyage().then((v) => { // a wiki that carries a voyage offers it again
    const hero = $("#view .hero");
    if (v && hero && !current) hero.before(replayCard(v));
  });
}

const ARC_VERB = { // the update arcs of a note: how a later document changed it (`by`), how this one changes an earlier one (`of`)
  amends: { by: "Amended by", of: "Amends" }, replaces: { by: "Replaced by", of: "Replaces" }, withdraws: { by: "Withdrawn by", of: "Withdraws" } };

async function showNote(path) {
  current = path; reveal(path); await loadTree();
  show(`<span class="spin"></span>`);
  try {
    const { html, n } = await noteView(path);
    show(html);
    wireLinks($("#body"), n.path);
  } catch (e) { show(`<p class="lead">${esc(e.message)}</p>`); }
}

// A note read beside the voyage's brain: the same page, without its buttons, and a way to open it as a page.
async function peekNote(path, el) {
  const { html, n } = await noteView(path, { actions: false });
  el.innerHTML = html + `<p class="actions"><a class="btn ghost small" href="#/note/${esc(n.path)}">Open as a page →</a></p>`;
  wireLinks(el.querySelector(".md"), n.path);
}

async function noteView(path, { actions = true } = {}) {
  {
    const n = await api("/note?path=" + encodeURIComponent(path));
    const fm = n.frontmatter, gen = fm.generated || {};
    const sources = (fm.sources || []).map((s) =>
      `<div>[${esc(s.id)}] <a href="#/note/${esc(String(s.resource || "").replace(/^\//, ""))}">${esc(s.title || s.resource)}</a></div>`).join("");
    const archived = fm.status === "archived";
    const link = (path, text) => `<a href="#/note/${esc(String(path).replace(/^\//, ""))}">${esc(text)}</a>`;
    const versions = [ // a note revised in place points to its archived versions, an archived one to the current note
      archived && fm.archived_from ? `<div>Current version: ${link(fm.archived_from, fm.archived_from)}</div>` : "",
      fm.previous_version ? `<div>Previous version: ${link(fm.previous_version, fm.previous_version)}</div>` : ""].join("");
    const arcs = (key) => (Array.isArray(fm[key]) ? fm[key] : []).filter((e) => e && e.note && ARC_VERB[e.type]); // update arcs (`agents.arcs`)
    const arcItem = (e, verb, button) => `<li>${e.of ? `Its earlier source ${link(e.of, e.of_title || e.of)}: ` : ""}<b>${verb}</b> ${e.of ? esc(e.title || "a later source") : link(e.note, e.title || e.note)}${
      e.on ? `<span class="on">${esc(e.on)}</span>` : ""}${button && actions ? ` <button class="btn ghost small" type="button" data-arc="${esc(e.note)}" data-of="${esc(e.of || "")}" data-said="${esc(`${verb.toLowerCase()} "${e.title || e.note}"`)}">${button}</button>` : ""}</li>`;
    const later = arcs("changed_by"), earlier = arcs("changes");
    const off = (Array.isArray(fm.changed_by) ? fm.changed_by : []).filter((e) => e && e.note && e.type === "removed" && ARC_VERB[e.was]); // taken off by a person (`Wiki.set_arc`)
    const state = { superseded: "Superseded", "partly superseded": "Partly superseded" }[n.state] || "Amended", gone = state !== "Amended";
    const arcsHtml = (later.length ? `<div class="arcs ${gone ? "superseded" : "amended"}" role="note" aria-label="${state}">
        <div class="state">${state}</div><ul>${later.map((e) => arcItem(e, ARC_VERB[e.type].by, "Not so")).join("")}</ul></div>` : "")
      + (off.length ? `<ul class="arcs-from">${off.map((e) => arcItem(e, "Not " + ARC_VERB[e.was].by.toLowerCase(), "Put back")).join("")}</ul>` : "")
      + (earlier.length ? `<ul class="arcs-from">${earlier.map((e) => arcItem(e, ARC_VERB[e.type].of)).join("")}</ul>` : "");
    const kind = fm.type === "Source" ? "raw source · " : archived ? "archived version · " : "";
    return { n, html: `<div class="crumbs">${kind}/${esc(n.path)}</div>
      <h2 class="title">${esc(n.title)}</h2>
      ${n.summary ? `<p class="lead">${esc(n.summary)}</p>` : ""}
      ${arcsHtml}
      <div class="meta">${n.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}
        ${gen.at ? `<span>updated ${esc(String(gen.at).slice(0, 10))}</span>` : ""}
        ${gen.by ? `<span>by ${esc(gen.by)}</span>` : ""}
        ${fm.resource ? `<span>from ${/^https?:\/\//i.test(fm.resource) ? `<a href="${esc(fm.resource)}" target="_blank" rel="noopener">${esc(fm.resource)}</a>` : esc(fm.resource)}</span>` : ""}</div>
      <div class="md" id="body">${md(n.body)}</div>
      ${sources ? `<div class="sources"><div class="label" style="padding:0">Sources</div>${sources}</div>` : ""}
      ${versions ? `<div class="sources"><div class="label" style="padding:0">Versions</div>${versions}</div>` : ""}
      ${kind || !actions ? "" : '<div class="note-actions"><button class="btn ghost small" type="button" data-move-note>Move</button> <button class="btn danger small" type="button" data-delete-note>Delete note</button></div>'}` };
  }
}

function wireLinks(el, notePath) { // relative .md links open inside the UI
  const dir = notePath.split("/").slice(0, -1);
  el.querySelectorAll("a[href]").forEach((a) => {
    const href = a.getAttribute("href");
    if (/^[a-z]+:/i.test(href)) { a.target = "_blank"; a.rel = "noopener"; return; }
    if (!href.endsWith(".md")) return;
    const parts = href.startsWith("/") ? [] : [...dir];
    for (const p of href.replace(/^\//, "").split("/")) p === ".." ? parts.pop() : p !== "." && parts.push(p);
    a.href = "#/note/" + parts.join("/");
  });
}

// A question: first what needs no model, at once (the notes a search finds, lit in the brain), then the model's answer with the time
// it took. The steps say what the researcher does; a recorded answer to the same question, if the wiki's voyage has one, is shown
// meanwhile and labelled as such.
let asking = null; // {field, timer, ticket}
function leaveAsk() { if (!asking) return; clearInterval(asking.timer); asking.field?.destroy(); asking = null; }
async function ask(question) {
  current = ""; highlight();
  history.pushState(null, "", "#/ask"); // leaving the note, so clicking it again reopens it
  leaveGraph(); leaveVoyage(); leaveAsk();
  const ticket = {}; asking = { ticket };
  const view = $("#view");
  view.className = "df-stage asking";
  view.innerHTML = `<div class="vy-ui"><section class="df-plate vy-panel vy-live" aria-labelledby="ask-q">
      <div class="df-eyebrow">Question</div><h2 id="ask-q" class="question" tabindex="-1">${esc(question)}</h2>
      <ol class="vy-steps" aria-live="polite"><li class="run" id="st-search"><b></b><span>Searching the notes <em>no model</em></span></li></ol>
      <div class="vy-found" id="found"></div><div id="answer-box"></div></section></div>`;
  const ui = view.querySelector(".vy-ui"), steps = $("#st-search").parentElement;
  const t0 = performance.now();
  let hits = [];
  try { hits = (await api(`/search?q=${encodeURIComponent(question)}&k=8`)).hits || []; } catch { /* the answer below still runs */ }
  const ms = Math.max(1, Math.round(performance.now() - t0));
  if (asking?.ticket !== ticket) return;
  const ids = hits.map((h) => h.path);
  $("#st-search").outerHTML = `<li class="ok"><b>✓</b><span>Found ${ids.length} note${ids.length === 1 ? "" : "s"} by search <em>no model · ${ms} ms</em></span></li>`;
  $("#found").innerHTML = hits.map((h, i) => `<a href="#/note/${esc(h.path)}"${h.status ? ` title="${esc(h.status)}"` : ""}><i>${i + 1}</i><span>${esc(h.title)}</span>${
    h.status ? `<em>${esc(h.status.split(":")[0])}</em>` : ""}</a>`).join("");
  try { // the brain, with the notes found lit and numbered in the search's order
    await loadD3();
    if (asking?.ticket !== ticket) return;
    const field = asking.field = deepField(view, { label: "The brain, with the notes the search found", onOpen: (id) => (location.hash = "#/note/" + id) });
    field.setGraph(await api("/graph"));
    const left = ui.querySelector(".vy-panel").getBoundingClientRect().right - view.getBoundingClientRect().left;
    field.set({ highlight: ids, rings: ids, arcFocus: ids, arcLabels: true, dust: 1.2 });
    field.go(ids.length ? ids : null, { box: { x: left + 30, y: 30, w: field.width - left - 60, h: field.height - 60 }, pad: 90, maxK: 2.4, ms: 900 });
  } catch { /* no brain: the steps and the answer still come */ }
  if (asking?.ticket !== ticket) return;
  const recorded = recordedFor(await findVoyage(), question);
  if (noModel) {
    steps.insertAdjacentHTML("beforeend", `<li class="stop"><b>!</b><span>Writing an answer needs a model <em>${esc(missing.join(" ")) || "none is set"}</em></span></li>`);
    $("#answer-box").innerHTML = (recorded ? `<div class="vy-row"><b>RECORDED</b><div>${answerBlock(recorded, voyage?.recorded, asking.field?.graph)}</div></div>` : "")
      + `<p class="vy-intro">The notes above are what a search finds with no model. <a href="#/settings">Connect a model</a> to have it read them and answer${voyage?.connect ? `, or see <a href="#/voyage/connect">where it can run</a>` : ""}.</p>`;
    wireAnswers($("#answer-box"));
    return;
  }
  const mode = $("#models .mode")?.textContent;
  steps.insertAdjacentHTML("beforeend", `<li class="run" id="st-answer"><b></b><span>${mode === "crow" ? "CROW picks the notes to read from those found (its classifier orders them), adds the later notes their update arcs point to and the matching passages of the original documents" : "The model picks the notes to read, adds the later notes their update arcs point to and the matching passages of the original documents"}; your model writes the answer <em id="elapsed">0:00 · the time depends on the model and the computer</em></span></li>`);
  if (recorded) $("#answer-box").innerHTML = `<div class="vy-row"><b>MEANWHILE</b><div>${answerBlock(recorded, (voyage?.recorded || "Recorded answer") + " · shown until the live answer arrives", asking.field?.graph)}</div></div>`;
  wireAnswers($("#answer-box"));
  const started = performance.now(), clock = () => { const s = Math.floor((performance.now() - started) / 1000); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  asking.timer = setInterval(() => { const e = $("#elapsed"); if (e) e.textContent = `${clock()} · the time depends on the model and the computer`; }, 1000);
  try {
    const a = await post("/ask", { question });
    if (asking?.ticket !== ticket) return;
    clearInterval(asking.timer);
    const secs = ((performance.now() - started) / 1000).toFixed(1);
    const label = (p) => { const s = ((a.titles || {})[p] || p.split("/").pop().replace(/\.md$/, "")).replace(/[\[\]]/g, ""); return s.length > 32 ? s.slice(0, 31) + "…" : s; };
    const text = a.text.replace(/\[([^\[\]]+)\]/g, (m, inside) => {
      const paths = inside.trim().split(/\s*[;,]\s*/); // "[a/x.md; b/y.md]": one link each
      return paths.every((p) => /^[^\s\[\];,]+\.md$/.test(p)) ? paths.map((p) => `[${label(p)}](#/note/${p} "${p}")`).join(" ") : m;
    });
    const u = a.usage;
    $("#st-answer").outerHTML = `<li class="ok"><b>✓</b><span>Answered in ${secs} s <em>read ${a.notes.length} note${a.notes.length === 1 ? "" : "s"}</em></span></li>`;
    $("#found").hidden = true;
    $("#answer-box").innerHTML = `<div class="md" id="answer">${md(text)}</div>
      <div class="read">${a.notes.length ? "read: " + a.notes.map((p) => `<a href="#/note/${esc(p)}">${esc(p)}</a>`).join(" · ") : "no notes read"}<br>
      <span style="color:var(--llm)">llm ${u.llm.calls} calls · ${fmt(u.llm.total_tokens)} tokens</span> ·
      <span style="color:var(--clf)">classifier ${u.classifier.calls} calls · ${fmt(u.classifier.total_tokens)} tokens</span></div>`;
    $("#answer").querySelectorAll('a[href^="#/note/"]').forEach((x) => x.classList.add("cite"));
    asking.field?.set({ highlight: a.notes, rings: a.notes, arcFocus: a.notes, arcLabels: true, dust: 1.2 });
  } catch (e) {
    if (asking?.ticket !== ticket) return;
    clearInterval(asking.timer);
    $("#st-answer").outerHTML = `<li class="stop"><b>!</b><span>${esc(e.message)}</span></li>`;
  }
  loadUsage();
}

async function route() {
  const h = decodeURIComponent(location.hash);
  if (h !== "#/graph" && h !== "#/explore") leaveGraph();
  if (!h.startsWith("#/voyage")) leaveVoyage();
  if (h !== "#/ask") leaveAsk();
  const brainActions = {
    deleteFolder: async (path) => { await loadTree(); const f = findFolder(tree, path); if (f) deleteFolder(f); },
    emptyWiki: async () => { await loadTree(); emptyWiki(); }, // counts as they are now
    newFolder,
  };
  if (h.startsWith("#/note/")) showNote(h.slice(7));
  else if (h === "#/graph") { current = ""; highlight(); showGraph(() => loadTree().then(loadUsage), brainActions); }
  else if (h === "#/explore") { // free exploration after a voyage: the Brain with the changes lit, and what to do next
    current = ""; highlight();
    const v = await findVoyage();
    showGraph(() => loadTree().then(loadUsage), { ...brainActions, lens: "changes", extra: v ? endCard(v, { files: () => $("#files").click() }) : null });
  }
  else if (h.startsWith("#/voyage")) {
    current = ""; highlight();
    const v = await findVoyage();
    if (!v) { location.hash = ""; return; }
    showVoyage(v, h.slice("#/voyage/".length), { noModel, settings: settingsView, peek: peekNote });
  }
  else if (h.startsWith("#/settings")) { current = ""; highlight(); showSettings(saved, "", Object.fromEntries(new URLSearchParams(h.split("?")[1] || ""))); }
  else if (h === "#/memory") { current = ""; highlight(); showMemory(saved); }
  else if (h === "#/areas") { current = ""; highlight(); showAreas(async () => { await loadTree(); refreshGraph(); }); }
  else if (h !== "#/ask") {
    if (!h && !voyageSeen() && await findVoyage()) { history.replaceState(null, "", "#/voyage"); route(); return; } // the first visit opens the voyage
    home();
  }
}

// -- filing: drop, pick, paste ------------------------------------------------
startQueue(async () => { await loadTree(); loadUsage(); refreshGraph(); if (!location.hash) home(); });
const upload = (file) => enqueue(file.name, { file });

let depth = 0;
addEventListener("dragenter", (e) => { if (e.dataTransfer.types.includes("Files")) { depth++; $("#overlay").classList.add("on"); } });
addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; $("#overlay").classList.remove("on"); } });
addEventListener("dragover", (e) => e.preventDefault());
addEventListener("drop", (e) => {
  e.preventDefault(); depth = 0; $("#overlay").classList.remove("on");
  [...e.dataTransfer.files].forEach(upload);
});
$("#pick").onclick = () => $("#files").click();
$("#files").onchange = (e) => { [...e.target.files].forEach(upload); e.target.value = ""; };
function newNote() {
  $("#dlg").returnValue = ""; // Escape keeps the last value: never file twice
  $("#dlg").showModal();
  $("#txt").focus();
}
$("#add").onclick = newNote;
$("#view").addEventListener("click", (e) => {
  if (e.target.closest("[data-new-note]")) newNote();
  else if (e.target.closest("[data-empty]")) emptyWiki();
  else if (e.target.closest("[data-move-note]")) moveNote({ path: current, title: $("h2.title")?.textContent || current });
  else if (e.target.closest("[data-arc]")) setArc(e.target.closest("[data-arc]"));
  else if (e.target.closest("[data-delete-note]")) deleteNote({ path: current, title: $("h2.title")?.textContent || current });
});

// -- folders made by hand: a name and the line the librarian routes by, both required --
function newFolder(parent) { // parent: "/" or "/finance"
  $("#folderdlg").dataset.parent = parent;
  $("#folder-where").textContent = parent === "/" ? "at the top level" : `in ${parent}`;
  $("#folder-name").value = $("#folder-desc").value = ""; $("#folder-error").hidden = true;
  $("#folderdlg").showModal(); $("#folder-name").focus();
}
$("#newfolder").onclick = () => newFolder("/");
$("#folderform").onkeydown = (e) => { // Enter in a field creates: the form's first button is Cancel
  if (e.key === "Enter" && e.target.matches("input")) { e.preventDefault(); $("#folderform").requestSubmit($("#folder-ok")); }
};
$("#folderform").onsubmit = async (e) => {
  if (e.submitter?.value !== "ok") return; // Cancel closes it
  e.preventDefault(); // open until the folder exists, so a refusal is read here
  const ok = $("#folder-ok");
  ok.disabled = true;
  try {
    const f = await post("/folder", { parent: $("#folderdlg").dataset.parent, name: $("#folder-name").value, description: $("#folder-desc").value });
    $("#folderdlg").close();
    tell(`Created ${f.path}`, "ok");
    reveal(f.path.slice(1)); await loadTree(); refreshGraph();
    if (!location.hash || location.hash === "#/") home();
  } catch (err) { $("#folder-error").textContent = err.message; $("#folder-error").hidden = false; }
  finally { ok.disabled = false; }
};

// -- moving a note to another folder, and editing a folder's description ----------
function moveNote(n) {
  const here = "/" + n.path.split("/").slice(0, -1).join("/");
  const folders = [];
  (function walk(f) { folders.push(f.path); f.subfolders.forEach(walk); })(tree);
  $("#move-title").textContent = n.title; $("#move-error").hidden = true;
  $("#move-folder").replaceChildren(...folders.filter((p) => p !== here).map((p) => new Option(p, p)));
  $("#move-ok").disabled = !$("#move-folder").options.length;
  $("#movedlg").dataset.path = n.path;
  $("#movedlg").showModal(); $("#move-folder").focus();
}
$("#moveform").onsubmit = async (e) => {
  if (e.submitter?.value !== "ok") return; // Cancel closes it
  e.preventDefault(); // open until the note has moved, so a refusal is read here
  const ok = $("#move-ok");
  ok.disabled = true;
  try {
    const n = await post("/note/move", { path: $("#movedlg").dataset.path, folder: $("#move-folder").value });
    $("#movedlg").close();
    tell(`Moved to /${n.path}`, "ok");
    reveal(n.path); await loadTree(); refreshGraph();
    if (location.hash === "#/note/" + n.path) showNote(n.path); else location.hash = "#/note/" + n.path;
  } catch (err) { $("#move-error").textContent = err.message; $("#move-error").hidden = false; }
  finally { ok.disabled = false; }
};
function describeFolder(f) {
  $("#describedlg").dataset.path = f.path;
  $("#describe-where").textContent = f.path; $("#describe-desc").value = f.description || ""; $("#describe-error").hidden = true;
  $("#describedlg").showModal(); $("#describe-desc").focus();
}
$("#describeform").onkeydown = (e) => { // Enter in the field saves: the form's first button is Cancel
  if (e.key === "Enter" && e.target.matches("input")) { e.preventDefault(); $("#describeform").requestSubmit($("#describe-ok")); }
};
$("#describeform").onsubmit = async (e) => {
  if (e.submitter?.value !== "ok") return;
  e.preventDefault();
  const ok = $("#describe-ok");
  ok.disabled = true;
  try {
    const f = await post("/folder/describe", { path: $("#describedlg").dataset.path, description: $("#describe-desc").value });
    $("#describedlg").close();
    tell(`Described ${f.path}`, "ok");
    await loadTree(); refreshGraph();
  } catch (err) { $("#describe-error").textContent = err.message; $("#describe-error").hidden = false; }
  finally { ok.disabled = false; }
};

// -- a change recorded by mistake: taken off, or put back ------------------------
async function setArc(button) {
  const path = current, { arc: later, of, said } = button.dataset, value = button.textContent === "Put back";
  const text = `Searches and answers will no longer say that this note is ${said}. No text changes, and filing that document again does not bring this back: you can, from this page.`;
  if (!value && !await confirmDelete({ title: "Take this off?", text, action: "Take it off" })) return;
  try {
    await post("/note/arc", { path, later, of, value });
    tell(value ? "Put back" : "Taken off", "ok");
  } catch (e) { tell(e.message, "err"); }
  refreshGraph();
  if (current === path) showNote(path);
}

// -- deleting: a note, a folder, the whole wiki -------------------------------
function confirmDelete({ title, text, action = "Delete", word = "" }) { // resolves true once the user confirms
  const dlg = $("#confirm"), ok = $("#confirm-ok"), typed = $("#confirm-word");
  $("#confirm-title").textContent = title; $("#confirm-text").textContent = text; ok.textContent = action;
  $("#confirm-typed").hidden = !word; $("#confirm-want").textContent = word; typed.value = "";
  ok.disabled = Boolean(word);
  typed.oninput = () => (ok.disabled = typed.value.trim().toLowerCase() !== word);
  typed.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); if (!ok.disabled) $("#confirmform").requestSubmit(ok); } };
  dlg.showModal();
  (word ? typed : $("#confirmform [value=cancel]")).focus(); // Enter alone never deletes
  return new Promise((resolve) => { // on submit, not on close: a browser may hold the close event while the tab is hidden
    $("#confirmform").onsubmit = (e) => resolve(e.submitter?.value === "ok");
    dlg.onclose = () => { if (!dlg.open) resolve(false); }; // Escape; a late event of an earlier dialog finds this one open
  });
}
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
async function deleteNote(n) {
  if (!await confirmDelete({ title: "Delete this note?", text: `"${n.title}" goes, with its archived versions, the links other notes have to it and the sources no other note cites. This cannot be undone.` })) return;
  await deleting(api("/note?path=" + encodeURIComponent(n.path), { method: "DELETE" }), current === n.path);
}
async function deleteFolder(f) {
  const notes = countNotes(f), subs = countFolders(f);
  const inside = subs ? `${plural(notes, "note")} in it and in ${plural(subs, "subfolder")}` : plural(notes, "note") + " in it";
  if (!await confirmDelete({ title: `Delete ${f.path}?`, text: `The folder goes with ${inside}, their archived versions, the links other notes have to them and the sources no other note cites. This cannot be undone.` })) return;
  await deleting(api("/folder?path=" + encodeURIComponent(f.path), { method: "DELETE" }), current.startsWith(f.path.slice(1) + "/"));
}
async function emptyWiki() {
  const text = `Every note (${countNotes(tree)}), every folder (${countFolders(tree)}), every source and every archived version go, and the log starts again. This cannot be undone.`;
  if (!await confirmDelete({ title: "Empty the whole wiki?", text, action: "Empty the wiki", word: "empty" })) return;
  await deleting(api("/wiki", { method: "DELETE" }), true);
}
async function deleting(request, leave) { // leave: the note on screen was deleted
  try {
    const r = await request;
    const what = [r.notes.length && plural(r.notes.length, "note"), r.folders.length && plural(r.folders.length, "folder")].filter(Boolean).join(" and ");
    tell(`Deleted ${what || "nothing"}` + (r.unlinked.length ? ` · links removed from ${plural(r.unlinked.length, "note")}` : ""), "ok");
  } catch (e) { tell(e.message, "err"); }
  await loadTree(); loadUsage(); refreshGraph();
  if (leave && location.hash.startsWith("#/note/")) location.hash = "";
  else if (!location.hash || location.hash === "#/") home();
}
function tell(text, kind) { // a short-lived line in the queue corner
  const el = document.createElement("div");
  el.className = "job " + kind; el.innerHTML = '<div class="what"></div>';
  el.querySelector(".what").textContent = text;
  $("#queue").append(el);
  setTimeout(() => el.remove(), 6000);
}
$("#txt").onkeydown = (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("#addform").requestSubmit($("#addform [value=ok]")); };
$("#brain").onclick = () => (location.hash = "#/graph");
$("#dlg").onclose = () => {
  if ($("#dlg").returnValue !== "ok") return;
  const text = $("#txt").value, title = $("#t").value.trim() || null;
  if (!text.trim()) return;
  enqueue(title || text.slice(0, 40) + "…", { text, title });
  $("#txt").value = ""; $("#t").value = "";
};
$("#ask").onsubmit = (e) => { e.preventDefault(); const q = $("#q").value.trim(); if (q) ask(q); };

$("#gear").onclick = () => (location.hash = "#/settings");
$("#memory").onclick = () => (location.hash = "#/memory");
$("#areas").onclick = () => (location.hash = "#/areas");

// -- start -------------------------------------------------------------------
async function loadModels() {
  const h = await api("/health");
  $("#models").innerHTML = `<span class="chip" title="LLM">${esc(h.llm)}</span><span class="chip mode">${esc(h.mode)}</span>` +
    (h.classifier ? `<span class="chip" title="classifier">${esc(h.classifier)}</span>` : "");
}

async function saved(settings) { // the server rebuilt the wiki: show its models and (maybe new) folder
  await loadModels(); await loadTree(); loadUsage();
  noModel = !settings.ready; missing = settings.missing || []; settingsView = settings;
}

(async () => {
  const [settings] = await Promise.all([loadSettings(), loadModels()]);
  $("#gear").hidden = $("#memory").hidden = !settings;
  await loadTree(); loadUsage();
  noModel = Boolean(settings && !settings.ready); missing = settings?.missing || []; settingsView = settings;
  if (noModel && settings.editable && !countNotes(tree) && !location.hash) history.replaceState(null, "", "#/settings"); // first run: ask for a key
  route();
  addEventListener("hashchange", route);
  addEventListener("visibilitychange", async () => { // another tab may have saved settings or filed notes meanwhile
    if (document.hidden) return;
    const [s] = await Promise.all([loadSettings(), loadModels(), loadTree()]);
    loadUsage();
    noModel = Boolean(s && !s.ready); missing = s?.missing || []; settingsView = s;
    if (!location.hash || location.hash === "#/") route();
  });
})();
