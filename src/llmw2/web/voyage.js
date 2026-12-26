// Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later
// A wiki can carry a voyage, written in the front matter (`voyage`) of a note in its root: its brain to explore freely, with
// beacons at the places that show what the engine does. There are no steps. From far only the beacons glow; coming closer to one,
// its caption appears beside it; closer still, its panel unfolds there (how it works, a recorded answer, the measured figure, why it
// matters) and the cards of its documents light up; zooming out folds it away. A click on a beacon flies there. A panel unfolds
// only where the visitor clearly went: the beacon nearest the point zoomed at, once the camera has settled; the core and the
// sheet to connect a model open only when asked for. For whoever prefers it, the guide flies from light to light in order (Back,
// Next light), and any move of the camera pauses it ("Resume guide"). On a first visit the guide starts by itself after the
// welcome and the opening (not with reduced motion: then Guide me has the focus). "Exit voyage" (or Esc at the opening) leaves
// for the normal page; the home offers it again. Nothing here knows
// the wiki: beacons, captions, answers and figures all come from it, and a wiki without a voyage shows none. A recorded answer is
// shown only in the words of its `text`. Nothing waits on a model.
//
// Hashes: #/voyage, #/voyage/guide (the guide from its first light), #/voyage/<n> (fly to the n-th beacon), #/voyage/why (the
// core), #/voyage/connect (where the model runs).

import { $, api, esc } from "./util.js";
import { deepField, loadD3, reducedMotion, tabColor } from "./deepfield.js";

const SEEN = "llmw2-voyage-seen", FOUND = "llmw2-voyage-found";
let stage = null;
let keys = null;

export async function loadVoyage(rootNotes) { // the first root note that carries a voyage with beacons, or null
  const notes = await Promise.all(rootNotes.slice(0, 6).map((n) => api("/note?path=" + encodeURIComponent(n.path)).catch(() => null)));
  for (const n of notes) {
    const v = n?.frontmatter?.voyage;
    if (!v || typeof v !== "object" || !Array.isArray(v.beacons)) continue;
    const beacons = v.beacons.filter((b) => b && typeof b.title === "string" && typeof b.name === "string");
    if (beacons.length) return { ...v, beacons, from: n.path };
  }
  return null;
}

export const voyageSeen = () => { try { return Boolean(localStorage.getItem(SEEN)); } catch { return true; } };
const markSeen = () => { try { localStorage.setItem(SEEN, "1"); } catch { /* private mode: it opens again next time */ } };
// What was discovered lasts the visit (the tab), so a visitor who comes back starts with every light new, as the page shows.
const found = () => { try { return new Set(JSON.parse(sessionStorage.getItem(FOUND) || "[]")); } catch { return new Set(); } };
const keepFound = (s) => { try { sessionStorage.setItem(FOUND, JSON.stringify([...s])); } catch { /* not kept */ } };

// The card of the home that offers the voyage again.
export function replayCard(v) {
  const card = document.createElement("section");
  card.className = "vy-replay"; card.setAttribute("aria-labelledby", "vy-replay-h");
  card.innerHTML = `<div><div class="df-eyebrow">${esc(v.kicker || "Voyage")}</div><h3 id="vy-replay-h">${em(v.title)}</h3>
      <p>${v.beacons.length + (v.why ? 1 : 0)} things to discover in its brain${v.meta ? " · " + esc(v.meta) : ""}</p></div>
    <div class="go"><a class="btn" href="#/voyage">${esc(v.replay || "Replay the voyage")} →</a><a class="btn ghost" href="#/voyage/guide">${esc(v.guide || "Guide me")}</a></div>`;
  return card;
}

export function leaveVoyage() {
  document.documentElement.classList.remove("voyage");
  if (keys) { document.removeEventListener("keydown", keys, true); keys = null; }
  if (!stage) return;
  markSeen(); // left for any page (Exit, the top bar, a link): the home is the start next time, with the voyage offered there
  clearTimeout(stage.autostart);
  stage.field.destroy(); stage.mini?.destroy(); stage = null;
}

const em = (s) => esc(s || "").replace(/\*([^*]+)\*/g, "<em>$1</em>"); // *words* are stressed, nothing else is markup
const plain = (s) => String(s || "").replace(/\*/g, "");
const list = (x) => (Array.isArray(x) ? x : []).filter(Boolean);
const smooth = (a, b, x) => { const u = Math.max(0, Math.min(1, (x - a) / (b - a))); return u * u * (3 - 2 * u); };

// -- a recorded answer, in its own words -------------------------------------------------------------------------------------
function own(text, part) { // the part when it is in the text word for word, else nothing (said in the console, for the author)
  if (!part) return "";
  if (String(text || "").includes(part)) return part;
  console.warn("voyage: not part of the recorded answer, left out:", part);
  return "";
}
// `G`: the graph as `readGraph` gives it (the notes, the state their arcs give them); with none, the notes go by their paths.
const NONE = { nodes: [], state: new Map() };
function chip(path, G) {
  const n = G.nodes.find((x) => x.id === path), f = n?.format, old = G.state.get(path) === "superseded";
  return `<a class="df-doc${old ? " old" : ""}" href="#/note/${esc(path)}" title="${esc(n?.label || path)}"><i>${f ? `<b style="background:${tabColor(f)}">${esc(f.toUpperCase())}</b>` : ""}</i><span><b>${esc(n?.label || path.split("/").pop())}</b></span></a>`;
}
const cited = (text, G) => [...new Set([...String(text || "").matchAll(/\[([^\[\]]+\.md(?:\s*[;,]\s*[^\[\]]+\.md)*)\]/g)].flatMap((m) => m[1].split(/\s*[;,]\s*/)))]
  .filter((p) => !G.nodes.length || G.nodes.some((n) => n.id === p));
function withCites(text, G) { // the full text: its [note.md] brackets become links to the notes
  return esc(text).replace(/\[([^\[\]]+\.md(?:\s*[;,]\s*[^\[\]]+\.md)*)\]/g, (m, inside) => inside.split(/\s*[;,]\s*/).map((p) => {
    const name = G.nodes.find((x) => x.id === p)?.label || p.split("/").pop().replace(/\.md$/, "");
    return `<a class="cite" href="#/note/${esc(p)}" title="${esc(p)}">${esc(name.length > 34 ? name.slice(0, 33) + "…" : name)}</a>`;
  }).join(" "));
}
export function answerBlock(a, label, G = stage?.field.graph || NONE) {
  if (!a || !a.text) return "";
  const lead = own(a.text, a.lead), before = own(a.text, a.before), more = list(a.more).map((m) => own(a.text, m)).filter(Boolean);
  let leadHtml = esc(lead || a.text.replace(/\s*\[[^\]]*\]/g, "").split(/(?<=\.)\s/)[0]);
  for (const w of list(a.marks)) if (lead.includes(w)) leadHtml = leadHtml.replace(esc(w), `<mark>${esc(w)}</mark>`);
  const cites = cited(a.text, G);
  return `<div class="vy-answer">
    <div class="vy-q">${esc(a.q)}</div>
    <div class="vy-short"><div class="vy-lead">${leadHtml}</div>
      ${before ? `<div class="vy-before"><b>BEFORE</b><s>${esc(before)}</s></div>` : ""}
      ${more.length ? `<div class="vy-more">${more.map(esc).join(" · ")}</div>` : ""}</div>
    <div class="vy-full" hidden>${withCites(a.text, G)}</div>
    ${cites.length ? `<div class="vy-cites"><span class="lbl">CITES</span>${cites.map((p) => chip(p, G)).join("")}</div>` : ""}
    <div class="vy-meta"><span>${esc(label || "Recorded answer")}</span><button class="full" type="button" aria-expanded="false">Full answer</button></div>
  </div>`;
}
export function wireAnswers(root = stage.ui) {
  root.querySelectorAll(".vy-answer .full").forEach((b) => (b.onclick = () => {
    const box = b.closest(".vy-answer"), open = b.getAttribute("aria-expanded") !== "true";
    box.querySelector(".vy-full").hidden = !open; box.querySelector(".vy-short").hidden = open;
    b.setAttribute("aria-expanded", String(open)); b.textContent = open ? "Short answer" : "Full answer";
  }));
}

// -- the stage: the field, the beacons over it, what unfolds at one, the discovery bar ---------------------------------------------
// `step`: "" (just the brain), a beacon's number, "why" or "connect". `ctx`: {noModel, settings, files(), peek(path, el)}.
export async function showVoyage(v, step, ctx) {
  const view = $("#view");
  document.documentElement.classList.add("voyage");
  if (!stage || !view.contains(stage.field.canvas)) {
    leaveVoyage();
    document.documentElement.classList.add("voyage");
    view.className = "df-stage";
    view.innerHTML = `<div class="vy-ui">
      <div class="vy-open"><div class="veil"></div><div class="words">
        ${v.welcome ? `<p class="vy-welcome">${em(v.welcome)}</p>` : ""}<div class="df-eyebrow">${esc(v.kicker || "")}</div><h1 tabindex="-1">${em(v.title)}</h1><div class="bar"></div>
        ${list(v.intro).map((p) => `<p>${em(p)}</p>`).join("")}
        <div class="vy-start"><button class="btn vy-guide-start" type="button" data-guide>${esc(v.guide || "Guide me")} →</button>
          ${v.hint ? `<p class="vy-hint"><span class="dot"></span>${esc(v.hint)}</p>` : ""}
          <button class="vy-skip" type="button" data-exit>${esc(v.exit || "Exit voyage")} ×</button></div></div></div>
      <svg class="vy-tether" aria-hidden="true"><line/></svg>
      <div class="vy-cards" aria-live="polite"></div>
      <div class="vy-beacons" role="group" aria-label="${esc(v.beacons_label || "Places to discover")}"></div>
      <section class="df-plate vy-panel" aria-live="polite" hidden></section>
      <div class="df-plate vy-mini" aria-hidden="true"><div class="frame"></div><span>WHOLE BRAIN</span></div>
      <nav class="df-plate vy-bar" aria-label="${esc(v.bar_label || "Discover")}"></nav>
      <section class="df-plate vy-sheet" hidden></section>
      <section class="df-plate vy-peek" hidden aria-label="Note"></section></div>`;
    try { await loadD3(); } catch { view.innerHTML = '<article><p class="lead">Could not load d3 for the brain.</p></article>'; return; }
    const graph = await api("/graph");
    const ui = view.querySelector(".vy-ui");
    stage = { ui, graph, voyage: v, ctx, beacons: [], active: null, prefer: null, touched: false, found: found(), base: { dust: 1.4 }, first: !voyageSeen() };
    const field = deepField(view, {
      label: "The brain of this wiki",
      onOpen: (id) => peek(id), onUser: moved, onFrame: frameUI,
    });
    stage.field = field;
    field.setGraph(graph);
    field.set(stage.base);
    field.avoid(() => [...ui.querySelectorAll(".vy-open:not(.gone) .words, .vy-panel:not([hidden]), .vy-card, .vy-bar, .vy-mini, .vy-sheet:not([hidden]), .vy-peek:not([hidden])")].map((e) => e.getBoundingClientRect()));
    makeBeacons(v);
    bar();
    stage.mini = deepField(ui.querySelector(".vy-mini"), { interactive: false, alive: false });
    stage.mini.setGraph(graph); stage.mini.set({ hideFolders: true, tile: .6, dust: .5 }); stage.mini.go(null, { pad: 8 });
    ui.addEventListener("click", (e) => { // a note opened from the voyage opens beside it, so the voyage is not lost
      const a = e.target.closest('a[href^="#/note/"]');
      if (a && !a.closest(".vy-peek .actions")) { e.preventDefault(); peek(decodeURIComponent(a.getAttribute("href").slice(7))); }
    });
    const aim = (e) => { if (!stage) return; const r = ui.getBoundingClientRect(); stage.focus = { x: e.clientX - r.left, y: e.clientY - r.top, t: performance.now() }; };
    field.canvas.addEventListener("wheel", aim, { passive: true });
    ui.addEventListener("wheel", (e) => { // over a beacon, a card, the opening words or a label the wheel still zooms the brain
      const plate = e.target.closest(".vy-panel, .vy-sheet, .vy-peek, .vy-bar");
      if (plate && (plate.classList.contains("vy-bar") || canScroll(plate, e.deltaY))) return; // a plate scrolls its own text first
      e.preventDefault();
      field.canvas.dispatchEvent(new WheelEvent("wheel", { deltaX: e.deltaX, deltaY: e.deltaY, deltaMode: e.deltaMode, clientX: e.clientX, clientY: e.clientY, ctrlKey: e.ctrlKey, bubbles: true, cancelable: true }));
    }, { passive: false });
    field.go(null, { transform: d3.zoomIdentity.translate(field.width * .62, field.height * .5).scale(0.02) }); // the universe: the brain a speck
    const words = ui.querySelector(".words").getBoundingClientRect(), host = ui.getBoundingClientRect();
    const left = Math.max(Math.min(field.width * .44, 620), words.right - host.left + 12);
    stage.home = { x: left, y: 30, w: Math.max(260, field.width - left - 20), h: field.height - 110 };
    stage.homeK = field.viewFor(null, { box: stage.home, pad: 24 }).k; // the opening's zoom: out at it, the opening comes back
    ui.querySelector(".vy-open [data-guide]").onclick = () => guideTo(0);
    ui.querySelector(".vy-open [data-exit]").onclick = exitVoyage;
    ui.querySelector(".vy-open h1").focus({ preventScroll: true });
    const flight = field.go(null, { box: stage.home, pad: 24, ms: 3000, ease: d3.easeCubicOut });
    if (!keys) { keys = (e) => onKey(e); document.addEventListener("keydown", keys, true); }
    if (!step) { await flight; autostart(); }
  }
  if (!stage) return; // left during the opening flight
  stage.ctx = ctx;
  if (!keys) { keys = (e) => onKey(e); document.addEventListener("keydown", keys, true); }
  if (step === "guide") return guideTo(0);
  if (step === "connect") return sheet("connect");
  if (step === "why") return flyTo(stage.beacons.find((b) => b.core));
  const n = Number(step);
  if (n >= 1 && n <= v.beacons.length) return flyTo(stage.beacons[n - 1]);
}

const canScroll = (el, dy) => (dy > 0 ? el.scrollTop + el.clientHeight < el.scrollHeight - 1 : el.scrollTop > 0);
function autostart() { // a first visit is guided by default: after the welcome has been read a moment, unless the visitor took over
  if (!stage?.first || stage.touched || stage.guide) return;
  const btn = stage.ui.querySelector(".vy-open [data-guide]");
  if (reducedMotion()) { btn?.focus({ preventScroll: true }); return; } // no flight by itself: Guide me is one key away
  btn?.classList.add("soon");
  stage.autostart = setTimeout(() => { if (stage && !stage.touched && !stage.guide && /^#\/voyage\/?$/.test(location.hash)) guideTo(0); }, 3200);
}
function exitVoyage() { markSeen(); location.hash = "#/"; } // to the normal page; the router leaves the voyage
function touched() { // the camera is going somewhere new: a flight's choice of beacon no longer holds
  if (!stage) return;
  stage.prefer = null;
  if (!stage.touched) { stage.touched = true; markSeen(); }
}
function moved() { touched(); pauseGuide(); } // the visitor moved the camera (wheel, drag, keys): the guide waits

function opening(k) { // the opening words step aside when the camera goes in, and come back when it is out at the whole brain again
  if (!stage.homeK) return;
  const open = stage.ui.querySelector(".vy-open");
  if (k > stage.homeK * 1.25) open?.classList.add("gone");
  else if (k <= stage.homeK * 1.15 && !stage.active && stage.ui.querySelector(".vy-peek").hidden && stage.ui.querySelector(".vy-sheet").hidden) open?.classList.remove("gone");
}

function onKey(e) { // on the document, before the canvas: in the guide the arrows move between lights
  if (document.querySelector("dialog[open]") || e.target.closest?.("input, textarea, select") || e.altKey || e.ctrlKey || e.metaKey || !stage) return;
  const guiding = stage.guide && !stage.guide.paused;
  if (e.key === "Escape") {
    e.preventDefault(); e.stopPropagation();
    if (!stage.ui.querySelector(".vy-peek").hidden) return closePeek();
    if (!stage.ui.querySelector(".vy-sheet").hidden && !stage.sheetAnchored) return closeSheet();
    const atOpening = !stage.ui.querySelector(".vy-open")?.classList.contains("gone") && !stage.active && !(stage.guide && !stage.guide.paused);
    if (atOpening) return exitVoyage(); // Esc zooms out to the opening; Esc there leaves the voyage
    pauseGuide();
    return wholeBrain();
  }
  if (e.key === "n" || e.key === "N" || (guiding && (e.key === "ArrowRight" || e.key === "PageDown"))) { e.preventDefault(); e.stopPropagation(); return guideNext(); }
  if (guiding && (e.key === "ArrowLeft" || e.key === "PageUp")) { e.preventDefault(); e.stopPropagation(); return guideTo(stage.guide.i - 1); }
  if (e.target === stage.field.canvas) return; // the canvas has its own keys
  if (e.key === "+" || e.key === "=") { e.preventDefault(); stage.field.zoomBy(1.3); }
  else if (e.key === "-" || e.key === "_") { e.preventDefault(); stage.field.zoomBy(1 / 1.3); }
  else if (e.key === "0" || e.key === "Home") { e.preventDefault(); wholeBrain(); }
}
function wholeBrain() { touched(); stage.prefer = null; return stage.field.go(null, { box: stage.home, pad: 24, ms: 1300 }); }

// -- beacons ---------------------------------------------------------------------------------------------------------------------
function makeBeacons(v) {
  const f = stage.field, G = f.graph, has = (p) => G.byId.has(p);
  stage.beacons = v.beacons.map((b, i) => {
    const anchor = list(b.anchor).filter(has), cards = list(b.cards).filter((c) => c.note && has(c.note));
    const frame = [...new Set([...anchor, ...cards.map((c) => c.note)])], lit = [...new Set([...frame, ...list(b.also).filter(has)])];
    return { ...b, id: "b" + (i + 1), n: i + 1, anchor: anchor.length ? anchor : frame.slice(0, 1), cards, frame, lit };
  }).filter((b) => b.anchor.length);
  if (v.why) stage.beacons.push({ ...v.why, id: "why", core: true, name: v.why.name || "Why", caption: v.why.caption || plain(v.why.title), anchor: [], frame: [] });
  const host = stage.ui.querySelector(".vy-beacons");
  host.innerHTML = stage.beacons.map((b) => `<button type="button" class="vy-beacon${b.core ? " core" : ""}" data-id="${esc(b.id)}" aria-label="${esc(b.name)}: ${esc(plain(b.caption || b.title))}">
      <i class="halo"></i><i class="ring"></i><i class="core-dot"></i>
      <span class="lab">${esc(b.name)}</span><span class="cap">${esc(plain(b.caption || b.title))}</span></button>`).join("");
  stage.beacons.forEach((b) => { b.el = host.querySelector(`[data-id="${b.id}"]`); b.el.onclick = () => (stage.guide ? guideTo(guidePath().indexOf(b)) : flyTo(b)); b.el.classList.toggle("seen", stage.found.has(b.id)); });
  measure();
}
function measure() { // where each beacon sits and the zoom at which it unfolds (its documents framed beside its panel)
  const f = stage.field;
  stage.PW = Math.min(430, Math.max(340, f.width * .34));
  const whole = f.viewFor(null).k;
  for (const b of stage.beacons) {
    if (b.core) { b.p = [0, 0]; b.k = whole * 2.2; b.view = f.viewFor(null, { box: { x: 0, y: 0, w: f.width, h: f.height - 90 }, scale: 2.2, pad: 20 }); continue; }
    const ns = b.anchor.map((id) => f.graph.byId.get(id)), fr = b.frame.map((id) => f.graph.byId.get(id));
    b.p = [ns.reduce((s, n) => s + n.x, 0) / ns.length, ns.reduce((s, n) => s + n.y, 0) / ns.length];
    const box = focusBox(b), fit = f.viewFor(b.frame, { box, pad: 110, maxK: 2.6 });
    b.k = Math.max(fit.k, Math.min(2.6, whole * 2.6, Math.max(whole * 1.5, fit.k * 1.3))); // inside the brain, never at the whole-brain view
    const cx = (Math.min(...fr.map((n) => n.x)) + Math.max(...fr.map((n) => n.x))) / 2, cy = (Math.min(...fr.map((n) => n.y)) + Math.max(...fr.map((n) => n.y))) / 2;
    let tx = box.x + box.w / 2 - b.k * cx, ty = box.y + box.h / 2 - b.k * cy;
    const sx = tx + b.k * b.p[0], sy = ty + b.k * b.p[1], m = 60; // the beacon itself stays well inside the box
    tx += Math.max(0, box.x + m - sx) - Math.max(0, sx - (box.x + box.w - m));
    ty += Math.max(0, box.y + m - sy) - Math.max(0, sy - (box.y + box.h - m));
    b.view = d3.zoomIdentity.translate(tx, ty).scale(b.k);
  }
}
const sideFor = (b) => (b.p[0] < 0 ? "right" : "left"); // the panel goes on the side away from the brain's middle
function focusBox(b) {
  const f = stage.field, PW = stage.PW, W = f.width, H = f.height;
  return sideFor(b) === "left" ? { x: PW + 70, y: 80, w: W - PW - 100, h: H - 190 } : { x: 30, y: 80, w: W - PW - 100, h: H - 190 };
}
function flyTo(b) {
  if (!b || !stage) return;
  touched(); stage.prefer = b;
  closeSheet(); closePeek();
  return stage.field.go(null, { transform: b.view, ms: 1600 });
}

// At every frame: the beacons follow the brain, their captions come with depth, and the nearest one unfolds.
function frameUI(dx, dy) {
  if (!stage || !stage.beacons.length) return;
  const f = stage.field, T = f.transform, W = f.width, H = f.height;
  if (stage.W !== W || stage.H !== H) { stage.W = W; stage.H = H; measure(); }
  opening(T.k);
  // the point the visitor zooms at (the pointer, for a few seconds after a wheel) or else the middle of the view
  const now = performance.now(), fo = stage.focus && now - stage.focus.t < 4000 ? stage.focus : { x: W / 2, y: H / 2 }, R = .3 * Math.hypot(W, H);
  // the camera is settled once it has not zoomed or panned fast for a moment: a wheel passing through opens nothing
  const last = stage.last, dt = last ? Math.max(1, now - last.t) / 1000 : 0;
  if (!last || Math.abs(Math.log(T.k / last.k)) / dt > .35 || Math.hypot(T.x - last.x, T.y - last.y) / dt > 160) stage.calm = now;
  stage.last = { t: now, x: T.x, y: T.y, k: T.k };
  const settled = now - stage.calm > 350;
  // Only the beacon nearest that point can unfold, between the zoom where its documents fit and the zoom where they are read
  // on their own (deeper, the panel steps aside); a flight's beacon wins while the flight holds.
  let nearest = null;
  for (const b of stage.beacons) {
    const x = T.x + T.k * b.p[0] + dx, y = T.y + T.k * b.p[1] + dy, z = T.k / b.k;
    b.s = [x, y]; b.z = z;
    b.on = x > 30 && y > 30 && x < W - 30 && y < H - 90;
    b.el.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
    b.el.style.visibility = x > -80 && y > -80 && x < W + 80 && y < H + 80 ? "visible" : "hidden";
    b.d = Math.hypot(x - fo.x, y - fo.y); b.near = stage.prefer === b || b.d < R;
    if (b.on && (!nearest || b.d < nearest.d)) nearest = b;
  }
  // a flight's beacon opens on arrival; else the nearest, close to the point, once settled; never the core by coming near it
  const cur = stage.active, pref = stage.prefer, fits = (b) => b && b.on && b.z >= .85 && b.z <= 2.6;
  let best = fits(pref) ? pref : fits(nearest) && !nearest.core && settled && nearest.d < .2 * Math.hypot(W, H) ? nearest : null;
  const holds = cur && cur.on && cur.near && cur.z >= .6 && cur.z <= 3.2;
  if (holds && best !== cur && !(best && (best === pref || best.d < cur.d * .6))) best = cur; // it stays until zoomed away from
  const capBest = nearest && nearest.z >= .6 ? nearest : null;
  if (best !== cur) { if (cur) fold(); if (best) unfold(best); }
  const shown = !stage.ui.querySelector(".vy-open")?.classList.contains("gone");
  stage.ui.classList.toggle("opening", shown); // one Guide me at a time: the opening's while it is shown
  for (const b of stage.beacons) {
    const deep = smooth(2.5, 3.2, b.z); // past its panel the documents speak for themselves: caption gone, the light dimmed
    const cap = stage.active || shown ? 0 : b === capBest ? smooth(.62, .8, b.z) * (1 - deep) : 0; // none over the opening's words
    b.el.style.opacity = (1 - .8 * deep).toFixed(2);
    const lab = b === stage.active ? 0 : smooth(.2, .32, b.z) * (1 - cap);
    b.el.style.setProperty("--cap", cap.toFixed(2)); b.el.style.setProperty("--lab", lab.toFixed(2));
    b.el.classList.toggle("near", b.z >= .4);
  }
  if (stage.active && !stage.active.core) follow(stage.active);
  miniFrame();
}

function unfold(b) {
  stage.active = b;
  if (!stage.found.has(b.id)) { stage.found.add(b.id); keepFound(stage.found); b.el.classList.add("seen"); bar(); }
  b.el.classList.add("open");
  if (b.core) { sheet("why", true); return; }
  const f = stage.field, panel = stage.ui.querySelector(".vy-panel"), v = stage.voyage, m = b.measured;
  b.side = sideFor(b); // laid out for the beacon's own view, whatever the camera shows at the moment it unfolds
  panel.innerHTML = `<div class="df-eyebrow">${esc(b.eyebrow || b.name)}</div>
    <h2>${em(b.title)}</h2>
    ${b.how ? `<div class="vy-row"><b>HOW</b><div>${em(b.how)}</div></div>` : ""}
    ${b.answer ? `<div class="vy-row"><b>ON THIS<br>WIKI</b><div>${answerBlock(b.answer, v.recorded)}</div></div>` : ""}
    ${m && m.figure ? `<div class="vy-row measured"><b>MEASURED</b><div><strong>${esc(m.figure)}</strong> ${esc(m.text)}${m.condition ? `<small>${esc(m.condition)}</small>` : ""}</div></div>` : ""}
    ${b.why ? `<div class="vy-row why"><b>WHY IT<br>MATTERS</b><div>${em(b.why)}</div></div>` : ""}
`;
  panel.style.width = stage.PW + "px";
  panel.hidden = false; panel.className = `df-plate vy-panel side-${b.side}`;
  wireAnswers(panel);
  stage.pw = panel.offsetWidth; stage.ph = panel.offsetHeight;
  const box = focusBox(b), V = b.view;
  b.dx = (b.side === "left" ? 30 : box.x + box.w + 40) - (V.x + V.k * b.p[0]); // in the room its view leaves beside the documents
  stage.ui.classList.add("has-panel");
  requestAnimationFrame(() => panel.classList.add("in"));
  f.set({ ...stage.base, highlight: b.lit, arcFocus: b.arcs === false ? null : b.lit, arcLabels: true, lens: b.lens === "changes", formats: b.lens === "formats", tile: b.lens === "formats" ? 1.3 : 1 });
  placeCards(b);
  stage.ui.querySelector(".vy-tether").classList.add("in");
}
function fold() {
  const b = stage.active; stage.active = null;
  if (!b) return;
  b.el.classList.remove("open"); stage.ui.classList.remove("has-panel");
  if (b.core) { if (stage.sheetAnchored) closeSheet(); return; }
  const panel = stage.ui.querySelector(".vy-panel");
  panel.classList.remove("in"); panel.hidden = true; panel.innerHTML = "";
  stage.ui.querySelector(".vy-cards").innerHTML = ""; stage.cards = [];
  stage.ui.querySelector(".vy-tether").classList.remove("in");
  stage.field.set(stage.base);
}
function panelBox(b, at = b.s) { // the panel beside its beacon, inside the view
  const f = stage.field, [x, y] = at, pw = stage.pw, ph = Math.min(stage.ph, f.height - 120);
  const left = x + b.dx;
  return { x: Math.max(16, Math.min(f.width - pw - 16, left)), y: Math.max(16, Math.min(f.height - ph - 86, y - ph * .38)), w: pw, h: ph };
}
function follow(b) {
  const p = panelBox(b), panel = stage.ui.querySelector(".vy-panel");
  panel.style.transform = `translate(${p.x.toFixed(1)}px, ${p.y.toFixed(1)}px)`;
  const line = stage.ui.querySelector(".vy-tether line"), ex = b.side === "left" ? p.x + p.w : p.x, ey = Math.max(p.y + 20, Math.min(p.y + p.h - 20, b.s[1]));
  line.setAttribute("x1", b.s[0]); line.setAttribute("y1", b.s[1]); line.setAttribute("x2", ex); line.setAttribute("y2", ey);
  const T = stage.field.transform, [dx, dy] = stage.field.drift;
  for (const c of stage.cards || []) {
    const ax = T.x + T.k * c.n.x + dx, ay = T.y + T.k * c.n.y + dy, x = ax + c.ox, y = ay + c.oy;
    c.el.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, -50%)`;
    c.line.setAttribute("x1", ax); c.line.setAttribute("y1", ay); c.line.setAttribute("x2", x); c.line.setAttribute("y2", y);
    c.dot.setAttribute("cx", ax); c.dot.setAttribute("cy", ay);
  }
}

// The cards of a beacon's documents, beside their notes and clear of each other and of the panel; they follow the notes after.
function placeCards(b) {
  const host = stage.ui.querySelector(".vy-cards"), f = stage.field, G = f.graph, T = b.view; // laid out at the beacon's view
  host.innerHTML = '<svg class="vy-leaders" aria-hidden="true"></svg>';
  const svg = host.firstChild, panel = panelBox(b, [T.x + T.k * b.p[0], T.y + T.k * b.p[1]]);
  const pts = b.cards.map((c) => { const n = G.byId.get(c.note); return [T.x + T.k * n.x, T.y + T.k * n.y]; });
  const cx = pts.reduce((a, p) => a + p[0], 0) / (pts.length || 1), cy = pts.reduce((a, p) => a + p[1], 0) / (pts.length || 1);
  const placed = b.cards.map((c, k) => {
    const n = G.byId.get(c.note), st = G.state.get(c.note), [x, y] = pts[k];
    const cls = st === "superseded" ? "old" : st === "amended" ? "amended" : G.arcs.some((a) => a.src === c.note) ? "current" : "";
    const el = document.createElement("a");
    el.className = `vy-card ${cls}${b.cards.length > 3 ? " small" : ""}`; el.href = "#/note/" + c.note;
    const folder = c.note.split("/").slice(-2, -1)[0] || "";
    el.innerHTML = `<span class="where">${esc(folder)}</span>${n.format ? `<span class="tab" style="background:${tabColor(n.format)}">${esc(n.format.toUpperCase())}</span>` : ""}<h4>${esc(c.label || n.label)}</h4>${c.sub ? `<div class="date">${esc(c.sub)}</div>` : ""}<div class="lines"></div>${c.stamp ? `<span class="stamp">${esc(c.stamp)}</span>` : ""}`;
    host.append(el);
    const ddx = x - cx, ddy = y - cy, d = Math.hypot(ddx, ddy) || 1, push = b.cards.length > 1 ? 80 : 60;
    return { el, n, ax: x, ay: y, x: x + ddx / d * push, y: y + (b.cards.length > 1 ? ddy / d * push : -push), w: el.offsetWidth, h: el.offsetHeight };
  });
  const W = f.width, H = f.height, clamp = (p) => { p.x = Math.max(p.w / 2 + 12, Math.min(W - p.w / 2 - 12, p.x)); p.y = Math.max(p.h / 2 + 12, Math.min(H - p.h / 2 - 90, p.y)); };
  const away = (p, r) => { // out of a rectangle (the panel), towards the nearer side
    const ox = Math.min(p.x + p.w / 2 - r.x, r.x + r.w - (p.x - p.w / 2)), oy = Math.min(p.y + p.h / 2 - r.y, r.y + r.h - (p.y - p.h / 2));
    if (ox <= -14 || oy <= -14) return;
    if (ox < oy) p.x += (p.x < r.x + r.w / 2 ? -1 : 1) * (ox + 14); else p.y += (p.y < r.y + r.h / 2 ? -1 : 1) * (oy + 14);
  };
  for (let it = 0; it < 90; it++) {
    placed.forEach((p) => { clamp(p); away(p, panel); });
    for (const a of placed) for (const c of placed) {
      if (a === c) continue;
      const ox = (a.w + c.w) / 2 + 18 - Math.abs(a.x - c.x), oy = (a.h + c.h) / 2 + 22 - Math.abs(a.y - c.y);
      if (ox <= 0 || oy <= 0) continue;
      if (ox < oy) a.x += Math.sign(a.x - c.x || 1) * ox / 2; else a.y += Math.sign(a.y - c.y || 1) * oy / 2;
    }
  }
  placed.forEach(clamp);
  stage.cards = placed.map((p) => {
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line"), dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    dot.setAttribute("r", "3.5"); svg.append(line, dot);
    return { el: p.el, n: p.n, ox: p.x - p.ax, oy: p.y - p.ay, line, dot };
  });
  follow(b);
  requestAnimationFrame(() => host.classList.add("in"));
}

// -- the guide: light to light in order, for whoever would rather be shown ----------------------------------------------------
// The lights in the order the wiki lists them, then the core, then where the model runs. Back and Next light move along it; a move
// of the camera by the visitor pauses it, and "Resume guide" flies back to where it was.
const guidePath = () => [...stage.beacons.filter((b) => !b.core), ...stage.beacons.filter((b) => b.core), ...(stage.voyage.connect ? ["connect"] : [])];
function guideTo(i) {
  if (!stage) return;
  const path = guidePath();
  if (!path.length) return;
  i = Math.max(0, Math.min(path.length - 1, i));
  stage.guide = { i, paused: false };
  const it = path[i];
  if (stage.active && stage.active === it) fold(); // unfolds again on arrival, with the guide's controls
  if (it === "connect") {
    closePeek(); touched(); if (stage.active) fold();
    stage.field.go(null, { box: stage.home, pad: 24, ms: 1300 });
    sheet("connect");
  } else flyTo(it);
  bar();
}
function guideNext() {
  if (!stage) return;
  const g = stage.guide;
  if (!g) return guideTo(0);
  if (g.paused) return guideTo(g.i);
  if (g.i >= guidePath().length - 1) { closeSheet(); return endGuide(); }
  return guideTo(g.i + 1);
}
function pauseGuide() {
  if (!stage?.guide || stage.guide.paused) return;
  stage.guide.paused = true;
  bar();
}
function endGuide() {
  if (!stage) return;
  stage.guide = null;
  bar();
}
function guideControls() { // the guide's only controls, in the bar: Guide me, Resume guide, or Back · n of N · Next light
  const v = stage.voyage, g = stage.guide, path = guidePath(), lights = path.filter((x) => x !== "connect").length;
  if (!g || g.paused) return `<button class="btn small vy-guide" type="button" data-guide>${esc(g ? v.resume || "Resume guide" : v.guide || "Guide me")} →</button>`;
  const at = path[g.i] === "connect" ? esc(v.connect?.name || "Your turn") : `${g.i + 1} of ${lights}`, end = g.i >= path.length - 1;
  return `<span class="vy-gc"><button class="btn ghost small" type="button" data-back${g.i ? "" : " disabled"} aria-label="Previous light">← Back</button><span class="vy-gn" aria-live="polite">${at}</span><button class="btn small" type="button" data-next>${esc(end ? v.guide_end || "Done" : v.next || "Next light")} →</button></span>`;
}
function wireGuide(root) {
  root.querySelectorAll("[data-guide], [data-next]").forEach((x) => (x.onclick = guideNext));
  root.querySelectorAll("[data-back]").forEach((x) => (x.onclick = () => guideTo((stage.guide?.i ?? 1) - 1)));
}

// -- the discovery bar: what is left to find, the whole brain, your own questions ---------------------------------------------
function bar() {
  const nav = stage.ui.querySelector(".vy-bar"), v = stage.voyage, all = stage.beacons, got = all.filter((b) => stage.found.has(b.id)).length;
  const ready = got >= Math.ceil(all.length * .7);
  const guiding = stage.guide && !stage.guide.paused; // one counter: the guide's "n of N" while it runs, else what was discovered
  nav.innerHTML = `${guideControls()}${guiding ? "" : `<span class="vy-count" aria-live="polite"><b>${got}</b> of ${all.length} discovered</span>`}
    <span class="vy-dots" aria-hidden="true">${all.map((b) => `<i class="${stage.found.has(b.id) ? "on" : ""}" title="${esc(b.name)}"></i>`).join("")}</span>
    <span class="vy-keys">${esc(v.keys || "Scroll or pinch to zoom · drag to move · double-click a cluster")}</span>
    <button class="btn ghost small" type="button" data-whole>Whole brain</button>
    ${v.connect ? `<button class="btn small vy-ask${ready ? " ready" : ""}" type="button" data-connect>${esc(v.connect.button || "Ask your own questions")} →</button>` : ""}
    <button class="btn ghost small vy-exit" type="button" data-exit title="Esc at the opening">${esc(v.exit || "Exit voyage")} ×</button>`;
  nav.querySelector("[data-whole]").onclick = () => { pauseGuide(); wholeBrain(); };
  nav.querySelector("[data-exit]").onclick = exitVoyage;
  wireGuide(nav);
  nav.querySelector("[data-connect]")?.addEventListener("click", () => (stage.guide && !stage.guide.paused ? guideTo(guidePath().length - 1) : sheet("connect")));
}

// -- sheets: the core (build your own, why) and where the model runs ------------------------------------------------------------
function sheet(which, anchored = false) {
  const el = stage.ui.querySelector(".vy-sheet"), v = stage.voyage;
  stage.sheetAnchored = anchored;
  el.className = `df-plate vy-sheet ${which === "why" ? "vy-why" : "vy-connect"}`;
  el.innerHTML = '<button class="close" type="button" aria-label="Close">×</button>' + (which === "why" ? whyHtml(v.why || {}) : connectHtml(v.connect || {}, stage.ctx || {}));
  el.hidden = false;
  el.querySelector(".close").onclick = () => (anchored ? wholeBrain() : closeSheet());
  el.querySelectorAll("[data-connect]").forEach((x) => (x.onclick = () => (stage.guide && !stage.guide.paused ? guideNext() : sheet("connect"))));
  el.querySelectorAll("[data-close]").forEach((x) => (x.onclick = () => { closeSheet(); if (stage.guide) endGuide(); }));
  stage.ui.classList.toggle("connect-open", which === "connect"); // the bar's own button to it steps aside meanwhile
  if (which === "connect") markSeen();
  requestAnimationFrame(() => el.classList.add("in"));
  if (!anchored) el.querySelector("h2")?.focus({ preventScroll: true });
}
function closeSheet() {
  const el = stage?.ui.querySelector(".vy-sheet");
  if (!el || el.hidden) return;
  el.classList.remove("in"); el.hidden = true; stage.sheetAnchored = false; stage.ui.classList.remove("connect-open");
}
function whyHtml(w) {
  const b = w.build || {}, figs = w.figures || {}, cal = w.calibrate || {};
  return `<div class="df-eyebrow">${esc(w.eyebrow || w.name || "")}</div>
    <h2 tabindex="-1">${em(w.title)}</h2>
    ${list(b.items).length ? `<div class="vy-sub">${esc(b.title || "")}${b.intro ? `<span>${em(b.intro)}</span>` : ""}</div>
      <div class="vy-brains">${list(b.items).map((x) => `<div class="brain-card"><b>${esc(x.name)}${x.preview ? ' <sup>preview</sup>' : ""}</b><p>${em(x.text)}</p>
        ${x.figure ? `<div class="fig"><strong>${esc(x.figure)}</strong> ${esc(x.figure_text || "")}</div>` : ""}${x.start ? `<code>${esc(x.start)}</code>` : ""}</div>`).join("")}</div>` : ""}
    ${list(figs.items).length ? `<div class="vy-sub">${esc(figs.title || "")}</div>
      <div class="vy-figs">${list(figs.items).map((x) => `<div class="fig"><span class="k">${esc(x.key)}</span><b>${esc(x.figure)}</b><p>${esc(x.text)}</p>${x.condition ? `<small>${esc(x.condition)}</small>` : ""}</div>`).join("")}</div>` : ""}
    ${list(cal.items).length ? `<div class="vy-tune"><span class="df-eyebrow">${esc(cal.title || "Calibrate")}</span>${cal.intro ? `<em>${esc(cal.intro)}</em>` : ""}${list(cal.items).map((x) => `<span>${esc(x)}</span>`).join("")}</div>` : ""}
    ${w.source ? `<small class="vy-source">${esc(w.source)}</small>` : ""}
`;
}
function connectHtml(c, ctx) {
  const can = ctx.settings && ctx.settings.editable;
  const choice = (x, provider) => x ? `<a class="vy-choice${can ? "" : " off"}" ${can ? `href="#/settings?provider=${encodeURIComponent(provider)}&then=voyage"` : 'aria-disabled="true"'}>
      <span class="df-eyebrow">${esc(x.label)}</span><b>${esc(x.title)}</b>
      <ul>${list(x.pros).map((p) => `<li class="up">${esc(p)}</li>`).join("")}${list(x.warn).map((p) => `<li class="warn">${esc(p)}</li>`).join("")}</ul>
      <span class="go">${esc(x.action || "Choose")} →</span></a>` : "";
  return `<div class="df-eyebrow">${esc(c.eyebrow || c.name || "")}</div>
    <h2 tabindex="-1">${em(c.title)}</h2>
    ${c.intro ? `<p class="vy-intro">${em(c.intro)}</p>` : ""}
    ${!ctx.noModel ? `<p class="vy-ready">A model is connected: ask in the box at the top, or change it in Settings.</p>` : ""}
    <div class="vy-choices">${choice(c.cloud, c.cloud?.provider || "openrouter")}${choice(c.local, c.local?.provider || "ollama")}</div>
    ${can ? "" : `<p class="vy-intro">${ctx.settings ? "Settings can be changed only from this machine, at http://localhost." : "Whoever runs this page chose its model: there are no settings to change here."}</p>`}
    ${c.without ? `<div class="vy-row"><b>WITHOUT A<br>MODEL</b><div>${em(c.without)}</div></div>` : ""}
    <div class="vy-nav"><button class="btn ghost" type="button" data-close>${esc(c.later || "Not now: keep exploring")}</button></div>`;
}

// -- a note, read beside the brain -------------------------------------------------------------------------------------------
async function peek(path) {
  if (!stage) return;
  touched();
  const el = stage.ui.querySelector(".vy-peek");
  el.hidden = false; el.innerHTML = '<button class="close" type="button" aria-label="Close the note">×</button><div class="body"><span class="spin"></span></div>';
  el.querySelector(".close").onclick = closePeek;
  requestAnimationFrame(() => el.classList.add("in"));
  try { await stage.ctx?.peek?.(path, el.querySelector(".body")); } catch (e) { el.querySelector(".body").textContent = e.message; }
  el.querySelector(".close").focus({ preventScroll: true });
}
function closePeek() { const el = stage?.ui.querySelector(".vy-peek"); if (el) { el.classList.remove("in"); el.hidden = true; } }

// -- the mini-map: where the camera is in the whole brain --------------------------------------------------------------------
function miniFrame() {
  const m = stage?.mini, f = stage?.field, fr = stage?.ui.querySelector(".vy-mini .frame");
  if (!m || !fr) return;
  const [x0, y0] = f.toWorld(0, 0), [x1, y1] = f.toWorld(f.width, f.height), t = m.transform;
  fr.style.transform = `translate(${(t.x + t.k * x0).toFixed(1)}px, ${(t.y + t.k * y0).toFixed(1)}px)`;
  fr.style.width = Math.max(4, t.k * (x1 - x0)).toFixed(1) + "px"; fr.style.height = Math.max(4, t.k * (y1 - y0)).toFixed(1) + "px";
}

// -- after the voyage: the card laid over the free Brain -----------------------------------------------------------------------
export function endCard(v, { files }) {
  const x = v.explore || {};
  const card = document.createElement("section");
  card.className = "df-plate vy-done"; card.setAttribute("aria-labelledby", "vy-done-h");
  card.innerHTML = `<button class="close" type="button" aria-label="Close">×</button>
    <div class="df-eyebrow">${esc(x.eyebrow || "Free exploration")}</div><h3 id="vy-done-h">${em(x.title || "")}</h3>
    <ul>${list(x.items).map((it) => `<li><i>${esc(it.mark || "·")}</i><span><b>${esc(it.title)}</b> ${em(it.text)}</span></li>`).join("")}</ul>
    <div class="row"><button class="btn" type="button" data-files>↑ Drop your own files</button><a class="btn ghost" href="#/voyage/connect">Connect a model</a><a class="btn ghost" href="#/voyage">↺ Voyage</a></div>`;
  card.querySelector(".close").onclick = () => card.remove();
  card.querySelector("[data-files]").onclick = files;
  return card;
}

// The recorded answer to a question, when the voyage holds one for it (asked live, it is shown until the model's answer arrives).
export function recordedFor(v, question) {
  const norm = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  return v ? v.beacons.map((b) => b.answer).find((a) => a && norm(a.q) === norm(question)) || list(v.recorded_answers).find((a) => norm(a.q) === norm(question)) || null : null;
}

// After the window changes size, what unfolded is laid out again for the new size.
addEventListener("resize", () => {
  if (!stage) return;
  clearTimeout(stage.resizing);
  stage.resizing = setTimeout(() => { if (stage?.active && !stage.active.core) { const b = stage.active; fold(); unfold(b); } }, 250);
});
