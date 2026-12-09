// Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later
// The Brain as a deep field, drawn on a canvas from GET /graph. From far it is a brain: the folders settle on the knots of a brain
// form (brainform.js), each a glowing cluster of its notes, See-also links run as ember filaments between them and update arcs as
// bright chains. Coming closer the brain opens into a field of clusters, the notes become paper tiles with the tab of their kind of
// file, and near they become cards that can be read: title, kind, date, and whether they are amended, replaced, withdrawn or in
// force. One camera, no cut: the level of detail fades with the zoom. Every tile is a note; the brain form itself is faint dust.
// It is alive: light travels along the filaments and from the old note to the new one along the arcs, clusters breathe, the dust
// turns slowly, the camera drifts. It pauses when the tab is hidden; with prefers-reduced-motion it is a still that changes only
// when its state does, and the camera jumps where it would fly. Pan and zoom with the mouse, a trackpad, or the keys (arrows,
// + and -, 0 for the whole brain); a double click zooms into a cluster or a note, a click opens the note.

import { BRAIN } from "./brainform.js";

export const TAB = { pdf: "#c4513f", docx: "#4a6fa8", xlsx: "#3f8a5e", pptx: "#c96a34", odt: "#2f8580", ods: "#2f8a68", md: "#d0583a", txt: "#8a857c" };
export const tabColor = (format) => TAB[format] || "#8a857c";
const AREAS = [[255, 106, 69], [143, 180, 230], [245, 180, 90], [201, 160, 232], [127, 212, 154], [79, 209, 197], [255, 143, 177], [212, 201, 90]];
const CREAM = [243, 234, 216], EMBER = [255, 110, 80];
export const ARC_LABEL = { amends: "AMENDED BY", replaces: "REPLACED BY", withdraws: "WITHDRAWN BY" };
const motionQuery = matchMedia("(prefers-reduced-motion: reduce)");
export const reducedMotion = () => motionQuery.matches;
export const areaColor = (areas, area) => { const i = areas.indexOf(area); return i < 0 ? CREAM : AREAS[i % AREAS.length]; };
export const rgb = (c, a = 1) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
// What a frame costs, for whoever measures it (the page's own checks): frames drawn, milliseconds in all, the slowest.
export const perf = { frames: 0, ms: 0, max: 0, budget: 1, reset() { this.frames = 0; this.ms = 0; this.max = 0; } };

function rng(seed) { // mulberry32: the same layout, dust and filaments every time
  let a = seed >>> 0;
  return () => { a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
function hash(s) { let h = 2166136261; for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return h >>> 0; }
const smooth = (a, b, x) => { const u = Math.max(0, Math.min(1, (x - a) / (b - a))); return u * u * (3 - 2 * u); };
const frac = (x) => x - Math.floor(x);

export async function loadD3() {
  if (window.d3) return;
  await new Promise((ok, fail) => {
    const s = document.createElement("script");
    s.src = "/web/vendor/d3.min.js"; s.onload = ok; s.onerror = fail;
    document.head.append(s);
  });
}

// The graph as the field draws it: arcs and the state they give each note, the folders' notes, the areas in a fixed order.
export function readGraph(g) {
  const nodes = g.nodes.map((n) => ({ ...n }));
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const arcs = g.links.filter((l) => ARC_LABEL[l.kind] && byId.has(l.source) && byId.has(l.target)).map((l) => ({ src: l.source, dst: l.target, type: l.kind }));
  const state = new Map();
  for (const a of arcs) state.set(a.dst, a.type !== "amends" || state.get(a.dst) === "superseded" ? "superseded" : "amended");
  const areas = [...new Set(nodes.filter((n) => n.kind === "folder" && n.depth === 1).map((n) => n.area))].sort();
  return { nodes, byId, arcs, state, areas, links: g.links.filter((l) => l.kind === "contains" || l.kind === "see_also") };
}

// -- the brain form, in world units once the brain's height is known ---------------------------------------------------------------
function inside(poly, x, y) { // poly: flat [x0, y0, x1, y1, ...]
  let c = false;
  for (let i = 0, j = poly.length - 2; i < poly.length; j = i, i += 2) {
    const xi = poly[i], yi = poly[i + 1], xj = poly[j], yj = poly[j + 1];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) c = !c;
  }
  return c;
}
const inBrain = (x, y) => inside(BRAIN.outline[0], x, y) || inside(BRAIN.outline[1], x, y);
const inCore = (x, y) => inside(BRAIN.contour[0], x, y) || inside(BRAIN.contour[3], x, y); // well inside a hemisphere

function dots(polys, step, closed) { // points every `step` along polylines (unit coordinates)
  const out = [];
  for (const p of polys) {
    const n = p.length / 2, segs = closed ? n : n - 1;
    for (let i = 0; i < segs; i++) {
      const x0 = p[2 * i], y0 = p[2 * i + 1], x1 = p[(2 * i + 2) % p.length], y1 = p[(2 * i + 3) % p.length];
      const len = Math.hypot(x1 - x0, y1 - y0), m = Math.max(1, Math.round(len / step));
      for (let s = 0; s < m; s++) out.push(x0 + (x1 - x0) * s / m, y0 + (y1 - y0) * s / m);
    }
  }
  return new Float32Array(out);
}
const FORM = (() => { // the decorative dust of the form, in unit coordinates: outline, contours, folds, and a haze along them
  const outline = dots(BRAIN.outline, 1 / 330, true), contour = dots(BRAIN.contour, 1 / 260, true), traces = dots(BRAIN.traces, 1 / 230, false);
  const r = rng(41), haze = [];
  const pick = [outline, contour, traces];
  for (let i = 0; i < 2600; i++) {
    const src = pick[i % 3], j = Math.floor(r() * src.length / 2) * 2, g = (r() + r() + r() - 1.5) * 0.02;
    haze.push(src[j] + g, src[j + 1] + (r() + r() + r() - 1.5) * 0.02);
  }
  const paths = BRAIN.outline.map((p) => dots([p], 1 / 600, true));
  return { outline, contour, traces, haze: new Float32Array(haze), vias: new Float32Array(BRAIN.vias), paths };
})();

// The places folders settle on: the knots of the form first, then points well inside it; farthest-point picked, in an order that
// sweeps each hemisphere, so the folders of one area sit side by side. The same wiki gets the same places.
function places(count) {
  const cand = [];
  for (let i = 0; i < BRAIN.cells.length; i += 2) if (inCore(BRAIN.cells[i], BRAIN.cells[i + 1])) cand.push([BRAIN.cells[i], BRAIN.cells[i + 1], 1]);
  const r = rng(29);
  for (let tries = 0; cand.length < Math.max(90, count * 3) && tries < 20000; tries++) {
    const x = (r() - .5) * 1.16, y = (r() - .5) * 1.0;
    if (inCore(x, y)) cand.push([x, y, 0]);
  }
  const chosen = [];
  let first = cand.reduce((b, c) => (Math.hypot(c[0] + .3, c[1] + .25) < Math.hypot(b[0] + .3, b[1] + .25) ? c : b), cand[0]);
  chosen.push(first);
  const dmin = cand.map((c) => Math.hypot(c[0] - first[0], c[1] - first[1]));
  while (chosen.length < Math.min(count, cand.length)) {
    let best = -1, bd = -1;
    for (let i = 0; i < cand.length; i++) { const d = dmin[i] * (cand[i][2] ? 1.18 : 1); if (d > bd) { bd = d; best = i; } }
    const c = cand[best]; chosen.push(c);
    for (let i = 0; i < cand.length; i++) dmin[i] = Math.min(dmin[i], Math.hypot(cand[i][0] - c[0], cand[i][1] - c[1]));
  }
  while (chosen.length < count) chosen.push([(r() - .5) * .8, (r() - .5) * .6]); // more folders than places: anywhere inside
  const sweep = (c) => { // left hemisphere top to bottom along its outer side, then the right one bottom to top
    const left = c[0] < 0, a = Math.atan2(c[1], left ? -(c[0] + .29) : c[0] - .29);
    return left ? a : 10 - a;
  };
  return chosen.sort((a, b) => sweep(a) - sweep(b));
}

// `host` gets the canvas (and, when `interactive`, a tooltip). `onOpen(id)` runs on a click on a note, `onFolder(id or null)` on a
// folder or on empty sky; `onView()` after the camera stops; `onUser()` when the visitor moves the camera; `onFrame(dx, dy)` at
// each frame with the camera's drift, for what is laid over the field. `alive: false` draws only on a change (a mini-map).
export function deepField(host, { interactive = true, alive = true, label = "The brain", onOpen = null, onFolder = null, onView = null, onUser = null, onFrame = null } = {}) {
  const canvas = document.createElement("canvas");
  canvas.className = "df-canvas";
  host.prepend(canvas);
  const ctx = canvas.getContext("2d");
  let tip = null;
  if (interactive) {
    canvas.tabIndex = 0;
    canvas.setAttribute("role", "img");
    tip = document.createElement("div"); tip.className = "df-tip"; tip.hidden = true; host.append(tip);
  } else canvas.setAttribute("aria-hidden", "true");

  const M = 24; // the sky is larger than the view by this much on each side: it drifts behind the brain
  let W = 0, H = 0, dpr = 1, sky = null;
  let G = readGraph({ nodes: [], links: [] }), notes = [], folders = [], kids = new Map(), size = new Map(), centres = new Map();
  let gap = 1 / 60, budget = 1, style = {}, hover = null, t = d3.zoomIdentity, moving = false, idle = 0, frame = 0, laid = false, layoutKey = "", anchors = new Map();
  let BH = 900, time = 0, last = 0, drift = [0, 0], avoid = null, avoidAt = 0, avoidRects = [];
  let dust = new Map(), threads = new Map(), wrapCache = new Map();
  const labelState = new Map(); // a label's eased opacity and where it was last placed

  const zoom = d3.zoom().scaleExtent([0.02, 14]).clickDistance(4).filter((e) => interactive && (!e.ctrlKey || e.type === "wheel") && !e.button)
    .on("zoom", (e) => {
      t = e.transform; moving = true; draw();
      if (e.sourceEvent) onUser?.();
      clearTimeout(idle); idle = setTimeout(() => { moving = false; draw(); onView?.(); }, 160);
    });
  const sel = d3.select(canvas).call(zoom).on("dblclick.zoom", null);

  // -- sprites: soft lights drawn as images, so hundreds of them cost little ---------------------------------------------------
  const sprites = new Map();
  function sprite(c, core = .9) {
    const key = c.join(",") + core;
    if (!sprites.has(key)) {
      const s = document.createElement("canvas"); s.width = s.height = 64;
      const g = s.getContext("2d"), gr = g.createRadialGradient(32, 32, 0, 32, 32, 32);
      gr.addColorStop(0, `rgba(255,250,240,${core})`); gr.addColorStop(.18, rgb(c, .55)); gr.addColorStop(.5, rgb(c, .14)); gr.addColorStop(1, rgb(c, 0));
      g.fillStyle = gr; g.fillRect(0, 0, 64, 64);
      sprites.set(key, s);
    }
    return sprites.get(key);
  }

  // -- size and sky ----------------------------------------------------------------------------------------------------
  function resize() {
    const w = host.clientWidth, h = host.clientHeight;
    if (!w || !h || (w === W && h === H)) return false;
    W = w; H = h; dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr);
    canvas.style.width = W + "px"; canvas.style.height = H + "px";
    const SW = W + 2 * M, SH = H + 2 * M;
    sky = document.createElement("canvas"); sky.width = Math.round(SW * dpr); sky.height = Math.round(SH * dpr);
    const s = sky.getContext("2d"); s.scale(dpr, dpr);
    const g = s.createRadialGradient(SW * .55, SH * .45, 0, SW * .55, SH * .45, Math.max(SW, SH) * .75);
    g.addColorStop(0, "#0b1129"); g.addColorStop(.5, "#060a18"); g.addColorStop(1, "#020309");
    s.fillStyle = g; s.fillRect(0, 0, SW, SH);
    const r = rng(7), stars = Math.round(SW * SH / 380);
    for (let i = 0; i < stars; i++) {
      const x = r() * SW, y = r() * SH, z = Math.pow(r(), 3) * 1.3 + .25, c = r(), a = r();
      s.fillStyle = c < .62 ? `rgba(243,234,216,${.12 + a * .35})` : c < .84 ? `rgba(255,138,92,${.1 + a * .3})` : `rgba(143,180,230,${.1 + a * .3})`;
      s.fillRect(x, y, z, z);
    }
    const hz = rng(11);
    for (let i = 0; i < 7; i++) {
      const x = hz() * SW, y = hz() * SH, rr = (.25 + hz() * .35) * Math.max(SW, SH), c = hz() < .55 ? [255, 77, 46] : [60, 90, 170];
      const gg = s.createRadialGradient(x, y, 0, x, y, rr); gg.addColorStop(0, rgb(c, .045)); gg.addColorStop(1, rgb(c, 0));
      s.fillStyle = gg; s.fillRect(0, 0, SW, SH);
    }
    return true;
  }
  const observer = new ResizeObserver(() => { if (resize()) { avoidAt = 0; draw(); onView?.(); } });
  observer.observe(host);
  resize();

  // -- layout: the folders on the places of the brain form, their notes around them (d3-force from a fixed start) -------------
  const parentFolder = (n) => n.kind === "note" ? "/" + n.id.split("/").slice(0, -1).join("/") : n.id.slice(0, n.id.lastIndexOf("/")) || "/";
  function setGraph(g) {
    const before = G.byId;
    G = readGraph(g);
    notes = G.nodes.filter((n) => n.kind === "note");
    folders = G.nodes.filter((n) => n.kind === "folder" && n.id !== "/");
    kids = new Map(G.nodes.filter((n) => n.kind === "folder").map((f) => [f.id, []]));
    for (const n of notes) kids.get(parentFolder(n) === "//" ? "/" : parentFolder(n))?.push(n);
    BH = 760 + 30 * Math.sqrt(notes.length);
    const key = folders.map((f) => f.id).join("|") + "#" + Math.round(BH / 40);
    if (key !== layoutKey) { // folders with notes take places in the brain; the others sit amid what they hold
      layoutKey = key;
      const filled = folders.filter((f) => kids.get(f.id).length);
      const spots = places(filled.length);
      anchors = new Map(filled.map((f, i) => [f.id, [spots[i][0] * BH, spots[i][1] * BH]]));
      for (const f of [...folders].reverse()) {
        if (anchors.has(f.id)) continue;
        const under = [...anchors].filter(([id]) => id.startsWith(f.id + "/")).map(([, p]) => p);
        anchors.set(f.id, under.length ? [under.reduce((s, p) => s + p[0], 0) / under.length, under.reduce((s, p) => s + p[1], 0) / under.length] : [0, 0]);
      }
      anchors.set("/", [0, .44 * BH]); // the root, where the hemispheres meet below
    }
    for (const f of G.nodes.filter((n) => n.kind === "folder")) { const [x, y] = anchors.get(f.id) || [0, 0]; f.fx = f.x = x; f.fy = f.y = y; }
    const fresh = notes.filter((n) => !before.has(n.id));
    notes.forEach((n, i) => {
      const o = before.get(n.id);
      if (o && laid) { n.x = o.x; n.y = o.y; return; }
      const [ax, ay] = anchors.get(parentFolder(n)) || [0, 0], r = 9 * Math.sqrt(i % 40 + .5), a = i * 2.39996;
      n.x = ax + r * Math.cos(a); n.y = ay + r * Math.sin(a);
    });
    const links = G.links.map((l) => ({ ...l }));
    const contain = () => { for (const n of notes) if (!inBrain(n.x / BH, n.y / BH)) { const [ax, ay] = anchors.get(parentFolder(n)) || [0, 0]; n.x += (ax - n.x) * .3; n.y += (ay - n.y) * .3; } };
    const sim = d3.forceSimulation(G.nodes)
      .force("link", d3.forceLink(links).id((d) => d.id)
        .distance((l) => l.kind === "see_also" ? 200 : 16)
        .strength((l) => l.kind === "see_also" ? 0.004 : l.target.kind === "folder" ? 0 : 1.4))
      .force("charge", d3.forceManyBody().strength((d) => d.kind === "folder" ? -260 : -22).distanceMax(BH * .25))
      .force("collide", d3.forceCollide((d) => d.kind === "note" ? 10 : 4))
      .force("contain", contain).stop();
    const warm = laid && fresh.length < notes.length;
    if (warm) sim.alpha(0.25);
    const ticks = warm ? 140 : notes.length > 300 ? 260 : 360;
    for (let i = 0; i < ticks; i++) sim.tick();
    laid = true;
    size = new Map(folders.map((f) => [f.id, 30 + 8 * Math.sqrt(kids.get(f.id).length)]));
    centres = new Map([...kids].map(([id, list]) => [id, list.length ? [list.reduce((s, n) => s + n.x, 0) / list.length, list.reduce((s, n) => s + n.y, 0) / list.length] : anchors.get(id) || [0, 0]]));
    G.see = links.filter((l) => l.kind === "see_also");
    G.tracts = links.filter((l) => l.kind === "contains" && l.target.kind === "folder" && l.source.id !== "/");
    buildDust();
    wrapCache = new Map();
    canvas.setAttribute("aria-label", `${label}: ${notes.length} notes in ${folders.length} folders, ${G.see.length} links, ${G.arcs.length} update arcs. Every note is also listed in the catalogue.`);
    draw();
  }

  // The star dust of each cluster and the points of each filament, made once per layout and grouped by colour, so a frame sets a
  // colour a few times, not once a point. Each cluster's dust turns in three layers at their own speeds (parallax).
  function buildDust() {
    dust = new Map();
    for (const f of folders) {
      const list = kids.get(f.id);
      if (!list.length) continue;
      const r = rng(hash(f.id)), N = Math.min(2600, 240 + list.length * 140), groups = Array.from({ length: 36 }, () => []);
      for (let i = 0; i < N; i++) {
        const ang = r() * 6.283, d = Math.pow(r(), 1.8) * .95, p = r(), s = Math.pow(r(), 2) * 1.6 + .35, al = Math.floor(r() * 4), layer = Math.floor(r() * 3);
        groups[layer * 12 + (p < .62 ? 0 : p < .8 ? 1 : 2) * 4 + al].push(Math.cos(ang) * d, Math.sin(ang) * d, s);
      }
      dust.set(f.id, groups.map((g) => new Float32Array(g)));
    }
    threads = new Map();
    for (const l of G.see) {
      const r = rng(hash(l.source.id + "|" + l.target.id)), groups = Array.from({ length: 8 }, () => []);
      for (let i = 0; i < 520; i++) {
        const u = r(), j = (r() + r() + r() - 1.5) * (r() < .7 ? 2.4 : 9), p = r(), al = Math.floor(r() * 4), s = .35 + Math.pow(r(), 2) * 1.3;
        groups[(p < .5 ? 0 : 4) + al].push(u, j, s);
      }
      threads.set(l, { groups: groups.map((g) => new Float32Array(g)), phase: frac(hash(l.target.id) / 7919), speed: .1 + (hash(l.source.id) % 7) / 60 });
    }
  }

  // -- camera ------------------------------------------------------------------------------------------------------------
  function viewFor(ids, { box = null, pad = 60, maxK = 3.2, scale = 1 } = {}) {
    let pick = ids && ids.length ? ids.map((id) => G.byId.get(id)).filter(Boolean) : null;
    const b = box || { x: 0, y: 0, w: W, h: H };
    let x0, x1, y0, y1;
    if (pick && pick.length) {
      const xs = pick.map((n) => n.x), ys = pick.map((n) => n.y);
      x0 = Math.min(...xs); x1 = Math.max(...xs); y0 = Math.min(...ys); y1 = Math.max(...ys);
    } else { x0 = -.58 * BH; x1 = .58 * BH; y0 = -.52 * BH; y1 = .52 * BH; } // the whole brain
    const k = Math.max(0.02, Math.min(maxK, (b.w - 2 * pad) / Math.max(1, x1 - x0), (b.h - 2 * pad) / Math.max(1, y1 - y0)) * scale);
    return d3.zoomIdentity.translate(b.x + b.w / 2 - k * (x0 + x1) / 2, b.y + b.h / 2 - k * (y0 + y1) / 2).scale(k);
  }
  // Move the camera to frame `ids` (the whole brain when empty) in `box`; `ms` flies there (a jump with reduced motion).
  function go(ids, opt = {}) {
    const to = opt.transform || viewFor(ids, opt);
    sel.interrupt();
    if (!opt.ms || reducedMotion()) { sel.call(zoom.transform, to); return Promise.resolve(); }
    return sel.transition().duration(opt.ms).ease(opt.ease || d3.easeCubicInOut).call(zoom.transform, to).end().catch(() => {});
  }
  function zoomBy(factor, at = null) {
    if (at) sel.call(zoom.scaleBy, factor, at); else sel.call(zoom.scaleBy, factor);
    onUser?.();
  }
  const view = () => ({ x: t.x + drift[0], y: t.y + drift[1], k: t.k });
  const toScreen = (id) => { const n = G.byId.get(id); return n ? [t.x + t.k * n.x, t.y + t.k * n.y] : null; }; // without the drift
  const toWorld = (x, y) => [(x - t.x) / t.k, (y - t.y) / t.k];

  // -- drawing -------------------------------------------------------------------------------------------------------------
  const animated = () => alive && !reducedMotion() && !document.hidden;
  function draw() { if (!frame) frame = requestAnimationFrame(render); }
  const onVisible = () => { if (!document.hidden) draw(); };
  document.addEventListener("visibilitychange", onVisible);
  motionQuery.addEventListener?.("change", draw);
  const tileRaw = (k = t.k) => 7 * Math.pow(k, 1.45) * (style.tile ?? 1);
  const tileSize = () => { const tw = Math.min(240, Math.max(3, tileRaw())); return [tw, tw * 1.3]; };

  function render(now) {
    frame = 0;
    if (!W || !H || !canvas.isConnected) return;
    const t0 = performance.now(), live = animated();
    const dt = live && last ? Math.min(.1, (now - last) / 1000) : 0;
    if (dt) { // a slower machine draws fewer particles: the budget follows the time between frames, aiming at 60 per second
      gap = gap * .92 + dt * .08;
      budget = gap > 1 / 45 ? Math.max(.35, budget * .97) : gap < 1 / 58 ? Math.min(1, budget * 1.01) : budget;
      perf.budget = budget;
    }
    last = live ? now : 0;
    if (live) time += dt;
    drift = live ? [7 * Math.sin(time * .13), 5 * Math.sin(time * .09 + 1.3)] : [0, 0];
    const V = view(), k = V.k, P = (n) => [V.x + k * n.x, V.y + k * n.y];
    const q = (moving ? .5 : 1) * budget;
    const on = (x, y, m = 0) => x > -m && y > -m && x < W + m && y < H + m;
    const hl = new Set(style.highlight || []), dim = Boolean(style.lens) || hl.size > 0;
    const arcFocus = style.arcFocus ? new Set(style.arcFocus) : null, heroes = new Set(style.heroes || []);
    const kfit = Math.min((W * .9) / (1.16 * BH), (H * .9) / (1.04 * BH)), rel = k / kfit;
    const far = 1 - smooth(1.5, 5, rel); // the brain form: strong from far, gone close up
    const breathe = (ph, a = .12) => 1 + (live ? a * Math.sin(time * .7 + ph) : 0);

    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.drawImage(sky, (-M + drift[0] * .35) * dpr, (-M + drift[1] * .35) * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.globalCompositeOperation = "lighter";

    // the brain form: a glow under each hemisphere, then its outline, contours and folds as dotted light, and a haze along them
    if (far > .01 && !style.noForm) {
      const fa = far * (dim ? .55 : 1) * breathe(0, .08);
      for (const sx of [-.29, .29]) {
        const x = V.x + k * sx * BH, y = V.y, r = k * BH * .62, gg = ctx.createRadialGradient(x, y, 0, x, y, r);
        gg.addColorStop(0, rgb([255, 77, 46], .07 * fa)); gg.addColorStop(1, "rgba(255,77,46,0)");
        ctx.fillStyle = gg; ctx.beginPath(); ctx.arc(x, y, r, 0, 7); ctx.fill();
      }
      const layer = (pts, color, a, s) => {
        ctx.fillStyle = rgb(color, a * fa);
        for (let i = 0; i < pts.length; i += 2) { const x = V.x + k * pts[i] * BH, y = V.y + k * pts[i + 1] * BH; if (on(x, y)) ctx.fillRect(x - s / 2, y - s / 2, s, s); }
      };
      layer(FORM.haze, CREAM, .16, 1);
      layer(FORM.traces, [255, 150, 110], .26, 1.1);
      layer(FORM.contour, [255, 100, 70], .32, 1.2);
      layer(FORM.outline, EMBER, .62, 1.4);
      layer(FORM.vias, [255, 220, 200], .5, 2.2);
      if (live) FORM.paths.forEach((p, h) => { // light running round each hemisphere
        for (let j = 0; j < 3; j++) {
          const i = Math.floor(frac(time * .025 + j / 3 + h * .17) * p.length / 2) * 2, x = V.x + k * p[i] * BH, y = V.y + k * p[i + 1] * BH;
          ctx.globalAlpha = .8 * fa; ctx.drawImage(sprite(EMBER), x - 9, y - 9, 18, 18); ctx.globalAlpha = 1;
        }
      });
    }

    // clusters: a breathing nebula in the colour of the area, and its star dust turning in three layers
    for (const f of folders) {
      const list = kids.get(f.id);
      if (!list.length) continue;
      const [cx, cy] = centres.get(f.id), x = V.x + k * cx, y = V.y + k * cy, c = areaColor(G.areas, f.area), h = hash(f.id) % 628 / 100;
      const r = k * size.get(f.id) * (style.nebula ?? 1) * breathe(h, .06);
      if (!on(x, y, r)) continue;
      const lit = !dim || list.some((n) => hl.has(n.id)), a = (lit ? .13 : .05) * breathe(h + 1, .25);
      const gg = ctx.createRadialGradient(x, y, 0, x, y, r);
      gg.addColorStop(0, rgb(c, a * 1.6)); gg.addColorStop(.35, rgb(c, a * .7)); gg.addColorStop(1, rgb(c, 0));
      ctx.fillStyle = gg; ctx.beginPath(); ctx.arc(x, y, r, 0, 7); ctx.fill();
      const groups = dust.get(f.id); if (!groups) continue;
      const share = Math.min(1, (.3 + .7 * smooth(1, 3.2, rel)) * q * Math.min(1, style.dust ?? 1)), boost = Math.sqrt(Math.max(1, style.dust ?? 1));
      for (let L = 0; L < 3; L++) {
        const ang = time * [.012, -.02, .032][L] + h, cs = Math.cos(ang), sn = Math.sin(ang);
        for (let b = 0; b < 12; b++) {
          const arr = groups[L * 12 + b], n = Math.floor(arr.length / 3 * share) * 3;
          if (!n) continue;
          const col = b < 4 ? CREAM : b < 8 ? [255, 138, 92] : c, al = [.18, .36, .58, .82][b % 4] * (lit ? (b < 8 ? .5 : .55) : .12) * boost;
          ctx.fillStyle = rgb(col, Math.min(1, al));
          for (let i = 0; i < n; i += 3) { const px = arr[i], py = arr[i + 1], s = arr[i + 2]; ctx.fillRect(x + (px * cs - py * sn) * r, y + (px * sn + py * cs) * r, s, s); }
        }
      }
    }

    // tracts: a folder to the folders inside it, dotted (the brain's wiring, from the wiki's own tree)
    ctx.setLineDash([1.2, 5]); ctx.lineCap = "round"; ctx.lineWidth = 1;
    for (const l of G.tracts || []) {
      const [x1, y1] = P({ x: centres.get(l.source.id)?.[0] ?? l.source.x, y: centres.get(l.source.id)?.[1] ?? l.source.y }), [x2, y2] = P({ x: centres.get(l.target.id)?.[0] ?? l.target.x, y: centres.get(l.target.id)?.[1] ?? l.target.y });
      if (!on(x1, y1) && !on(x2, y2)) continue;
      ctx.strokeStyle = `rgba(255,120,90,${dim ? .1 : .22})`; ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    }
    ctx.setLineDash([]);

    // See-also filaments: a faint line, points of light along it, and a light travelling along it
    const curve = (a, b, bend, seed) => {
      const [x1, y1] = P(a), [x2, y2] = P(b), mx = (x1 + x2) / 2, my = (y1 + y2) / 2, dx = x2 - x1, dy = y2 - y1, s = (seed % 2 ? 1 : -1) * bend;
      return [x1, y1, mx - dy * s, my + dx * s, x2, y2];
    };
    const at = (c, u) => { const v = 1 - u; return [v * v * c[0] + 2 * v * u * c[2] + u * u * c[4], v * v * c[1] + 2 * v * u * c[3] + u * u * c[5]]; };
    const seen = (c) => on(c[0], c[1]) || on(c[4], c[5]) || on(c[2], c[3]);
    for (const l of G.see || []) {
      const hot = hl.has(l.source.id) && hl.has(l.target.id), fade = hot ? 1 : dim ? .18 : 1;
      const c = curve(l.source, l.target, .14, hash(l.source.id + l.target.id));
      if (!seen(c)) continue;
      ctx.strokeStyle = `rgba(255,90,60,${(hot ? .5 : .1) * fade})`; ctx.lineWidth = hot ? 1.2 : .6;
      ctx.beginPath(); ctx.moveTo(c[0], c[1]); ctx.quadraticCurveTo(c[2], c[3], c[4], c[5]); ctx.stroke();
      const th = threads.get(l); if (!th) continue;
      // points along it by its length on screen, fewer on the dimmed ones; the curve inlined, nothing allocated per point
      const len = Math.hypot(c[4] - c[0], c[5] - c[1]), share = Math.min(1, len / 2.4 / 520) * q * (hot || !dim ? 1 : .3);
      const [x0, y0, x1, y1, x2, y2] = c;
      for (let b = 0; b < 8; b++) {
        const arr = th.groups[b], n = Math.floor(arr.length / 3 * share) * 3;
        if (!n) continue;
        ctx.fillStyle = b < 4 ? `rgba(255,140,100,${(.18 + (b % 4) * .16) * fade})` : `rgba(243,234,216,${(.15 + (b % 4) * .14) * fade})`;
        for (let i = 0; i < n; i += 3) {
          const u = arr[i], v = 1 - u, j = arr[i + 1] * .7, x = v * v * x0 + 2 * v * u * x1 + u * u * x2 + j, y = v * v * y0 + 2 * v * u * y1 + u * u * y2 - j;
          if (x > -4 && y > -4 && x < W + 4 && y < H + 4) ctx.fillRect(x, y, arr[i + 2], arr[i + 2]);
        }
      }
      const [bx, by] = at(c, live ? frac(time * th.speed + th.phase) : .2 + th.phase * .6), bs = hot ? 16 : 11;
      ctx.globalAlpha = (hot ? 1 : .7) * fade; ctx.drawImage(sprite(EMBER), bx - bs / 2, by - bs / 2, bs, bs); ctx.globalAlpha = 1;
    }

    // update arcs: bright chains from the old note to the new one, lights running that way, an arrowhead into the new note
    const labels = [];
    for (const a of G.arcs) {
      const s = G.byId.get(a.src), d = G.byId.get(a.dst), hot = !arcFocus || arcFocus.has(a.src) || arcFocus.has(a.dst);
      const w = (style.lens ? 1 : .55) * (hot ? 1 : .15), c = curve(d, s, .22, hash(a.src + a.dst));
      if (!seen(c)) continue;
      const path = () => { ctx.beginPath(); ctx.moveTo(c[0], c[1]); ctx.quadraticCurveTo(c[2], c[3], c[4], c[5]); };
      path(); ctx.strokeStyle = `rgba(255,77,46,${.22 * w})`; ctx.lineWidth = 10; ctx.stroke();
      path(); ctx.strokeStyle = `rgba(255,95,60,${.55 * w})`; ctx.lineWidth = 3.2; ctx.stroke();
      path(); ctx.strokeStyle = `rgba(255,236,214,${.95 * w})`; ctx.lineWidth = 1.2; ctx.stroke();
      const ph = frac(hash(a.src) / 997);
      for (let j = 0; j < 3; j++) {
        const [x, y] = at(c, live ? frac(time * .28 + j / 3 + ph) : .22 + j * .28);
        ctx.globalAlpha = w; ctx.drawImage(sprite([255, 130, 90], 1), x - 10, y - 10, 20, 20); ctx.globalAlpha = 1;
      }
      const [ax, ay] = at(c, .93), [ex, ey] = at(c, .985);
      ctx.save(); ctx.translate(ex, ey); ctx.rotate(Math.atan2(ey - ay, ex - ax)); ctx.fillStyle = `rgba(255,236,214,${.95 * w})`;
      ctx.beginPath(); ctx.moveTo(2, 0); ctx.lineTo(-8, -4.5); ctx.lineTo(-6, 0); ctx.lineTo(-8, 4.5); ctx.closePath(); ctx.fill(); ctx.restore();
      if (hot) labels.push({ key: "arc:" + a.src + ">" + a.dst, type: a.type, c, stressed: Boolean(style.lens || style.arcLabels) });
    }
    ctx.globalCompositeOperation = "source-over";

    // notes: from far points of light, then paper tiles with the tab of their file type, near readable cards
    const raw = tileRaw(), [tw, th] = tileSize(), tileA = smooth(4.5, 8.5, raw), cardA = smooth(64, 104, tw);
    const tiles = [];
    for (const n of notes) {
      const [x, y] = P(n);
      if (heroes.has(n.id) || !on(x, y, th * 2 + 20)) continue;
      const st = G.state.get(n.id), sup = st === "superseded", amd = st === "amended", h = hash(n.id);
      let alpha = 1;
      if (dim && !hl.has(n.id)) alpha = style.lens && (st || G.arcs.some((a) => a.src === n.id)) ? 1 : .22;
      if (arcFocus && !arcFocus.has(n.id) && !hl.has(n.id)) alpha = Math.min(alpha, .2);
      const twinkle = live ? .78 + .22 * Math.sin(time * (.8 + (h % 7) * .17) + h) : 1;
      const g = Math.max(10, th * 1.7) * (tileA < 1 ? 1.4 : 1);
      ctx.globalAlpha = alpha * twinkle * (sup ? .5 : .85);
      ctx.drawImage(sprite(sup ? [150, 150, 160] : CREAM, sup ? .4 : .9), x - g, y - g, 2 * g, 2 * g);
      if (tileA < 1) { // far: a point with the colour of its kind of file
        ctx.globalAlpha = alpha * (1 - tileA);
        ctx.fillStyle = sup ? "#77716b" : n.format ? tabColor(n.format) : "#f1e9da"; ctx.fillRect(x - 1.5, y - 1.5, 3, 3);
      }
      ctx.globalAlpha = alpha * tileA;
      if (tileA > 0) {
        const px = x - tw / 2, py = y - th / 2;
        ctx.fillStyle = sup ? "#5b5a5c" : "#f1e9da"; ctx.fillRect(px, py, tw, th);
        if (tw > 14 && cardA < 1) { ctx.globalAlpha = alpha * tileA * (1 - cardA); ctx.fillStyle = sup ? "rgba(30,30,36,.35)" : "rgba(38,39,43,.28)"; for (let i = 0; i < 5; i++) ctx.fillRect(px + tw * .14, py + th * (.36 + i * .11), tw * (i === 4 ? .45 : .72), Math.max(.6, th * .025)); ctx.globalAlpha = alpha * tileA; }
        const tabW = cardA > 0 ? tw * (.5 - .22 * cardA) : tw * .5, tabH = cardA > 0 ? th * (.26 - .15 * cardA) : th * .26;
        ctx.fillStyle = sup ? "#77716b" : n.format ? tabColor(n.format) : "#b9b2a4"; ctx.fillRect(px + tw * .92 - tabW, py, tabW, tabH);
        if (tw > 22 && n.format) {
          ctx.fillStyle = "#fbf6ec"; ctx.font = `700 ${Math.round(Math.min(13, tabH * .5))}px "JetBrains Mono", monospace`; ctx.textAlign = "center";
          ctx.fillText(n.format.toUpperCase(), px + tw * .92 - tabW / 2, py + tabH * .68);
        }
        if (cardA > 0) card(n, px, py, tw, th, alpha * tileA * cardA, st);
        if (sup) { ctx.globalAlpha = alpha * tileA * (1 - cardA * .7); ctx.strokeStyle = "#ff4d2e"; ctx.lineWidth = Math.max(1.2, Math.min(3, tw * .08)); ctx.beginPath(); ctx.moveTo(px - 2, py + th + 2); ctx.lineTo(px + tw + 2, py - 2); ctx.stroke(); }
        ctx.globalAlpha = alpha * tileA;
        if (amd) { ctx.strokeStyle = "#f5a524"; ctx.lineWidth = 1.4; ctx.strokeRect(px - 3, py - 3, tw + 6, th + 6); }
        if (hover === n.id) { ctx.strokeStyle = "#fff3e6"; ctx.lineWidth = 1.5; ctx.strokeRect(px - 5, py - 5, tw + 10, th + 10); }
        if (tw > 18) tiles.push([px - 4, py - 4, tw + 8, th + 8]);
      }
      ctx.globalAlpha = 1;
    }

    // reading rings: the notes a search found, numbered in its order
    (style.rings || []).forEach((id, i) => {
      const n = G.byId.get(id); if (!n) return;
      const [x, y] = P(n), r = Math.max(15, th * .95) * breathe(i, .05);
      ctx.strokeStyle = "#ff8a6b"; ctx.lineWidth = 1.6; ctx.shadowColor = "rgba(255,77,46,.9)"; ctx.shadowBlur = 14;
      ctx.beginPath(); ctx.arc(x, y, r, 0, 7); ctx.stroke(); ctx.shadowBlur = 0;
      ctx.fillStyle = "#ff8a6b"; ctx.beginPath(); ctx.arc(x + r * .75, y - r * .75, 9, 0, 7); ctx.fill();
      ctx.fillStyle = "#1a0f0c"; ctx.font = '700 10px "JetBrains Mono", monospace'; ctx.textAlign = "center"; ctx.fillText(String(i + 1), x + r * .75, y - r * .75 + 3.5);
    });

    drawLabels(labels, tiles, P, tw, th, rel, dim, hl, live ? dt : 1);
    onFrame?.(drift[0], drift[1]);
    const ms = performance.now() - t0;
    perf.frames++; perf.ms += ms; perf.max = Math.max(perf.max, ms);
    if (live && !frame) frame = requestAnimationFrame(render); // one loop, even when the frame asked for another draw
  }

  // A near card: folder, title, date, and its state as a stamp, faded in over the tile as the camera comes close.
  function card(n, px, py, tw, th, a, st) {
    ctx.globalAlpha = a; ctx.textAlign = "left";
    const pad = tw * .09, fs = Math.max(8, Math.min(17, tw * .082)), folder = n.id.split("/").slice(-2, -1)[0] || "";
    ctx.fillStyle = st === "superseded" ? "#cfc8bd" : "#6b6760"; ctx.font = `500 ${Math.max(6.5, fs * .55)}px "JetBrains Mono", monospace`;
    ctx.fillText(folder.toUpperCase().slice(0, Math.floor(tw * .62 / (fs * .36))), px + pad, py + th * .085);
    const key = n.id + "@" + Math.round(fs * 2);
    if (!wrapCache.has(key)) {
      ctx.font = `600 ${fs}px Georgia, "Times New Roman", serif`;
      const words = String(n.label || n.id).split(/\s+/), lines = [], max = tw - 2 * pad;
      let line = "";
      for (const w of words) { const next = line ? line + " " + w : w; if (ctx.measureText(next).width > max && line) { lines.push(line); line = w; } else line = next; }
      if (line) lines.push(line);
      wrapCache.set(key, lines);
    }
    const lines = wrapCache.get(key), room = Math.max(1, Math.floor((th * .5) / (fs * 1.22)));
    ctx.fillStyle = st === "superseded" ? "#d9d2c6" : "#26272b"; ctx.font = `600 ${fs}px Georgia, "Times New Roman", serif`;
    lines.slice(0, room).forEach((l, i) => ctx.fillText(i === room - 1 && lines.length > room ? l.replace(/\s*\S*$/, "") + " …" : l, px + pad, py + th * .2 + fs * (1 + i * 1.22)));
    if (st === "superseded") { ctx.strokeStyle = "rgba(255,77,46,.9)"; ctx.lineWidth = Math.max(1, fs * .08); const y = py + th * .2 + fs * .65; ctx.beginPath(); ctx.moveTo(px + pad, y); ctx.lineTo(px + tw - pad, y); ctx.stroke(); }
    const ss = Math.max(6.5, fs * .58);
    if (n.updated) { ctx.fillStyle = st === "superseded" ? "#cfc8bd" : "#6b6760"; ctx.font = `500 ${ss}px "JetBrains Mono", monospace`; ctx.fillText("updated " + n.updated, px + pad, py + th * .76); }
    const into = G.arcs.filter((x) => x.dst === n.id), stamp = st === "superseded" ? (into.some((x) => x.type === "withdraws") ? "WITHDRAWN" : "REPLACED") : st === "amended" ? "AMENDED" : G.arcs.some((x) => x.src === n.id) ? "IN FORCE" : "";
    if (stamp) {
      ctx.font = `700 ${ss}px "JetBrains Mono", monospace`;
      const w = ctx.measureText(stamp).width + ss * 1.4, h = ss * 1.9, y = py + th * .84, col = stamp === "IN FORCE" ? "#3f8a5e" : stamp === "AMENDED" ? "#c98a12" : "#d0402a";
      ctx.fillStyle = "rgba(10,13,24,.9)"; ctx.fillRect(px + pad, y, w, h); ctx.strokeStyle = col; ctx.lineWidth = 1; ctx.strokeRect(px + pad, y, w, h);
      ctx.fillStyle = stamp === "IN FORCE" ? "#7fd49a" : stamp === "AMENDED" ? "#ffc35c" : "#ff9a7a"; ctx.fillText(stamp, px + pad + ss * .7, y + h * .7);
    }
    ctx.globalAlpha = 1;
  }

  // Labels: arc labels first, then the areas, then the folders inside them; each takes the first place that meets no card, panel,
  // tile or other label, or waits unseen; each fades in and out, and with the zoom.
  function obstacles() {
    if (!avoid) return [];
    const now = performance.now();
    if (now - avoidAt > 400) {
      avoidAt = now;
      const box = canvas.getBoundingClientRect();
      avoidRects = avoid().map((r) => [r.left - box.left - 6, r.top - box.top - 6, r.width + 12, r.height + 12]);
    }
    return avoidRects;
  }
  function drawLabels(arcLabels, tiles, P, tw, th, rel, dim, hl, dt) {
    const taken = [...obstacles()], want = [];
    const hit = (r) => r[0] < 0 || r[1] < 0 || r[0] + r[2] > W || r[1] + r[3] > H || taken.some((b) => r[0] < b[0] + b[2] && b[0] < r[0] + r[2] && r[1] < b[1] + b[3] && b[1] < r[1] + r[3]);
    ctx.font = '600 10px "JetBrains Mono", monospace';
    const arcShow = smooth(40, 80, tw);
    for (const L of arcLabels) {
      const target = L.stressed ? 1 : arcShow;
      if (target < .02) { want.push({ key: L.key, target: 0 }); continue; }
      const text = ARC_LABEL[L.type], w = ctx.measureText(text).width + 14, at = (u) => { const v = 1 - u, c = L.c; return [v * v * c[0] + 2 * v * u * c[2] + u * u * c[4], v * v * c[1] + 2 * v * u * c[3] + u * u * c[5]]; };
      let spot = null;
      for (const [u, oy] of [[.5, 0], [.38, 0], [.62, 0], [.5, -22], [.5, 22], [.28, 0], [.72, 0]]) {
        const [x, y] = at(u), r = [x - w / 2, y + oy - 9, w, 18];
        if (!hit(r.concat()) && !tiles.some((b) => r[0] < b[0] + b[2] && b[0] < r[0] + r[2] && r[1] < b[1] + b[3] && b[1] < r[1] + r[3])) { spot = { x, y: y + oy, r }; break; }
      }
      if (spot) taken.push(spot.r);
      want.push({ key: L.key, target: spot ? target : 0, spot, draw: (a, s) => {
        ctx.globalAlpha = a; ctx.fillStyle = "rgba(10,13,24,.92)"; ctx.strokeStyle = L.type === "amends" ? "#f5a524" : "#ff6a45"; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.roundRect(s.x - w / 2, s.y - 9, w, 18, 9); ctx.fill(); ctx.stroke();
        ctx.fillStyle = L.type === "amends" ? "#ffc35c" : "#ff9a7a"; ctx.textAlign = "center"; ctx.fillText(text, s.x, s.y + 3.5);
      } });
    }
    if (!style.hideFolders) {
      taken.push(...tiles);
      const order = [...folders].filter((f) => kids.get(f.id).length || f.depth === 1).sort((a, b) => a.depth - b.depth);
      for (const f of order) {
        const list = kids.get(f.id), all = list.length ? list : notes.filter((n) => n.id.startsWith(f.id.slice(1) + "/"));
        if (!all.length) continue;
        const show = (f.depth === 1 ? smooth(.3, .6, rel) : smooth(1.2, 2.2, rel)) * (1 - smooth(140, 220, tw)); // areas named once the brain has room
        if (show < .02) { want.push({ key: f.id, target: 0 }); continue; }
        const lit = !dim || all.some((n) => hl.has(n.id)), size = f.depth > 1 ? 10 : 11.5;
        ctx.font = `500 ${size}px "JetBrains Mono", monospace`; ctx.letterSpacing = f.depth > 1 ? "2px" : "3px";
        const text = f.label.toUpperCase(), w = ctx.measureText(text).width;
        const cx = all.reduce((s, n) => s + n.x, 0) / all.length, top = Math.min(...all.map((n) => n.y)), bottom = Math.max(...all.map((n) => n.y));
        let spot = null;
        for (const [wy, oy] of [[top, -th * .6 - 14], [bottom, th * .6 + 18], [top, -th * .6 - 32]]) {
          const [x, y] = P({ x: cx, y: wy }), r = [x - w / 2 - 4, y + oy - 11, w + 8, 15];
          if (!hit(r)) { spot = { x, y: y + oy, r }; break; }
        }
        if (spot) taken.push(spot.r);
        const color = rgb(areaColor(G.areas, f.area).map((v) => Math.round(v * .5 + 243 * .5)), lit ? .85 : .35);
        want.push({ key: f.id, target: spot ? show : 0, spot, draw: (a, s) => {
          ctx.globalAlpha = a; ctx.font = `500 ${size}px "JetBrains Mono", monospace`; ctx.letterSpacing = f.depth > 1 ? "2px" : "3px"; ctx.textAlign = "center";
          ctx.fillStyle = color; ctx.shadowColor = "rgba(3,5,12,.95)"; ctx.shadowBlur = 6; ctx.fillText(text, s.x, s.y); ctx.shadowBlur = 0; ctx.letterSpacing = "0px";
        } });
      }
      ctx.letterSpacing = "0px";
    }
    const ease = Math.min(1, dt * 7);
    for (const L of want) {
      const s = labelState.get(L.key) || { a: 0, spot: null, draw: null };
      if (L.spot) { s.spot = L.spot; s.draw = L.draw; }
      s.a += (L.target - s.a) * ease;
      labelState.set(L.key, s);
      if (s.a > .02 && s.spot && s.draw) s.draw(s.a, s.spot);
    }
    ctx.globalAlpha = 1;
  }

  // -- pointer and keys ----------------------------------------------------------------------------------------------------
  function hit(x, y) { // the note under a point, else the folder whose cluster holds it
    const [tw, th] = tileSize(), V = view(), r = Math.max(6, tw / 2 + 4);
    let best = null, bd = Infinity;
    for (const n of notes) {
      const dx = Math.abs(V.x + V.k * n.x - x), dy = Math.abs(V.y + V.k * n.y - y);
      if (dx < r && dy < Math.max(6, th / 2 + 4) && dx + dy < bd) { best = n; bd = dx + dy; }
    }
    if (best) return best;
    for (const f of folders) {
      if (!kids.get(f.id).length) continue;
      const [cx, cy] = centres.get(f.id), rr = V.k * size.get(f.id) * .6;
      if (Math.hypot(V.x + V.k * cx - x, V.y + V.k * cy - y) < Math.max(14, rr)) return f;
    }
    return null;
  }
  function showTip(n, x, y) {
    if (!tip) return;
    if (!n) { tip.hidden = true; return; }
    const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
    if (n.kind === "note") {
      const st = G.state.get(n.id), by = G.arcs.filter((a) => a.dst === n.id).map((a) => `${ARC_LABEL[a.type].toLowerCase()} ${esc(G.byId.get(a.src)?.label)}`);
      tip.innerHTML = `<b>${esc(n.label)}</b>${n.summary ? `<span>${esc(n.summary)}</span>` : ""}${st ? `<em class="${st}">${st === "superseded" ? "Superseded" : "Amended"}: ${by.join("; ")}</em>` : ""}<small>${n.format ? esc(n.format.toUpperCase()) + " · " : ""}${esc(n.id)}</small>`;
    } else tip.innerHTML = `<b>${esc(n.id)}</b>${n.description ? `<span>${esc(n.description)}</span>` : ""}<small>${n.notes} notes · double-click to zoom in</small>`;
    tip.hidden = false;
    const w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.min(x + 16, W - w - 8) + "px"; tip.style.top = (y + 16 + h > H ? y - h - 12 : y + 16) + "px";
  }
  const point = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  function zoomInto(n, x, y) { // a cluster fills the view, a note comes close enough to read, the sky zooms in where it was clicked
    if (n?.kind === "folder") return go(kids.get(n.id).map((m) => m.id), { ms: 750, pad: 90, maxK: 4.2 }).then(() => onUser?.());
    if (n?.kind === "note") return go([n.id], { ms: 750, maxK: 6.2 }).then(() => onUser?.());
    if (reducedMotion()) return zoomBy(2, [x, y]);
    sel.transition().duration(400).call(zoom.scaleBy, 2, [x, y]); onUser?.();
  }
  let clickTimer = 0;
  if (interactive) {
    canvas.addEventListener("pointermove", (e) => {
      if (e.buttons) { showTip(null); return; }
      const [x, y] = point(e), n = hit(x, y), id = n?.kind === "note" ? n.id : null;
      canvas.style.cursor = n ? "pointer" : "grab";
      if (id !== hover) { hover = id; draw(); }
      showTip(n, x, y);
    });
    canvas.addEventListener("pointerleave", () => { hover = null; showTip(null); draw(); });
    canvas.addEventListener("click", (e) => { // waits a moment: a second click makes it a double click
      const [x, y] = point(e), n = hit(x, y);
      clearTimeout(clickTimer);
      clickTimer = setTimeout(() => { if (n?.kind === "note") onOpen?.(n.id); else onFolder?.(n ? n.id : null); }, 240);
    });
    canvas.addEventListener("dblclick", (e) => { clearTimeout(clickTimer); const [x, y] = point(e); zoomInto(hit(x, y), x, y); });
    canvas.addEventListener("keydown", (e) => {
      const step = 70, keys = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
      if (keys[e.key]) { e.preventDefault(); e.stopPropagation(); sel.call(zoom.translateBy, keys[e.key][0] / t.k, keys[e.key][1] / t.k); onUser?.(); }
      else if (e.key === "+" || e.key === "=") { e.preventDefault(); e.stopPropagation(); zoomBy(1.3); }
      else if (e.key === "-" || e.key === "_") { e.preventDefault(); e.stopPropagation(); zoomBy(1 / 1.3); }
      else if (e.key === "0" || e.key === "Home") { e.preventDefault(); e.stopPropagation(); go(null, { ms: 500 }); }
    });
  }

  return {
    canvas, setGraph, go, zoomBy, viewFor, toScreen, toWorld,
    get graph() { return G; }, get notes() { return notes; }, get folders() { return folders; },
    get transform() { return t; }, get width() { return W; }, get height() { return H; }, get drift() { return drift; },
    set(next) { style = next || {}; draw(); },
    // `fn()` lists the elements laid over the field (panels, cards): labels keep clear of them.
    avoid(fn) { avoid = fn; avoidAt = 0; draw(); },
    redraw: draw,
    destroy() {
      observer.disconnect(); sel.interrupt(); sel.on(".zoom", null); clearTimeout(idle); clearTimeout(clickTimer);
      document.removeEventListener("visibilitychange", onVisible); motionQuery.removeEventListener?.("change", draw);
      if (frame) cancelAnimationFrame(frame); frame = 0; canvas.remove(); tip?.remove();
    },
  };
}
