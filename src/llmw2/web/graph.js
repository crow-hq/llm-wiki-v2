// Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later
// Brain: the whole wiki as a deep field (deepfield.js). Click a note to open it, a folder to focus it; lenses stress the update
// arcs or the kinds of file; live refreshes it while documents are filed.

import { $, api, esc } from "./util.js";
import { ARC_LABEL, areaColor, deepField, loadD3, rgb, tabColor } from "./deepfield.js";

let brain = null; // {field, timer, refresh}

export function leaveGraph() {
  if (!brain) return;
  clearInterval(brain.timer); brain.field.destroy(); brain = null;
}

// A file or a note was just filed from this page: show it in the open brain, live or not.
export function refreshGraph() {
  brain?.refresh().catch(() => {});
}

// `onLive` runs after each live refresh (the sidebar reloads its tree and token counts);
// `deleteFolder(path)` and `emptyWiki()` ask, delete, and refresh the page, the brain included;
// `newFolder(parent)` asks for a folder's name and description, in the focused folder or at the top.
// `lens` opens it with a lens on ("changes" or "formats"); `extra` is an element laid over it (the end of a voyage).
export async function showGraph(onLive, { deleteFolder, emptyWiki, newFolder, lens = "", extra = null }) {
  leaveGraph();
  const view = $("#view");
  view.className = "brain";
  view.innerHTML = `<div class="brain-bar"><h2>Brain</h2><span class="crumbs" id="gstats"></span>
    <div class="lenses" role="group" aria-label="Lenses"><button type="button" data-lens="" aria-pressed="true">All</button><button type="button" data-lens="changes" aria-pressed="false">Changes <b id="lens-changes"></b></button><button type="button" data-lens="formats" aria-pressed="false">Formats <b id="lens-formats"></b></button></div>
    <button class="btn ghost small" type="button" id="gnew">New folder</button>
    <button class="btn danger small" type="button" id="gdel" hidden></button>
    <button class="btn danger small" type="button" id="gempty" hidden>Empty the wiki</button>
    <label><input type="checkbox" id="live"> live</label></div><div class="legend" id="legend"></div>
    <p class="brain-keys">Drag or arrow keys to move · wheel or + − to zoom · 0 to see it all · click a note to open it</p>`;
  try { await loadD3(); } catch { view.innerHTML = '<article><p class="lead">Could not load d3 for the brain.</p></article>'; return; }
  const field = deepField(view, { label: "The brain of this wiki", onOpen: (id) => (location.hash = "#/note/" + id), onFolder: (id) => focus(id) });
  brain = { field, timer: null, refresh, focus: null, lens, shown: "" };
  if (extra) view.append(extra);
  field.avoid(() => [...view.querySelectorAll(".brain-bar, .legend, .df-plate")].map((e) => e.getBoundingClientRect())); // labels keep clear of the page's own plates
  const box = () => ({ x: 0, y: 70, w: field.width - (extra ? Math.min(460, field.width * .4) : 0), h: field.height - 110 });

  async function refresh() {
    const g = await api("/graph");
    const key = g.nodes.length + ":" + g.links.length;
    if (key === brain.shown) return; // nothing new
    const first = !brain.shown;
    brain.shown = key;
    field.setGraph(g);
    if (first) field.go(null, { pad: 70, box: box() });
    const G = field.graph, formats = new Set(field.notes.map((n) => n.format).filter(Boolean));
    $("#gstats").textContent = `${field.notes.length} notes · ${field.folders.length} folders · ${G.see.length} links · ${G.arcs.length} update arcs`;
    $("#lens-changes").textContent = G.arcs.length; $("#lens-formats").textContent = formats.size;
    $("#gempty").hidden = g.nodes.length < 2; // only the root: nothing to empty
    if (brain.focus && !G.byId.has(brain.focus)) brain.focus = null; // its folder was deleted
    lit();
  }

  const within = (f) => f && f !== "/" ? field.notes.filter((n) => n.id.startsWith(f.slice(1) + "/")).map((n) => n.id) : [];
  function focus(id) { // a folder: keep its branch lit and frame it; again, or the sky: clear
    brain.focus = !id || brain.focus === id ? null : id;
    const inside = within(brain.focus);
    field.go(inside.length ? inside : null, { ms: 600, pad: 90, maxK: 2.6, box: box() });
    lit();
  }

  function lit() { // what the lens and the focused folder stress, the legend that goes with it, and the folder buttons
    const G = field.graph, f = brain.focus, inside = within(f);
    const changed = new Set(G.arcs.flatMap((a) => [a.src, a.dst]));
    field.set({ highlight: inside.length ? inside : brain.lens === "changes" ? [...changed] : [], lens: brain.lens === "changes", arcLabels: brain.lens === "changes", formats: brain.lens === "formats", tile: brain.lens === "formats" ? 1.35 : 1 });
    document.querySelectorAll("[data-lens]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.lens === brain.lens)));
    const formats = {};
    for (const n of field.notes) if (n.format) formats[n.format] = (formats[n.format] || 0) + 1;
    $("#legend").innerHTML = brain.lens === "formats"
      ? Object.entries(formats).sort((a, b) => b[1] - a[1]).map(([k, n]) => `<span class="tab" style="--c:${tabColor(k)}">${esc(k.toUpperCase())} <b>${n}</b></span>`).join("")
      : brain.lens === "changes"
        ? Object.entries(ARC_LABEL).map(([k, v]) => `<span class="arc ${k}">${esc(v.toLowerCase())} <b>${G.arcs.filter((a) => a.type === k).length}</b></span>`).join("")
          + '<span class="state superseded">superseded: grey, struck through</span><span class="state amended">amended: amber frame</span>'
        : G.areas.map((a) => `<span style="--c:${rgb(areaColor(G.areas, a))}">${esc(a)}</span>`).join("") + '<span class="see">see also</span><span class="arc">update arc</span>';
    $("#gnew").textContent = !f || f === "/" ? "New folder" : `New folder in ${f}`;
    $("#gdel").hidden = !f || f === "/";
    $("#gdel").textContent = `Delete ${f}`;
  }

  view.querySelector(".lenses").onclick = (e) => {
    const b = e.target.closest("[data-lens]");
    if (b) { brain.lens = b.dataset.lens; lit(); }
  };
  $("#gnew").onclick = () => newFolder(brain.focus || "/");
  $("#gdel").onclick = () => deleteFolder(brain.focus);
  $("#gempty").onclick = () => emptyWiki();
  await refresh();
  $("#live").onchange = (e) => {
    clearInterval(brain.timer);
    if (e.target.checked) brain.timer = setInterval(() => refresh().then(onLive).catch(() => {}), 4000);
  };
}
