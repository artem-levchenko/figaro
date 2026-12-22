"""`figaro snap` and `figaro diff`: what changed in a layer since it was snapped.

`snap` keeps how a layer and everything in it look now: a JSON file on this computer,
`<state folder>/snapshots/<file key>/<node id>.json` (the state folder is bridge_exec.STATE_DIR's,
FIGARO_STATE_DIR moves it). Nothing is written to Figma. One snapshot per layer, at most
KEEP_PER_FILE per file, none older than KEEP_DAYS. `diff` reads the layer again and compares.
`figaro done` snaps by itself the top-level frames that hold what the agent changed (after_done).

The script that reads the layers only reads, so it runs as a quick script, and it needs nothing
from the plugin's code, so it works with any build. It does not walk into an instance: what an
instance changes is its component, its properties and its overrides (`instance.overrides`, read
field by field, next to the component's own layer for what they replaced).

The comparison (compare) takes two trees of that script and returns the layers that differ, with
their changes in words. A colour or a number bound to a variable or a style is shown by the
token's name, and a change of the token is told apart from a change of the token's value.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import sys
import time
from pathlib import Path

import figma_links

STATE_DIR = Path(os.environ.get("FIGARO_STATE_DIR") or Path.home() / ".cache" / "figaro")
VERSION = 1            # of the file; another one is not read
MAX_LAYERS = 20000     # a layer with more is refused: snap the frames inside it
KEEP_PER_FILE = 60
KEEP_DAYS = 90
DONE_FRAMES = 10       # `done` keeps at most this many frames
DONE_LAYERS = 2000     # and none with more layers than this: more take longer than its budget
DONE_QUEUE = 1.0       # seconds it waits for the file
DONE_RUN = 2.3         # seconds the script may take on the bridge
DONE_BUDGET = 2000     # ms after which the script starts no more layers; before DONE_RUN, so it can still answer
DONE_WAIT = 3.0        # seconds `done` waits for all of it: the older snapshots and the read
DONE_LEAST = 0.5       # with less of them left, nothing is sent: a read given up midway holds the file
PRINT_MAX = 60         # layers `diff` prints without --all
TOL = 0.02             # px and degrees: a smaller difference is rounding
SHARE_TOL = 0.0005     # the same for a share of 1: an opacity, an alpha, a gradient's stops
SHARES = ("opacity", "alpha", "a", "at", "turn")  # the keys of a paint or an effect that hold shares
_ID = re.compile(r'"id":"([^"\\]*)"')  # every id a snapshot file names
_clock = time.monotonic

WHO = "these may be the designer's changes or another agent's: Figaro can't tell who made them"


# ─── the script ───────────────────────────────────────────────────────────

# The body of an async function in the plugin, with `figma` and `h`; it only reads.
_SCRIPT = r"""
const job = __JOB__;
// A script before may have left this on, and then a hidden layer inside an instance can't even
// be named: off for this whole read, and back as it was at its end.
const skipping = figma.skipInvisibleInstanceChildren;
figma.skipInvisibleInstanceChildren = false;
try {
const started = Date.now();
const LATE = {};
const late = () => job.budget !== null && Date.now() - started > job.budget;
const check = () => { h.ck(); if (late()) throw LATE; };
const r = (v) => Math.round(v * 10000) / 10000;
const safe = (f) => { try { return f(); } catch (e) { return undefined; } };
const mixed = (v) => v === figma.mixed;
const hex = (c) => "#" + [c.r, c.g, c.b].map((v) => Math.round(v * 255).toString(16).padStart(2, "0")).join("");

const varNames = new Map(), styleNames = new Map();
const alias = async (a) => {
  const id = a && a.id;
  if (!id) return undefined;
  if (!varNames.has(id)) {
    let name = id;
    try { const v = await figma.variables.getVariableByIdAsync(id); if (v) name = v.name; } catch (e) { h.ck(); }
    varNames.set(id, name);
  }
  return { id, name: varNames.get(id) };
};
const style = async (id) => {
  if (typeof id !== "string" || !id) return undefined;
  if (!styleNames.has(id)) {
    let name = id;
    try { const s = await figma.getStyleByIdAsync(id); if (s) name = s.name; } catch (e) { h.ck(); }
    styleNames.set(id, name);
  }
  return { id, name: styleNames.get(id) };
};
const paint = async (p) => {
  const o = { type: p.type };
  if (p.type === "SOLID") o.color = hex(p.color);
  if (p.opacity !== undefined && p.opacity !== 1) o.opacity = r(p.opacity);
  if (p.blendMode && p.blendMode !== "NORMAL") o.blend = p.blendMode;
  if (p.gradientStops) {
    o.stops = [];
    for (const s of p.gradientStops) {
      const x = { at: r(s.position), color: hex(s.color) };
      if (s.color.a !== undefined && s.color.a !== 1) x.a = r(s.color.a);
      const v = s.boundVariables && (await alias(s.boundVariables.color));
      if (v) x.var = v;
      o.stops.push(x);
    }
    if (p.gradientTransform) o.turn = p.gradientTransform.map((row) => row.map(r));
  }
  if (p.type === "IMAGE" || p.type === "VIDEO") {
    o.image = p.imageHash || p.videoHash || null;
    o.scaleMode = p.scaleMode;
  }
  const v = p.boundVariables && (await alias(p.boundVariables.color));
  if (v) o.var = v;
  return o;
};
const paints = async (list) => {
  if (!Array.isArray(list)) return mixed(list) ? "mixed" : undefined;
  const got = [];
  for (const p of list) if (p.visible !== false) got.push(await paint(p));
  return got.length ? got : undefined;
};
const effects = async (list) => {
  if (!Array.isArray(list)) return undefined;
  const got = [];
  for (const e of list) {
    if (e.visible === false) continue;
    const x = { type: e.type };
    if (e.radius) x.radius = r(e.radius);
    if (e.spread) x.spread = r(e.spread);
    if (e.offset) x.offset = [r(e.offset.x), r(e.offset.y)];
    if (e.color) {
      x.color = hex(e.color);
      if (e.color.a !== undefined && e.color.a !== 1) x.alpha = r(e.color.a);
    }
    for (const k of Object.keys(e.boundVariables || {})) {
      const v = await alias(e.boundVariables[k]);
      if (v) (x.vars || (x.vars = {}))[k] = v;
    }
    got.push(x);
  }
  return got.length ? got : undefined;
};
const boundVars = async (bv) => {
  const o = {};
  for (const k of Object.keys(bv || {})) {
    if (["fills", "strokes", "effects", "layoutGrids", "componentProperties", "textRangeFills"].includes(k)) continue;
    const v = await alias(Array.isArray(bv[k]) ? bv[k][0] : bv[k]);
    if (v) o[k] = v;
  }
  return Object.keys(o).length ? o : undefined;
};
const four = (all, a, b, c, d) => (mixed(all) ? [a, b, c, d] : [all, all, all, all])
  .map((v) => (typeof v === "number" ? r(v) : 0));
const measure = (v) => !v ? undefined : v.unit === "AUTO" ? "auto" : r(v.value) + (v.unit === "PERCENT" ? "%" : "px");

const SEGMENT = ["fontName", "fontSize", "lineHeight", "letterSpacing", "textCase", "textDecoration",
  "fills", "textStyleId", "fillStyleId", "boundVariables"];
const segment = async (s, length) => {
  const x = { n: length };
  if (s.fontName && !mixed(s.fontName)) x.font = s.fontName.family + " " + s.fontName.style;
  if (typeof s.fontSize === "number") x.size = r(s.fontSize);
  if (s.lineHeight && !mixed(s.lineHeight)) x.lineHeight = measure(s.lineHeight);
  if (s.letterSpacing && !mixed(s.letterSpacing)) x.letterSpacing = measure(s.letterSpacing);
  if (s.textCase && !mixed(s.textCase) && s.textCase !== "ORIGINAL") x.case = s.textCase;
  if (s.textDecoration && !mixed(s.textDecoration) && s.textDecoration !== "NONE") x.decoration = s.textDecoration;
  const f = await paints(s.fills);
  if (f && f !== "mixed") x.fills = f;
  const ts = await style(s.textStyleId), fs = await style(s.fillStyleId);
  if (ts) x.textStyle = ts;
  if (fs) x.fillStyle = fs;
  const v = await boundVars(s.boundVariables);
  if (v) x.vars = v;
  return x;
};
const textOf = async (n) => {
  const o = { chars: n.characters, align: n.textAlignHorizontal, valign: n.textAlignVertical,
              resize: n.textAutoResize, segs: [] };
  const segs = n.getStyledTextSegments(SEGMENT);
  if (segs.length) for (const s of segs) o.segs.push(await segment(s, s.characters.length));
  else o.segs.push(await segment(n, 0));
  return o;
};

const mains = new Map();  // an instance's id -> its main component, or null
const mainOf = async (n) => {
  if (!mains.has(n.id)) {
    let main = null;
    try { main = await n.getMainComponentAsync(); } catch (e) { h.ck(); }
    mains.set(n.id, main);
  }
  return mains.get(n.id);
};

// What an instance is: its main component, that one's set and its properties.
const componentOf = async (n) => {
  const o = {};
  const main = await mainOf(n);
  if (main) {
    o.main = { id: main.id, name: main.name };
    const set = main.parent && main.parent.type === "COMPONENT_SET" ? main.parent : null;
    if (set) o.set = { id: set.id, name: set.name };
  }
  const props = safe(() => n.componentProperties) || {};
  o.props = {};
  for (const k of Object.keys(props)) {
    const p = props[k];
    const x = { v: p.value };
    if (p.type === "INSTANCE_SWAP") {
      const c = safe(() => figma.getNodeById(p.value));
      x.id = p.value;
      x.v = c ? c.name : p.value;
    }
    const v = p.boundVariables && (await alias(p.boundVariables.value));
    if (v) x.var = v;
    o.props[k] = x;
  }
  return { o, main };
};

// Every instance inside a layer, the hidden ones too.
const found = new Map();
const instancesIn = (n) => {
  if (!found.has(n.id)) found.set(n.id, safe(() => n.findAllWithCriteria({ types: ["INSTANCE"] })) || []);
  return found.get(n.id);
};
// Figma lists no swap or variant switch of a nested instance in `overrides`, so what each one
// is gets recorded, by id. `path`: the names below `root`; `up`: the nested instance it is in;
// `ref`: the property of the instance around it that swaps it.
const nestedOf = async (root, own) => {
  const got = {};
  for (const c of instancesIn(root)) {
    check();
    const path = [];
    let up = null;
    for (let p = c; p && p.id !== root.id; p = p.parent) {
      path.unshift(p.name);
      if (!up && p !== c && p.type === "INSTANCE") up = p.id;
    }
    const { o, main } = await componentOf(c);
    const x = Object.assign({ path }, o);
    if (up) x.up = up;
    const ref = safe(() => c.componentPropertyReferences.mainComponent);
    if (ref) x.ref = ref;
    if (own && main) {
      const inside = await nestedIn(main);
      if (inside) x.own = inside;
    }
    got[c.id] = x;
  }
  return Object.keys(got).length ? got : undefined;
};
const nestedIns = new Map();  // a main component's id -> the instances it has inside
const nestedIn = async (main) => {
  if (!nestedIns.has(main.id)) {
    let got;
    try { got = await nestedOf(main, false); } catch (e) { if (e === LATE) throw e; h.ck(); }
    nestedIns.set(main.id, got && Object.values(got));
  }
  return nestedIns.get(main.id);
};

const owns = new Map();  // a main component's id -> the component's own values, its insides aside
const instanceOf = async (n) => {
  const { o, main } = await componentOf(n);
  if (main && job.own) {
    try {
      if (!owns.has(main.id)) owns.set(main.id, await state(main));
      o.own = owns.get(main.id);
    } catch (e) { h.ck(); }
  }
  return o;
};

const state = async (n) => {
  const o = { id: n.id, name: n.name, type: n.type };
  if (n.visible === false) o.visible = false;
  if ("x" in n) { o.x = r(n.x); o.y = r(n.y); }
  if ("width" in n) { o.w = r(n.width); o.h = r(n.height); }
  const rot = safe(() => n.rotation);
  if (rot) o.rot = r(rot);
  if ("opacity" in n && n.opacity !== 1) o.opacity = r(n.opacity);
  const blend = safe(() => n.blendMode);
  if (blend && blend !== "PASS_THROUGH") o.blend = blend;
  if ("cornerRadius" in n) {
    const radius = four(n.cornerRadius, n.topLeftRadius, n.topRightRadius, n.bottomRightRadius, n.bottomLeftRadius);
    if (radius.some(Boolean)) o.radius = radius;
  }
  if (n.clipsContent) o.clip = true;
  if (n.type !== "TEXT") {
    const fills = await paints(safe(() => n.fills));
    if (fills) o.fills = fills;
    const fillStyle = await style(safe(() => n.fillStyleId));
    if (fillStyle) o.fillStyle = fillStyle;
  }
  const strokes = await paints(safe(() => n.strokes));
  if (strokes) {
    o.strokes = strokes;
    o.strokeWeight = four(n.strokeWeight, n.strokeTopWeight, n.strokeRightWeight, n.strokeBottomWeight, n.strokeLeftWeight);
    o.strokeAlign = n.strokeAlign;
  }
  const strokeStyle = await style(safe(() => n.strokeStyleId));
  if (strokeStyle) o.strokeStyle = strokeStyle;
  const fx = await effects(safe(() => n.effects));
  if (fx) o.effects = fx;
  const effectStyle = await style(safe(() => n.effectStyleId));
  if (effectStyle) o.effectStyle = effectStyle;
  if (n.layoutMode && n.layoutMode !== "NONE") {
    const al = { mode: n.layoutMode, pad: [n.paddingTop, n.paddingRight, n.paddingBottom, n.paddingLeft] };
    if (n.layoutMode === "GRID") {
      Object.assign(al, { rows: n.gridRowCount, cols: n.gridColumnCount, gap: n.gridRowGap, crossGap: n.gridColumnGap });
    } else {
      al.wrap = n.layoutWrap === "WRAP";
      al.gap = n.itemSpacing;
      if (al.wrap) al.crossGap = n.counterAxisSpacing;
      al.main = n.primaryAxisAlignItems;
      al.cross = n.counterAxisAlignItems;
    }
    o.al = al;
  }
  const sh = safe(() => n.layoutSizingHorizontal), sv = safe(() => n.layoutSizingVertical);
  if (sh && sv) o.sizing = [sh, sv];
  if ("minWidth" in n) {
    const mm = [n.minWidth, n.maxWidth, n.minHeight, n.maxHeight];
    if (mm.some((v) => v !== null && v !== undefined)) o.minmax = mm;
  }
  if (n.layoutPositioning === "ABSOLUTE") o.abs = true;
  const p = n.parent;
  if (p && p.layoutMode && p.layoutMode !== "NONE" && !o.abs) o.flow = true;
  const con = safe(() => n.constraints);
  if (con) o.con = [con.horizontal, con.vertical];
  const vars = await boundVars(safe(() => n.boundVariables));
  if (vars) o.vars = vars;
  if (n.type === "TEXT") o.text = await textOf(n);
  if (n.type === "INSTANCE") o.inst = await instanceOf(n);
  return o;
};

// The component's own layer an override replaces: "I12:3;4:5" -> "4:5", a deeper one "I4:5;6:7".
const baseId = (id) => {
  const parts = id.slice(1).split(";");
  return parts.length < 2 ? null : parts.length === 2 ? parts[1] : "I" + parts.slice(1).join(";");
};
const within = (n, root) => {
  for (let p = n; p; p = p.parent) if (p.id === root.id) return true;
  return false;
};
// By id, and only a layer of that component: an id of another file may name anything here.
const layerById = async (id, instance, type) => {
  const main = id && (await mainOf(instance));
  const n = main && safe(() => figma.getNodeById(id));
  return n && n.type === type && within(n, main) ? n : null;
};
const childLists = new Map();  // a layer's id -> its children: every read builds an array
const childrenOf = (n) => {
  if (!childLists.has(n.id)) childLists.set(n.id, safe(() => n.children) || []);
  return childLists.get(n.id);
};
// A library's component keeps the ids of its own file after the ";", and nothing is found by
// those. Its layer is then the one at the place `layer` has in `outer`, taken only when it is
// surely that one: as many siblings, the same type and name at every step (but a name set
// here, or a text's, which follows its characters), and every instance on the way of the same
// component. `overridden`: {a layer's id: the fields overridden there}.
const atSamePlace = async (outer, layer, overridden) => {
  const chain = [];
  for (let p = layer; p && p.id !== outer.id; p = p.parent) chain.unshift(p);
  let mine = outer, theirs = await mainOf(outer);
  for (const n of chain) {
    if (!theirs) return null;
    const siblings = childrenOf(mine), twins = childrenOf(theirs);
    const twin = siblings.length === twins.length ? twins[siblings.findIndex((c) => c.id === n.id)] : null;
    if (!twin || twin.type !== n.type) return null;
    const fields = overridden.get(n.id) || [];
    if (twin.name !== n.name && !fields.includes("name") &&
        !(n.type === "TEXT" && fields.includes("characters") && twin.autoRename !== false)) return null;
    if (n.type === "INSTANCE") {
      const a = await mainOf(n), b = await mainOf(twin);
      if (!a || !b || a.id !== b.id) return null;
    }
    mine = n;
    theirs = twin;
  }
  return theirs;
};
const overridesOf = async (n) => {
  const got = {};
  const list = safe(() => n.overrides) || [];
  const overridden = new Map(list.map((ov) => [ov.id, ov.overriddenFields]));
  for (const ov of list) {
    check();
    if (ov.id === n.id) continue;  // the instance's own fields are compared as its own
    const layer = safe(() => figma.getNodeById(ov.id));
    if (!layer) continue;
    const path = [];
    for (let p = layer; p && p.id !== n.id; p = p.parent) path.unshift(p.name);
    let up = null;  // the nearest nested instance above it
    for (let p = layer.parent; p && !up && p.id !== n.id; p = p.parent) if (p.type === "INSTANCE") up = p;
    // the component's own layer; after a swap in between, the one of the component it has now
    let base = await layerById(baseId(ov.id), n, layer.type);
    if (!base && up && ov.id.startsWith(up.id + ";")) {
      const rest = ov.id.slice(up.id.length + 1);
      base = await layerById(rest.includes(";") ? "I" + rest : rest, up, layer.type);
    }
    if (!base) base = await atSamePlace(n, layer, overridden);
    const x = { path, fields: ov.overriddenFields, state: await state(layer) };
    if (up) x.up = up.id;
    if (base) x.base = await state(base);
    got[ov.id] = x;
  }
  return Object.keys(got).length ? got : undefined;
};
const inside = (n) => (n.type === "INSTANCE" || !("children" in n) ? [] : n.children);
const walk = async (n) => {
  check();
  const o = await state(n);
  if (n.type === "INSTANCE") {
    const over = await overridesOf(n);
    if (over) o.inst.over = over;
    const nested = await nestedOf(n, job.own);
    if (nested) o.inst.nested = nested;
    if (job.own && safe(() => instancesIn(n).length)) {
      const main = await mainOf(n);  // itself: a library's may not be found by its id
      const inside = main && (await nestedIn(main));
      if (inside) o.inst.ownNested = inside;
    }
  } else if ("children" in n) {
    o.kids = [];
    for (const c of n.children) o.kids.push(await walk(c));
  }
  return o;
};
// `deep`: with the instances inside an instance, which are read one by one.
const size = (n, max, deep) => {
  let total = 0;
  const stack = [n];
  while (stack.length && total <= max) {
    check();
    const c = stack.pop();
    total++;
    if (deep && c.type === "INSTANCE") total += instancesIn(c).length;
    for (const k of inside(c)) stack.push(k);
  }
  return total;
};

const pageOf = (n) => { let p = n; while (p && p.type !== "PAGE") p = p.parent; return p; };
const topLevel = (page, out) => {
  for (const c of page.children) {
    h.ck();
    out.push(c);
    if (c.type === "SECTION") topLevel(c, out);
  }
  return out;
};
// The frame a changed layer belongs to: the child of a page or of a section above it.
const frameOf = (n) => {
  let c = n;
  while (c.parent && c.parent.type !== "PAGE" && c.parent.type !== "SECTION") c = c.parent;
  return c.parent && c.type !== "SECTION" && c.type !== "PAGE" ? c : null;
};

const errors = [], targets = [], seen = new Set();
const add = (n) => { if (n && !seen.has(n.id)) { seen.add(n.id); targets.push(n); } };
const find = async (id) => {
  if (id === "sel") return figma.currentPage.selection.slice();
  return [await h.resolve(id)];
};
const marked = new Set();  // the pages a named layer lies on
for (const id of job.ids) {
  h.ck();
  let found = [], why = "nothing is selected in Figma";
  try { found = await find(id); } catch (e) { h.ck(); why = String((e && e.message) || e); }
  if (!found.length || !found[0] || !pageOf(found[0])) {
    if (!job.frames) errors.push({ id, gone: true, error: found[0] ? id + " is on no page: it was deleted" : why });
    continue;
  }
  for (const n of found) {
    if (n.type !== "PAGE") marked.add(pageOf(n).id);
    if (job.frames) add(frameOf(n));
    else if (n.type === "PAGE" && job.expand) for (const c of topLevel(n, [])) add(c.type === "SECTION" ? null : c);
    else add(n);
  }
}
// The pages whose top-level layers the reports may not have named: those count as changed
// too, after the named ones. `job.pages`: {id: true to read it though a named layer is on it}.
for (const id of Object.keys(job.pages)) {
  h.ck();
  if (!job.pages[id] && marked.has(id)) continue;
  let page = null;
  try { page = await h.resolve(id); } catch (e) { h.ck(); }  // deleted since
  if (!page || page.type !== "PAGE") continue;
  try {
    if (typeof page.loadAsync === "function") await page.loadAsync();
    for (const c of topLevel(page, [])) add(c.type === "SECTION" ? null : c);
  } catch (e) { h.ck(); errors.push({ id, name: page.name, error: String((e && e.message) || e) }); }
}
for (const id of job.also) {
  h.ck();
  try {
    const n = await h.resolve(id);
    if (n && pageOf(n)) add(n);
    else errors.push({ id, gone: true });
  } catch (e) { h.ck(); errors.push({ id, gone: true }); }
}
const kept = job.maxRoots === null ? targets : targets.slice(0, job.maxRoots);
// Each layer is read for itself: one that fails or runs out of time doesn't lose the others.
const results = new Array(kept.length), pageTops = {}, sized = [];
const failed = (n, e) => {
  const why = String((e && e.message) || e);  // the plugin's own deadline says "aborted: …"
  return Object.assign({ id: n.id, name: n.name, type: n.type },
    e === LATE || why.startsWith("aborted:") ? { late: true } : { error: why });
};
for (const [i, n] of kept.entries()) {
  // A page is only named, its tree is not read: `diff` compares its top-level layers.
  if (n.type === "PAGE") { results[i] = { id: n.id, name: n.name, type: n.type }; continue; }
  try {
    const layers = size(n, job.max, true);
    if (layers > job.max) results[i] = { id: n.id, name: n.name, type: n.type, over: true };
    else sized.push([layers, i, n]);
  } catch (e) { results[i] = failed(n, e); }
}
sized.sort((a, b) => a[0] - b[0]);  // the small ones first: a big one can't take their time
for (const [, i, n] of sized) {
  try {
    check();
    const page = pageOf(n);
    const chain = [];
    for (let p = n.parent; p && p.type !== "PAGE" && p.type !== "DOCUMENT"; p = p.parent) {
      chain.push({ id: p.id, name: p.name, type: p.type });
    }
    const parent = n.parent ? { id: n.parent.id, name: n.parent.name, type: n.parent.type } : null;
    if (!pageTops[page.id]) pageTops[page.id] = topLevel(page, []).map((c) => c.id);
    results[i] = {
      id: n.id, name: n.name, type: n.type, page: { id: page.id, name: page.name }, parent, chain,
      top: !!parent && (parent.type === "PAGE" || parent.type === "SECTION"),
      tree: await walk(n),
    };
  } catch (e) { results[i] = failed(n, e); }
}
const counts = {};
for (const id of job.count) {
  try { counts[id] = size(await h.resolve(id), job.max) - 1; } catch (e) { h.ck(); }
}
return { fileKey: figma.fileKey || null, file: figma.root.name, results: results.concat(errors),
         more: targets.length - kept.length, pageTops, counts };
} finally { figma.skipInvisibleInstanceChildren = skipping; }
"""

# A page's top-level layers (children of the page and of its sections), read only.
_PAGE = r"""
const page = __PAGE__;
if (typeof page.loadAsync === "function") await page.loadAsync();
const top = [];
const list = (parent) => {
  for (const c of parent.children) {
    h.ck();
    top.push({ id: c.id, name: c.name, type: c.type, parent: parent.id });
    if (c.type === "SECTION") list(c);
  }
};
list(page);
return { fileKey: figma.fileKey || null, file: figma.root.name, page: { id: page.id, name: page.name }, top };
"""


def read_code(ids, frames=False, also=(), expand=False, max_layers=MAX_LAYERS, max_roots=None,
              budget=None, count=(), own=False, pages=None):
    """The script that reads the layers. `ids`: layer ids or `sel` / `page`. `frames`: they are
    changed layers, and their top-level frames are read; `also`: read as they are too. `expand`:
    a page becomes its top-level layers; else a page is only named, without a tree. `count`:
    layers to count the insides of. `own`: read each instance's main component too, for what a
    swap brings by itself (`diff`). `pages`: {page id: whether to read it though one of `ids` is
    on it}, with `frames`."""
    job = {"ids": list(ids), "frames": frames, "also": list(also), "expand": expand,
           "max": max_layers, "maxRoots": max_roots, "budget": budget, "count": list(count), "own": own,
           "pages": dict(pages or {})}
    return _SCRIPT.replace("__JOB__", json.dumps(job))


def page_code(page_id=None):
    """The script that lists the top-level layers of a page: the open one, or `page_id`'s."""
    page = "figma.currentPage" if page_id is None else f"await h.resolve({json.dumps(page_id)})"
    return _PAGE.replace("__PAGE__", page)


# ─── the files ────────────────────────────────────────────────────────────

def _safe(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(text).replace(":", "-").replace(";", "_"))


def file_id(file_key, file_name):
    """What a file's snapshots are kept under: its key; without one (or with what is no Figma
    key, which must not become a path), its name and a hash of the name."""
    if file_key and figma_links.FILE_KEY.match(file_key):
        return file_key
    import hashlib
    name = str(file_name)
    digest = hashlib.sha1(name.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    return f"name-{_safe(name)[:60]}-{digest}"


def folder(fid):
    return STATE_DIR / "snapshots" / fid


def path_of(fid, node_id):
    return folder(fid) / f"{_safe(node_id)}.json"


def _private(path):
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def record(result, fid_file, how, by, page_top, now=None):
    """The snapshot of one layer from the script's answer. `fid_file`: (file key, file name)."""
    return {"version": VERSION, "taken": time.time() if now is None else now, "how": how, "by": by,
            "file": fid_file[1], "fileKey": fid_file[0], "node": result["id"], "page": result.get("page"),
            "parent": result.get("parent"), "top": bool(result.get("top")), "pageTop": page_top or [],
            "tree": result["tree"]}


def save(fid, records):
    """Write the snapshots, each in one replace, then clean up."""
    _private(STATE_DIR / "snapshots")
    _private(folder(fid))
    written = []
    for r in records:
        path = path_of(fid, r["node"])
        part = path.with_name(f"{path.name}.{os.getpid()}.part")
        try:
            fd = os.open(str(part), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")))
            try:
                os.chmod(part, 0o600)
            except OSError:
                pass
            os.replace(part, path)
        except BaseException:  # a full disk, Ctrl+C: no half a file is left behind
            try:
                part.unlink()
            except OSError:
                pass
            raise
        written.append(path)
    prune(fid, written)


def prune(fid, written=(), now=None):
    """Snapshots older than KEEP_DAYS go, in every file; this file keeps its newest
    KEEP_PER_FILE, the ones just written first."""
    now = time.time() if now is None else now
    root = STATE_DIR / "snapshots"
    for sub in list(root.glob("*")) if root.is_dir() else []:
        for path in list(sub.glob("*")):
            try:
                if now - path.stat().st_mtime > KEEP_DAYS * 86400:
                    path.unlink()
            except OSError:
                pass
        if sub.name != fid:
            try:
                sub.rmdir()  # only an empty one goes
            except OSError:
                pass
    mine = []
    for path in folder(fid).glob("*.json"):
        try:
            mine.append((path in written, path.stat().st_mtime, path.name, path))
        except OSError:
            pass
    for _, _, _, path in sorted(mine, reverse=True)[KEEP_PER_FILE:]:
        try:
            path.unlink()
        except OSError:
            pass


def _valid(r):
    return (isinstance(r, dict) and r.get("version") == VERSION and isinstance(r.get("tree"), dict)
            and isinstance(r["tree"].get("id"), str) and isinstance(r.get("taken"), (int, float))
            and isinstance(r.get("node"), str))


def _parse(path, text):
    try:
        r = json.loads(text)
    except (ValueError, RecursionError):
        r = None
    if not _valid(r):
        return None, f"the snapshot {path} is broken"
    return r, None


def load_path(path):
    """(snapshot, None), (None, None) when there is none, or (None, why) when the file
    is not one this Figaro can read."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeDecodeError) as e:
        return None, f"the snapshot {path} can't be read ({e})"
    return _parse(path, text)


def load(fid, node_id):
    return load_path(path_of(fid, node_id))


def load_all(fid):
    """Every readable snapshot of the file, and why each of the others isn't."""
    records, broken = [], []
    for path in sorted(folder(fid).glob("*.json")):
        r, why = load_path(path)
        if r:
            records.append(r)
        elif why:
            broken.append(why)
    return records, broken


def _walk(tree):
    """(layer, its parent or None, the names from the top) of every layer of a snapshot's
    tree, parents first, siblings in their order."""
    stack = [(tree, None, [tree.get("name")])]
    while stack:
        n, parent, path = stack.pop()
        yield n, parent, path
        stack.extend((c, n, path + [c.get("name")]) for c in reversed(n.get("kids") or []))


def _ids(tree):
    return (n["id"] for n, _, _ in _walk(tree))


def subtree(tree, node_id):
    """(node, its parent node or None) in a snapshot's tree; (None, None) when it isn't there."""
    return next(((n, parent) for n, parent, _ in _walk(tree) if n["id"] == node_id), (None, None))


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _named(text):
    return _ID.findall(text)


def holding(fid, ids, until=None):
    """(the layers whose snapshot has one of `ids` inside or is one of them, whether every
    snapshot was looked at). One pass over each file's text, and only a file that names one is
    parsed; the newest first, none after `until` on _clock."""
    ids = set(ids)
    roots = []
    for path in sorted(folder(fid).glob("*.json"), key=_mtime, reverse=True) if ids else []:
        if until is not None and _clock() >= until:
            return roots, False
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if ids.isdisjoint(_named(text)):
            continue
        r, _ = _parse(path, text)
        if r and not ids.isdisjoint(_ids(r["tree"])):
            roots.append(r["node"])
    return roots, True


def find_inside(fid, node_id):
    """The newest snapshot whose tree has this layer, or None."""
    for r in sorted(load_all(fid)[0], key=lambda r: r["taken"], reverse=True):
        if node_id in _ids(r["tree"]):
            return r
    return None


# ─── the comparison ───────────────────────────────────────────────────────

GROUPISH = ("GROUP", "BOOLEAN_OPERATION")
ALIGN = {"MIN": "start", "MAX": "end", "CENTER": "center", "SPACE_BETWEEN": "space between",
         "BASELINE": "baseline"}
CON_H = {"MIN": "left", "MAX": "right", "CENTER": "center", "STRETCH": "left and right", "SCALE": "scale"}
CON_V = {"MIN": "top", "MAX": "bottom", "CENTER": "center", "STRETCH": "top and bottom", "SCALE": "scale"}
MINMAX = (("min width", "minWidth"), ("max width", "maxWidth"),
          ("min height", "minHeight"), ("max height", "maxHeight"))
RADII = ("topLeftRadius", "topRightRadius", "bottomRightRadius", "bottomLeftRadius")
PADS = ("paddingTop", "paddingRight", "paddingBottom", "paddingLeft")
WEIGHTS = ("strokeTopWeight", "strokeRightWeight", "strokeBottomWeight", "strokeLeftWeight")


def same(a, b, tol=TOL):
    """Equal, numbers within rounding: `tol`, and SHARE_TOL under the keys of SHARES."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) < tol - 1e-9
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k], SHARE_TOL if k in SHARES else tol) for k in a)
    return a == b


def num(v):
    if v is None:
        return "none"
    if isinstance(v, bool):
        return "true" if v else "false"
    if not isinstance(v, (int, float)):
        return str(v)
    text = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def quote(text, around=0):
    """A text in quotes, cut to 60 characters; `around` is where the part worth showing begins."""
    text = str(text).replace("\n", "⏎")
    if len(text) > 60:
        start = max(0, min(around - 20, len(text) - 60))
        text = ("…" if start else "") + text[start:start + 60] + ("…" if start + 60 < len(text) else "")
    return f'"{text}"'


def change(prop, before, after, text):
    return {"prop": prop, "from": before, "to": after, "text": text}


class Side:
    """One value of a property: `ids` of the tokens behind it (variables, a style; None where a
    part of it has none), `sig` to compare by (numbers within `tol`), `label` (the token's
    name, else the value) and `value` as text. For a list of paints or effects: its `style`,
    and `has`, whether there is anything."""

    def __init__(self, ids, sig, label, value, tol=TOL, style=None, has=True):
        self.ids, self.sig, self.label, self.value = tuple(ids), sig, label, value
        self.tol, self.style, self.has = tol, style, has


def tokened(prop, a, b):
    """The change from one Side to another, or None. A new token is "fill A → B"; the same token
    with another value is "fill A: value x → y"."""
    if a.ids == b.ids and same(a.sig, b.sig, a.tol):
        return None
    if a.ids == b.ids and any(a.ids):
        what = f"value {a.value} → {b.value}" if a.value != b.value else "value changed"
        return change(prop, a.value, b.value, f"{prop} {b.label}: {what}")
    if a.label != b.label:
        return change(prop, a.label, b.label, f"{prop} {a.label} → {b.label}")
    if a.value != b.value:
        return change(prop, a.value, b.value, f"{prop} {a.value} → {b.value}")
    if a.ids != b.ids:
        return change(prop, a.label, b.label, f"{prop} {a.label}: now another variable or style of that name")
    return change(prop, a.value, b.value, f"{prop} {a.label} changed")


def _number(value, var):
    text = num(value)
    return Side((var["id"] if var else None,), value, var["name"] if var else text, text)


def _collapse(parts):
    """CSS's shorthand: all one, two pairs, or all four."""
    if len(set(parts)) == 1:
        return parts[0]
    if parts[0] == parts[2] and parts[1] == parts[3]:
        return f"{parts[0]} {parts[1]}"
    return " ".join(parts)


def _four(values, var_list):
    values = list(values or [0, 0, 0, 0])
    return Side([v["id"] if v else None for v in var_list], values,
                _collapse([v["name"] if v else num(x) for x, v in zip(values, var_list)]),
                _collapse([num(x) for x in values]))


def _paint_value(p):
    kind = p.get("type", "")
    if kind == "SOLID":
        out = p.get("color", "?")
    elif kind.startswith("GRADIENT"):
        stops = ", ".join(s["var"]["name"] if s.get("var") else s["color"] for s in p.get("stops") or [])
        out = f"{kind.split('_', 1)[-1].lower()} gradient({stops})"
    else:
        out = kind.lower()
    if p.get("opacity") is not None:
        out += f" {num(p['opacity'] * 100)}%"
    if p.get("blend"):
        out += f" {p['blend'].lower()}"
    return out


def _paint_side(paints, style):
    paints = paints if isinstance(paints, list) else []
    has = bool(paints or style)
    sig = [{k: v for k, v in p.items() if k != "var"} for p in paints]
    for p in sig:  # a stop's token is in its own id; its name may change without the paint changing
        if p.get("stops"):
            p["stops"] = [dict(s, var=s["var"]["id"]) if s.get("var") else s for s in p["stops"]]
    value = ", ".join(_paint_value(p) for p in paints) or "none"
    if style:
        return Side((style["id"],), sig, style["name"], value, style=style, has=has)
    label = ", ".join(p["var"]["name"] if p.get("var") else _paint_value(p) for p in paints) or "none"
    return Side([p["var"]["id"] if p.get("var") else None for p in paints], sig, label, value, has=has)


def _listed(prop, a, b, extra=""):
    """The change of a list that can have a style (fills, strokes, effects): added, removed,
    another style, a new value of the same one, else as any tokened value."""
    if b.has and not a.has:
        return change(prop, None, b.label, f"{prop} added: {b.label}{extra}")
    if a.has and not b.has:
        return change(prop, a.label, None, f"{prop} removed (was {a.label})")
    if not (a.style or b.style):
        return tokened(prop, a, b)
    if (a.style or {}).get("id") != (b.style or {}).get("id"):
        return change(prop, a.label, b.label, f"{prop} style {a.label} → {b.label}")
    c = tokened(f"{prop} style", a, b)
    return c and dict(c, prop=prop)


def paints_change(prop, a, a_style, b, b_style, extra=""):
    """A change of a fill or stroke list, with its style."""
    if a == "mixed" or b == "mixed":
        return None if a == b else change(prop, str(a), str(b), f"{prop} changed (mixed)")
    return _listed(prop, _paint_side(a, a_style), _paint_side(b, b_style), extra)


def _effect(e):
    name = e.get("type", "").replace("_", " ").lower()
    out = [name]
    v = e.get("vars") or {}
    if v.get("color"):
        out.append(v["color"]["name"])
    elif e.get("color"):
        alpha = e.get("alpha")
        out.append(e["color"] + (f" {num(alpha * 100)}%" if alpha is not None else ""))
    if e.get("offset"):
        out.append("offset " + " ".join(num(x) for x in e["offset"]))
    blur = "" if name.endswith("blur") else "blur "  # "layer blur 4", "drop shadow … blur 8"
    for key, word in (("radius", blur), ("spread", "spread ")):
        if v.get(key):
            out.append(f"{word}{v[key]['name']}")
        elif e.get(key):
            out.append(f"{word}{num(e[key])}")
    return " ".join(out)


def _effect_side(effects, style):
    effects = effects or []
    has = bool(effects or style)
    ids, sig, values = [], [], []
    for e in effects:
        v = e.get("vars") or {}
        ids.extend(v[k]["id"] for k in sorted(v))
        sig.append({k: x for k, x in e.items() if k != "vars"})
        values.append(_effect(dict(e, vars={})))
    value = ", ".join(values) or "none"
    if style:
        return Side((style["id"],), sig, style["name"], value, style=style, has=has)
    label = ", ".join(_effect(e) for e in effects) or "none"
    return Side(ids or [None] * len(effects), sig, label, value, has=has)


# ─── text ─────────────────────────────────────────────────────────────────

_TEXT_ATTRS = ("font", "size", "lineHeight", "letterSpacing", "case", "decoration")
_ATTR_WORDS = {"lineHeight": "line height", "letterSpacing": "letter spacing"}
_ATTR_VARS = {"font": ("fontStyle", "fontWeight", "fontFamily"), "size": ("fontSize",),
              "lineHeight": ("lineHeight",), "letterSpacing": ("letterSpacing",)}
_ATTR_DEFAULT = {"case": "original", "decoration": "none"}


def _attr_side(seg, attr):
    value = seg.get(attr, _ATTR_DEFAULT.get(attr))
    text = num(value)
    if attr in ("case", "decoration"):
        text = text.lower().replace("_", " ")
    bound = seg.get("vars") or {}
    var = next((bound[k] for k in _ATTR_VARS.get(attr, ()) if k in bound), None)
    return Side((var["id"] if var else None,), value, var["name"] if var else text, text)


def _fill_side(seg):
    return _paint_side(seg.get("fills"), seg.get("fillStyle"))


def _style_side(seg):
    style = seg.get("textStyle")
    name = style["name"] if style else "none"
    return Side((style["id"] if style else None,), style["id"] if style else None, name, name)


def _units(chars):
    return chars.encode("utf-16-le", "surrogatepass")


def _piece(chars, start, end):
    """Characters `start` to `end` as Figma counts them (UTF-16 units)."""
    return _units(chars)[start * 2:end * 2].decode("utf-16-le", "ignore")


def _runs(segs, side):
    out, at = [], 0
    for s in segs:
        n = s.get("n") or 0
        out.append((at, at + n, side(s), s))
        at += n
    return out


def _distinct(runs):
    seen = []
    for run in runs:
        if not any(run[2].ids == s.ids and same(run[2].sig, s.sig) for s in seen):
            seen.append(run[2])
    return seen


def _pairs(a, b):
    """The ranges two run lists share, as (start, end, run of a, run of b)."""
    i = j = 0
    while i < len(a) and j < len(b):
        start, end = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if end > start:
            yield start, end, a[i], b[j]
        if a[i][1] <= b[j][1]:
            i += 1
        else:
            j += 1


def _attr_change(word, a, b, chars, chars_same, side, one=tokened):
    """What an attribute of the text's segments changed from `a` to `b`."""
    ra, rb = _runs(a, side), _runs(b, side)
    ua, ub = _distinct(ra), _distinct(rb)
    if len(ua) == 1 and len(ub) == 1:
        return one(word, ua[0], ub[0])
    if chars_same:
        places = []  # [start, end, change]: neighbours with the same change are one place
        for start, end, x, y in _pairs(ra, rb):
            c = one(word, x[2], y[2])
            if not c:
                continue
            if places and places[-1][1] == start and places[-1][2]["text"] == c["text"]:
                places[-1][1] = end
            else:
                places.append([start, end, c])
        if not places:
            return None
        start, end, c = places[0]
        more = f" (+{len(places) - 1} more place{'s' if len(places) > 2 else ''})" if len(places) > 1 else ""
        return dict(c, text=f"{c['text']} on {quote(_piece(chars, start, end))}{more}")
    if len(ua) == len(ub) and all(any(x.ids == y.ids and same(x.sig, y.sig) for y in ub) for x in ua):
        return None
    before = ", ".join(dict.fromkeys(s.label for s in ua))
    after = ", ".join(dict.fromkeys(s.label for s in ub))
    return change(word, before, after, f"{word} {'mixed (' + before + ')' if len(ua) > 1 else before} → "
                                       f"{'mixed (' + after + ')' if len(ub) > 1 else after}")


def text_changes(a, b):
    out = []
    if a.get("chars") != b.get("chars"):
        x, y = a.get("chars") or "", b.get("chars") or ""
        first = next((i for i, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y)))
        out.append(change("text", x, y, f"text {quote(x, first)} → {quote(y, first)}"))
    for key, word in (("align", "align"), ("valign", "vertical align"), ("resize", "auto-resize")):
        if a.get(key) != b.get(key):
            x, y = (str(v.get(key) or "none").lower().replace("_", " ") for v in (a, b))
            out.append(change(word, x, y, f"{word} {x} → {y}"))
    sa, sb = a.get("segs") or [], b.get("segs") or []
    chars, chars_same = b.get("chars") or "", a.get("chars") == b.get("chars")
    styles = _attr_change("text style", sa, sb, chars, chars_same, _style_side)
    if styles:
        out.append(styles)
    # With the same text style, what differs in it is a change of the style's value; with another
    # one, font and size follow the style and aren't told again.
    ids = {(s.get("textStyle") or {}).get("id") for s in sa + sb}
    name = (sb[0].get("textStyle") or {}).get("name") if len(ids) == 1 and None not in ids else None
    for attr in _TEXT_ATTRS:
        if styles and attr in ("font", "size", "lineHeight", "letterSpacing"):
            continue
        c = _attr_change(_ATTR_WORDS.get(attr, attr), sa, sb, chars, chars_same,
                         lambda s, attr=attr: _attr_side(s, attr))
        if c:
            if attr == "size":
                c = dict(c, prop="font size")  # "size" is the layer's
            if name and attr in ("font", "size", "lineHeight", "letterSpacing"):
                c = dict(c, text=f"text style {name}: {c['text']}")
            out.append(c)
    fill = _attr_change("fill", sa, sb, chars, chars_same, _fill_side, _listed)
    if fill:
        out.append(fill)
    return out


# ─── instances ────────────────────────────────────────────────────────────

def _component(inst):
    main, group = inst.get("main"), inst.get("set")
    if not main:
        return "none"
    return f"{group['name']} / {main['name']}" if group else main["name"]


def _prop_side(p):
    if not p:
        return Side((None,), None, "none", "none")
    v = p.get("v")
    text = json.dumps(v, ensure_ascii=False) if isinstance(v, str) else num(v)
    var = p.get("var")
    return Side((var["id"] if var else None,), p.get("id", v), var["name"] if var else text, text)


def instance_changes(a, b):
    group = lambda i: (i.get("set") or i.get("main") or {}).get("id")  # noqa: E731
    if group(a) != group(b):
        x, y = _component(a), _component(b)
        return [change("component", x, y, f"component {x} → {y}")]
    out = []
    pa, pb = a.get("props") or {}, b.get("props") or {}
    for key in list(dict.fromkeys(list(pa) + list(pb))):
        word = key.split("#", 1)[0]
        c = tokened(word, _prop_side(pa.get(key)), _prop_side(pb.get(key)))
        if c:
            out.append(c)
    if not out and (a.get("main") or {}).get("id") != (b.get("main") or {}).get("id"):
        x, y = _component(a), _component(b)
        out.append(change("component", x, y, f"component {x} → {y}"))
    return out


# ─── one layer ────────────────────────────────────────────────────────────

def node_changes(a, b, pos=True, size=True, only=None):
    """What changed in one layer between two readings, its insides aside. `pos`, `size`: compare
    them. `only`: the groups to compare (an instance override), None for all."""
    out = []
    want = lambda group: only is None or group in only  # noqa: E731
    va, vb = a.get("vars") or {}, b.get("vars") or {}

    def add(c):
        if c:
            out.append(c)

    def number(word, x, xv, y, yv):
        add(tokened(word, _number(x, xv), _number(y, yv)))

    if want("name") and a.get("name") != b.get("name"):
        add(change("name", a.get("name"), b.get("name"),
                   f"renamed {quote(a.get('name'))} → {quote(b.get('name'))}"))
    if a.get("type") != b.get("type"):
        add(change("type", a.get("type"), b.get("type"), f"type {a.get('type')} → {b.get('type')}"))
    if want("visible"):
        shown = a.get("visible", True), b.get("visible", True)
        if (va.get("visible") or {}).get("id") != (vb.get("visible") or {}).get("id"):
            number("visibility", shown[0], va.get("visible"), shown[1], vb.get("visible"))
        elif shown[0] != shown[1]:
            add(change("visible", shown[0], shown[1], "shown" if shown[1] else "hidden"))
    if pos and "x" in a and "x" in b and not (same(a["x"], b["x"]) and same(a["y"], b["y"])):
        x, y = f"{num(a['x'])}, {num(a['y'])}", f"{num(b['x'])}, {num(b['y'])}"
        add(change("position", x, y, f"moved {x} → {y}"))
    if want("size") and "w" in a and "w" in b:
        sizing = b.get("sizing") or ["FIXED", "FIXED"]
        resize = (b.get("text") or {}).get("resize")
        # a layer that hugs or fills, and a text that sizes itself, follow their content or parent
        free = [size and sizing[0] not in ("HUG", "FILL") and resize != "WIDTH_AND_HEIGHT",
                size and sizing[1] not in ("HUG", "FILL") and resize not in ("WIDTH_AND_HEIGHT", "HEIGHT")]
        differ = [free[i] and not same(a[k], b[k]) for i, k in enumerate(("w", "h"))]
        tokens = [(va.get(k), vb.get(k)) for k in ("width", "height")]
        rebound = [(x or {}).get("id") != (y or {}).get("id") for x, y in tokens]
        if any(rebound) or any(d and (x or y) for d, (x, y) in zip(differ, tokens)):
            for i, (k, word) in enumerate((("w", "width"), ("h", "height"))):
                if rebound[i] or differ[i]:
                    number(word, a[k], tokens[i][0], b[k], tokens[i][1])
        elif any(differ):
            x, y = f"{num(a['w'])}×{num(a['h'])}", f"{num(b['w'])}×{num(b['h'])}"
            add(change("size", x, y, f"size {x} → {y}"))
    if want("rot") and not same(a.get("rot", 0), b.get("rot", 0)):
        x, y = num(a.get("rot", 0)) + "°", num(b.get("rot", 0)) + "°"
        add(change("rotation", x, y, f"rotation {x} → {y}"))
    if want("opacity"):
        x, y = a.get("opacity", 1), b.get("opacity", 1)
        sx, sy = f"{num(x * 100)}%", f"{num(y * 100)}%"
        av, bv = va.get("opacity"), vb.get("opacity")
        add(tokened("opacity", Side((av["id"] if av else None,), x, av["name"] if av else sx, sx, tol=SHARE_TOL),
                    Side((bv["id"] if bv else None,), y, bv["name"] if bv else sy, sy, tol=SHARE_TOL)))
    if want("blend") and a.get("blend", "PASS_THROUGH") != b.get("blend", "PASS_THROUGH"):
        x, y = (v.get("blend", "PASS_THROUGH").lower().replace("_", " ") for v in (a, b))
        add(change("blend mode", x, y, f"blend mode {x} → {y}"))
    if want("radius"):
        add(tokened("radius", _four(a.get("radius"), [va.get(k) for k in RADII]),
                    _four(b.get("radius"), [vb.get(k) for k in RADII])))
    if want("clip") and bool(a.get("clip")) != bool(b.get("clip")):
        add(change("clip", bool(a.get("clip")), bool(b.get("clip")),
                   "clips content" if b.get("clip") else "no longer clips content"))
    if want("fills") and b.get("type") != "TEXT":
        add(paints_change("fill", a.get("fills"), a.get("fillStyle"), b.get("fills"), b.get("fillStyle")))
    if want("strokes"):
        weights = lambda n, v: _four(n.get("strokeWeight"), [v.get(k) or v.get("strokeWeight")  # noqa: E731
                                                             for k in WEIGHTS])
        extra = f" ({weights(b, vb).label}px, {str(b.get('strokeAlign', '')).lower()})"
        add(paints_change("stroke", a.get("strokes"), a.get("strokeStyle"), b.get("strokes"),
                          b.get("strokeStyle"), extra))
        if a.get("strokes") and b.get("strokes"):
            add(tokened("stroke weight", weights(a, va), weights(b, vb)))
            if a.get("strokeAlign") != b.get("strokeAlign"):
                x, y = str(a.get("strokeAlign")).lower(), str(b.get("strokeAlign")).lower()
                add(change("stroke align", x, y, f"stroke align {x} → {y}"))
    if want("effects"):
        add(_listed("effect", _effect_side(a.get("effects"), a.get("effectStyle")),
                    _effect_side(b.get("effects"), b.get("effectStyle"))))
    if want("al"):
        out.extend(_layout_changes(a.get("al"), b.get("al"), va, vb))
    if want("sizing"):
        x, y = a.get("sizing"), b.get("sizing")
        if x and y and x != y:
            x, y = "×".join(x).lower(), "×".join(y).lower()
            add(change("sizing", x, y, f"sizing {x} → {y}"))
        ma, mb = a.get("minmax") or [None] * 4, b.get("minmax") or [None] * 4
        for i, (word, key) in enumerate(MINMAX):
            number(word, ma[i], va.get(key), mb[i], vb.get(key))
    if want("abs") and bool(a.get("abs")) != bool(b.get("abs")):
        add(change("absolute position", bool(a.get("abs")), bool(b.get("abs")),
                   "now placed by hand (absolute)" if b.get("abs") else "back in the auto layout"))
    if want("con") and a.get("con") and b.get("con") and a["con"] != b["con"]:
        x, y = (f"{CON_H.get(c[0], c[0])} / {CON_V.get(c[1], c[1])}" for c in (a["con"], b["con"]))
        add(change("constraints", x, y, f"constraints {x} → {y}"))
    if want("text") and a.get("text") and b.get("text"):
        x, y = va.get("characters"), vb.get("characters")
        if (x or {}).get("id") != (y or {}).get("id"):
            x, y = ((v or {}).get("name", "none") for v in (x, y))
            add(change("text variable", x, y, f"text variable {x} → {y}"))
        out.extend(text_changes(a["text"], b["text"]))
    if want("inst") and a.get("inst") is not None and b.get("inst") is not None:
        if _swapped(a, b) and b["inst"].get("own"):
            out = _beyond(out, b["inst"]["own"], b, size=size, only=only)
        out.extend(instance_changes(a["inst"], b["inst"]))
    return out


def _swapped(a, b):
    """Whether an instance has another main component now: a swap, or another variant."""
    x, y = ((v.get("inst") or {}).get("main") or {} for v in (a, b))
    return x.get("id") != y.get("id")


# A change of one of these counts as the layer's own when one of those differs from the component.
_GOES_WITH = {"stroke weight": ("stroke",), "stroke align": ("stroke",), "size": ("width", "height"),
              "width": ("size",), "height": ("size",)}


def _beyond(changes, own, layer, **kw):
    """Of `changes`, those where `layer` differs from `own`, its layer in the component it has
    now. The rest came with the component: nobody changed them."""
    differ = {c["prop"] for c in node_changes(own, layer, pos=False, **kw)}
    return [c for c in changes if c["prop"] in ("position", "name", "type") or c["prop"] in differ
            or differ.intersection(_GOES_WITH.get(c["prop"], ()))]


def _layout_changes(a, b, va, vb):
    word = lambda al: {"HORIZONTAL": "horizontal", "VERTICAL": "vertical", "GRID": "grid"}.get(al["mode"])  # noqa: E731
    if not a and not b:
        return []
    if not a:
        pad = _four(b.get("pad"), [vb.get(k) for k in PADS]).label
        gap = vb["itemSpacing"]["name"] if vb.get("itemSpacing") else num(b.get("gap"))
        return [change("auto layout", None, word(b), f"auto layout added ({word(b)}, gap {gap}, padding {pad})")]
    if not b:
        return [change("auto layout", word(a), None, f"auto layout removed (was {word(a)})")]
    out = []
    if a["mode"] != b["mode"]:
        out.append(change("layout", word(a), word(b), f"layout {word(a)} → {word(b)}"))
    if bool(a.get("wrap")) != bool(b.get("wrap")):
        out.append(change("wrap", bool(a.get("wrap")), bool(b.get("wrap")),
                          "wraps" if b.get("wrap") else "no longer wraps"))
    for key, name, var in (("rows", "rows", None), ("cols", "columns", None),
                           ("gap", "gap", "itemSpacing"), ("crossGap", "row gap", "counterAxisSpacing")):
        if a.get(key) is None or b.get(key) is None:
            continue
        if b["mode"] == "GRID":
            var = {"gap": "gridRowGap", "crossGap": "gridColumnGap"}.get(key)
            name = {"gap": "row gap", "crossGap": "column gap"}.get(key, name)
        c = tokened(name, _number(a[key], va.get(var)), _number(b[key], vb.get(var)))
        if c:
            out.append(c)
    c = tokened("padding", _four(a.get("pad"), [va.get(k) for k in PADS]),
                _four(b.get("pad"), [vb.get(k) for k in PADS]))
    if c:
        out.append(c)
    x, y = (f"{ALIGN.get(al.get('main'), al.get('main'))}/{ALIGN.get(al.get('cross'), al.get('cross'))}"
            for al in (a, b))
    if x != y:
        out.append(change("align", x, y, f"align {x} → {y}"))
    return out


# ─── instance overrides ───────────────────────────────────────────────────

_FIELD_GROUPS = {
    "name": "name", "visible": "visible", "opacity": "opacity", "blendMode": "blend",
    "rotation": "rot", "relativeTransform": "rot", "width": "size", "height": "size",
    "fills": "fills", "fillStyleId": "fills", "textRangeFills": "fills",
    "strokes": "strokes", "strokeStyleId": "strokes", "strokeWeight": "strokes", "strokeAlign": "strokes",
    "strokeTopWeight": "strokes", "strokeRightWeight": "strokes", "strokeBottomWeight": "strokes",
    "strokeLeftWeight": "strokes", "stokeTopWeight": "strokes", "effects": "effects", "effectStyleId": "effects",
    "cornerRadius": "radius", "topLeftRadius": "radius", "topRightRadius": "radius",
    "bottomLeftRadius": "radius", "bottomRightRadius": "radius", "clipsContent": "clip",
    "layoutMode": "al", "layoutWrap": "al", "itemSpacing": "al", "counterAxisSpacing": "al",
    "paddingTop": "al", "paddingRight": "al", "paddingBottom": "al", "paddingLeft": "al",
    "primaryAxisAlignItems": "al", "counterAxisAlignItems": "al", "gridRowCount": "al",
    "gridColumnCount": "al", "gridRowGap": "al", "gridColumnGap": "al",
    "layoutSizingHorizontal": "sizing", "layoutSizingVertical": "sizing", "layoutAlign": "sizing",
    "layoutGrow": "sizing", "primaryAxisSizingMode": "sizing", "counterAxisSizingMode": "sizing",
    "minWidth": "sizing", "maxWidth": "sizing", "minHeight": "sizing", "maxHeight": "sizing",
    "layoutPositioning": "abs", "constraints": "con",
    "characters": "text", "fontName": "text", "fontSize": "text", "lineHeight": "text",
    "letterSpacing": "text", "textAlignHorizontal": "text", "textAlignVertical": "text",
    "textCase": "text", "textDecoration": "text", "textAutoResize": "text", "textStyleId": "text",
    "styledTextSegments": "text", "componentProperties": "inst", "mainComponent": "inst",
}


_RECORDED = ("componentProperties", "mainComponent")  # what a nested instance's record holds


def _groups(layer, fields):
    """The groups of properties `fields` override in `layer`; None for all of them."""
    if "boundVariables" in fields:
        return None
    got = {_FIELD_GROUPS[f] for f in fields if f in _FIELD_GROUPS}
    if layer.get("type") == "TEXT" and "fills" in got:
        got.add("text")
    if layer.get("type") == "INSTANCE":
        got.add("inst")  # a swap or a variant of a nested instance
    return got


def _main(record):
    return (record.get("main") or {}).get("id")


def _below(records, x):
    """The names of `x` (a nested instance or an override) below the nested instance it is in."""
    above = (records.get(x.get("up")) or {}).get("path") or []
    return tuple(x["path"][len(above):])


def _above(records, up):
    """The nested instances around a layer, the nearest first."""
    while up in records:
        yield up
        up = records[up].get("up")


def _nested_pairs(a, b):
    """The instances inside an instance, then and now: {id now: id then}, and the ids now that are
    swapped or inside a swapped one. Behind a swap, ids are others: those pair by their names."""
    old = (a.get("inst") or {}).get("nested") or {}
    new = (b.get("inst") or {}).get("nested") or {}
    outer = _swapped(a, b)
    left = {}
    for i, o in old.items():
        if i not in new:
            left.setdefault((o.get("up"), _below(old, o)), []).append(i)
    pairs, swapped = {}, set()
    for i, n in sorted(new.items(), key=lambda kv: len(kv[1]["path"])):  # the outer ones first
        up = n.get("up")
        behind = outer or up in swapped
        j = i if i in old else None
        if j is None and behind and (not up or up in pairs):
            match = left.get((pairs.get(up), _below(new, n)))
            j = match.pop(0) if match else None
        if j is not None:
            pairs[i] = j
        if behind or (j is not None and _main(old[j]) != _main(n)):
            swapped.add(i)
    return pairs, swapped


def _nested_lines(a, b, pairs):
    """{id now: (names, changes)} of the nested instances that were swapped or had a property set."""
    ia, ib = a.get("inst") or {}, b.get("inst") or {}
    old, new = ia.get("nested") or {}, ib.get("nested") or {}
    out = {}
    for i, n in new.items():
        if i not in pairs:
            continue
        o = old[pairs[i]]
        changes = instance_changes(o, n)
        if not changes:
            continue
        # what a swapped instance around it brought by itself: nobody changed it
        around = [(j, new[j]["path"], new[j].get("own")) for j in _above(new, n.get("up"))
                  if j in pairs and _main(old[pairs[j]]) != _main(new[j])]
        if _swapped(a, b):
            around.append((None, [], ib.get("ownNested")))
        for top, path, own in around:
            # its twin in that component: the same names below, the same one of those in order
            alike = [j for j, m in new.items() if m["path"] == n["path"] and (not top or top in _above(new, j))]
            twins = [x for x in own or [] if x["path"] == n["path"][len(path):]]
            if alike.index(i) < len(twins):
                differ = {c["prop"] for c in instance_changes(twins[alike.index(i)], n)}
                changes = [c for c in changes if c["prop"] in differ or (differ and c["prop"] == "component")]
        # swapped by a property of the instance around it: that one's line says so
        ref = n.get("ref")
        if ref and _main(o) != _main(n):
            was = ((old.get(o.get("up")) or ia).get("props") or {}).get(ref)
            now = ((new.get(n.get("up")) or ib).get("props") or {}).get(ref)
            if was and now and was.get("id") != now.get("id"):
                changes = []
        if changes:  # under the name it had: a swap renames the layer after its component
            out[i] = ((o if _main(o) != _main(n) else n)["path"], changes)
    return out


def _instance_entries(a, b, path):
    """The layers inside an instance that differ, as entries under `path`: the nested instances
    that were swapped or had a property set, and the overrides."""
    ia, ib = a.get("inst") or {}, b.get("inst") or {}
    olds, news = ia.get("nested") or {}, ib.get("nested") or {}
    pairs, swapped = _nested_pairs(a, b)
    outer = _swapped(a, b)
    old, new = dict(ia.get("over") or {}), dict(ib.get("over") or {})
    matched = [(i, old.pop(i), new.pop(i)) for i in list(new) if i in old]
    # Another component gives the same layers other ids: only then they pair up by their names.
    names = {}
    for i, o in old.items():
        names.setdefault((o.get("up"), _below(olds, o)), []).append(i)
    for i in list(new):
        up = new[i].get("up")
        if (outer or up in swapped) and (not up or up in pairs):
            match = names.get((pairs.get(up), _below(news, new[i])))
            if match:
                j = match.pop(0)
                matched.append((i, old.pop(j), new.pop(i)))
    matched += [(i, None, n) for i, n in new.items()] + [(i, o, None) for i, o in old.items()]
    # the nested instances that are behind a swap, by their ids then
    gone = {pairs[i] for i in swapped if i in pairs}
    for i, o in sorted(olds.items(), key=lambda kv: len(kv[1]["path"])):
        if o.get("up") in gone:
            gone.add(i)

    entries = {}

    def entry(nid, name, kind, below, changes):
        if nid in entries:
            entries[nid]["changes"] += changes
        else:
            entries[nid] = {"id": nid, "name": name, "type": kind, "path": path + list(below),
                            "status": "changed", "changes": list(changes)}

    for nid, (below, changes) in _nested_lines(a, b, pairs).items():
        entry(nid, below[-1], "INSTANCE", below, changes)
    for nid, x, y in matched:
        layer = (y or x)["state"]
        fields = list((x or {}).get("fields") or []) + list((y or {}).get("fields") or [])
        groups = _groups(layer, fields)
        if nid in news or nid in olds:  # its component and properties are told from the record
            groups = (set(_FIELD_GROUPS.values()) if groups is None else groups) - {"inst"}
            x, y = (v and dict(v, fields=[f for f in v.get("fields") or [] if f not in _RECORDED]) for v in (x, y))
        if x and y:
            behind = outer or y.get("up") in swapped
            changes = node_changes(x["state"], y["state"], pos=False, only=groups)
            own = (y["state"].get("inst") or {}).get("own")
            if behind and y.get("base"):
                changes = _beyond(changes, y["base"], y["state"], only=groups)
            elif nid in swapped and own:  # itself swapped: its new component's own came with it
                changes = _beyond(changes, own, y["state"], only=groups)
        elif y:  # overridden since: what it replaced is the component's own layer
            changes = node_changes(y["base"], y["state"], pos=False, only=groups) if y.get("base") else []
            if not y.get("base") and y.get("fields"):
                said = ", ".join(y["fields"])
                changes = [change("override", None, said, f"now overrides {said}")]
        else:
            changes = node_changes(x["state"], x["base"], pos=False, only=groups) if x.get("base") else []
            said = ", ".join(x.get("fields") or [])
            if outer or nid in gone or x.get("up") in gone:  # it shows the new component's, which wasn't read
                changes = [dict(c, to=None, text=f"{c['prop']} was "
                                f"{quote(c['from']) if c['prop'] == 'text' else c['from']} "
                                "(override gone with the swap)") for c in changes]
            else:
                changes = [dict(c, text=c["text"] + " (override reset)") for c in changes]
            if not x.get("base") and said:
                changes = [change("override", said, None, f"override reset ({said})")]
        if changes:
            entry(nid, layer.get("name"), layer.get("type"), (y or x)["path"], changes)
    return list(entries.values())


# ─── a tree ───────────────────────────────────────────────────────────────

def _index(tree):
    """{id: (node, parent id, names from the top)}, in the tree's order."""
    return {n["id"]: (n, parent["id"] if parent else None, path) for n, parent, path in _walk(tree)}


def _kids(node):
    return [c["id"] for c in node.get("kids") or []]


def _staying(seq):
    """The indices of a longest increasing run of `seq`: the items that kept their order."""
    tails, ends, back = [], [], [None] * len(seq)
    for i, v in enumerate(seq):
        k = bisect.bisect_left(tails, v)
        back[i] = ends[k - 1] if k else None
        if k == len(tails):
            tails.append(v)
            ends.append(i)
        else:
            tails[k], ends[k] = v, i
    out, i = set(), ends[-1] if ends else None
    while i is not None:
        out.add(i)
        i = back[i]
    return out


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _order_changes(old, new):
    """{id: change} for the layers whose order among the same siblings changed. Layers added,
    removed or moved to another parent don't count."""
    out = {}
    for pid, (node, _, _) in new.items():
        if pid not in old:
            continue
        before, after = _kids(old[pid][0]), _kids(node)
        common = set(before) & set(after)
        before = [i for i in before if i in common]
        after = [i for i in after if i in common]
        if before == after:
            continue
        was = {nid: i for i, nid in enumerate(before)}
        stay = _staying([was[i] for i in after])
        for i, nid in enumerate(after):
            if i not in stay:
                x, y = _ordinal(was[nid] + 1), _ordinal(i + 1)
                out[nid] = change("order", x, y, f"order {x} → {y} of {len(after)}")
    return out


def _delta(old, new, nid):
    a, b = old[nid][0], new[nid][0]
    return (b.get("x", 0) - a.get("x", 0), b.get("y", 0) - a.get("y", 0))


def _group_follows(old, new, gid):
    """Whether a group's place and size only follow what happened to its layers. Not when it
    moved as a whole: the same size, the same layers, each moved as far as it."""
    a, b = old[gid][0], new[gid][0]
    if set(_kids(a)) != set(_kids(b)):
        return True
    moved = list(_delta(old, new, gid))
    if same([a.get("w"), a.get("h")], [b.get("w"), b.get("h")]) \
            and all(same(list(_delta(old, new, c)), moved) for c in _kids(b)):
        return False
    return any(not same(list(_delta(old, new, c)), [0, 0])
               or not same([old[c][0].get("w"), old[c][0].get("h")], [new[c][0].get("w"), new[c][0].get("h")])
               for c in _kids(b))


def compare(before, after, moved_from=None, moved_to=None):
    """The layers that differ between two readings of one layer, in the order of the new one,
    the removed last: [{id, name, type, path, status, changes, inside?}]. `moved_from` and
    `moved_to`: the top layer's parent, then and now, {id, name}."""
    old, new = _index(before), _index(after)
    order = _order_changes(old, new)
    out = []

    def entry(nid, node, path, status, changes=(), inside=None):
        e = {"id": nid, "name": node.get("name"), "type": node.get("type"), "path": path,
             "status": status, "changes": list(changes)}
        if inside is not None:
            e["inside"] = inside
        return e

    def inside(tree, other):
        return sum(1 for i in _index(tree) if i not in other) - 1

    for nid, (node, parent, path) in new.items():
        if nid not in old:
            if parent is None or parent in old:
                out.append(entry(nid, node, path, "added", inside=inside(node, old)))
            continue
        a, old_parent, _ = old[nid]
        changes = []
        reparented = False
        if parent is None:
            if moved_from and moved_to and moved_from.get("id") != moved_to.get("id"):
                reparented = True
                x, y = moved_from.get("name"), moved_to.get("name")
                changes.append(change("parent", x, y, f"moved from {quote(x)} into {quote(y)}"))
        elif old_parent != parent:
            reparented = True
            x = old[old_parent][0].get("name") if old_parent else (moved_from or {}).get("name")
            y = new[parent][0].get("name")
            changes.append(change("parent", x, y, f"moved from {quote(x)} into {quote(y)}"))
        if nid in order:
            changes.append(order[nid])
        # x and y are from another parent after a move, and an auto layout sets them itself
        pos, size = not (reparented or node.get("flow")), True
        if pos and parent and new[parent][0].get("type") in GROUPISH and parent in old:
            delta, group = _delta(old, new, nid), _delta(old, new, parent)
            pos = not same(list(delta), list(group))  # moved with its group
            if same(list(delta), [0, 0]):
                pos = False
        if node.get("type") in GROUPISH and _group_follows(old, new, nid):
            pos = size = False
        changes += node_changes(a, node, pos=pos, size=size)
        if changes:
            out.append(entry(nid, node, path, "changed", changes))
        out.extend(_instance_entries(a, node, path))
    for nid, (node, parent, path) in old.items():
        if nid not in new and (parent is None or parent in new):
            out.append(entry(nid, node, path, "removed", inside=inside(node, new)))
    return out


def totals(entries):
    return {s: sum(1 for e in entries if e["status"] == s) for s in ("changed", "added", "removed")}


# ─── the text ─────────────────────────────────────────────────────────────

def _n(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def when(record):
    by = f" by {record['by']}" if record.get("by") else ""
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(record["taken"]))
    return f"since {stamp}, figaro {record.get('how') or 'snap'}{by}"


def _totals_text(entries):
    t = totals(entries)
    parts = []
    if t["changed"]:
        parts.append(f"{_n(t['changed'], 'layer')} changed")
    if t["added"]:
        parts.append(f"{t['added']} added")
    if t["removed"]:
        parts.append(f"{t['removed']} removed")
    return ", ".join(parts) or "no changes"


def entry_line(e):
    path = " > ".join(str(p) for p in e["path"])
    if e["status"] == "changed":
        return f"{path} ({e['id']}): " + ", ".join(c["text"] for c in e["changes"])
    inside = f", {_n(e['inside'], 'layer')} inside" if e.get("inside") else ""
    return f"{e['status']}: {path} ({e['type']} {e['id']}{inside})"


def _layer(node):
    return f'"{node.get("name")}" {node.get("type")} {node.get("id")}'


def render(data, limit=PRINT_MAX):
    """`diff` of one layer. `data`: {node, url?, since (a snapshot), snapshot (its layer, when it
    is an ancestor's), note?, layers}."""
    node, record, entries = data["node"], data["since"], data["layers"]
    via = data.get("within")
    via = f" (within the snapshot of {_layer(via)})" if via else ""
    if not entries:
        return [f"no changes in {_layer(node)} {when(record)}{via}"]
    out = [f"{when(record)}: {_totals_text(entries)}{via}",
           _layer(node) + (f"  {data['url']}" if data.get("url") else ""), WHO, ""]
    shown = entries if limit is None else entries[:limit]
    out += [entry_line(e) for e in shown]
    if len(shown) < len(entries):
        out.append(f"… {len(entries) - len(shown)} more layers: --all shows them")
    return out


def render_page(data, limit=PRINT_MAX):
    """`diff page`. `data`: {page, url?, snapped: [{node, since, layers, note?}], added: [entries]}."""
    page, groups, added = data["page"], data["snapped"], data["added"]
    every = [e for g in groups for e in g["layers"]] + added
    oldest = min(g["since"]["taken"] for g in groups)
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(oldest))
    head = f'page "{page["name"]}": {_n(len(groups), "snapped layer")}, the oldest since {stamp}: '
    notes = [f'{_layer(g["node"])} {g["note"]} ({when(g["since"])})' for g in groups if g.get("note")]
    if not every and not notes:
        return [f'{head}no changes']
    counted = _totals_text(every)
    if notes and not every:  # "no changes" would be said of what wasn't looked at
        counted = "nothing compared" if len(notes) == len(groups) else "not all compared"
    out = [head + counted, WHO]
    left = None if limit is None else limit
    quiet = []
    hidden = 0
    for g in groups:
        if not g["layers"]:
            if not g.get("note"):
                quiet.append(_layer(g["node"]))
            continue
        shown = g["layers"] if left is None else g["layers"][:left]
        hidden += len(g["layers"]) - len(shown)
        if left is not None:
            left -= len(shown)
        if not shown:
            continue
        url = f"  {g['url']}" if g.get("url") else ""
        out += ["", f'{_layer(g["node"])}, {when(g["since"])}{url}'] + [entry_line(e) for e in shown]
    if added:
        shown = added if left is None else added[:left]
        hidden += len(added) - len(shown)
        if shown:
            out += ["", f"new top-level layers since {stamp}:"] + [entry_line(e) for e in shown]
    if notes:
        out += [""] + notes
    if quiet:
        out += ["", "no changes in " + ", ".join(quiet)]
    if hidden:
        out.append(f"… {hidden} more layers: --all shows them")
    return out


# ─── snap ─────────────────────────────────────────────────────────────────

def _page_top(answer, result):
    return (answer.get("pageTops") or {}).get((result.get("page") or {}).get("id"), [])


def keep(answer, how, by):
    """Save the trees of the script's answer. Returns the results saved."""
    got = [r for r in answer.get("results") or [] if r.get("tree")]
    if not got:
        return []
    got = got[:KEEP_PER_FILE]
    key, name = answer.get("fileKey"), answer.get("file")
    now = time.time()
    save(file_id(key, name), [record(r, (key, name), how, by, _page_top(answer, r), now) for r in got])
    return got


def _too_big(r, max_layers):
    return (f'"{r.get("name")}" {r.get("id")} has over {max_layers} layers: snap the frames inside it '
            f"(figaro tree {r.get('id')} --depth 1 lists them)")


def run_snap(args, cli):
    """`figaro snap <layer>…`."""
    import cli_extras
    cli.refuse_file(args.node_ids)
    status, resp = cli._exec(read_code(args.node_ids, expand=True), args.timeout, quick=True)
    if not resp.get("ok"):
        return cli._emit(resp, raw=args.raw)
    cli_extras.report(resp)
    answer = resp.get("value") or {}
    results = answer.get("results") or []
    try:
        saved = keep(answer, "snap", cli.AGENT)
    except OSError as e:
        print(f"figaro: can't keep the snapshot in {STATE_DIR}: {e.strerror or e}", file=sys.stderr)
        return 1
    if args.raw:
        cli._emit(resp, raw=True)
        return 0 if saved and len(saved) == len(results) else 1
    failed = 0
    for r in saved:
        print(f"kept how {_layer(r)} looks now ({_n(sum(1 for _ in _ids(r['tree'])), 'layer')})")
    for r in results:
        if r.get("over"):
            print(f"figaro: {_too_big(r, MAX_LAYERS)}", file=sys.stderr)
            failed += 1
        elif r.get("gone"):
            print(f"figaro: {r.get('error') or 'no layer ' + str(r.get('id'))}", file=sys.stderr)
            failed += 1
        elif not r.get("tree"):
            print(f"figaro: couldn't read {_layer(r)}: {r.get('error') or 'out of time'}", file=sys.stderr)
            failed += 1
    extra = len([r for r in results if r.get("tree")]) - len(saved)
    if extra > 0:
        print(f"figaro: {extra} more layers not kept: a file keeps {KEEP_PER_FILE} snapshots; "
              "name the frames you need", file=sys.stderr)
        failed += 1
    if saved:
        print(f'"figaro diff <layer>" shows what changes later', file=sys.stderr)
    elif not failed:
        print("figaro: nothing to snap: no layers there", file=sys.stderr)
        failed = 1
    return 1 if failed else 0


# ─── diff ─────────────────────────────────────────────────────────────────

def _read(args, cli, code):
    """The script's answer, or None after the error was printed."""
    import cli_extras
    status, resp = cli._exec(code, args.timeout, quick=True)
    if args.raw or not resp.get("ok"):
        return None, cli._emit(resp, raw=args.raw)
    cli_extras.report(resp)
    return resp.get("value") or {}, 0


def _no_snapshot(what, broken=()):
    for why in broken:
        print(f"figaro: {why}", file=sys.stderr)
    print(f"figaro: no snapshot of {what}: \"figaro snap <layer>\" keeps how it looks now, and "
          "\"figaro diff\" compares with that", file=sys.stderr)
    return 1


def _emit_data(args, data, lines):
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        for line in lines:
            print(line)
    return 0


def run_diff(args, cli):
    """`figaro diff <layer>` or `figaro diff page`; a page's id is compared as `page` is."""
    cli.refuse_file([args.node_id])
    if args.node_id == "page":
        return _diff_page(args, cli)
    answer, rc = _read(args, cli, read_code([args.node_id], own=True))
    if answer is None:
        return rc
    fid = file_id(answer.get("fileKey"), answer.get("file"))
    result = (answer.get("results") or [{}])[0]
    if result.get("gone"):
        return _diff_gone(args, fid, answer, result)
    if result.get("type") == "PAGE":
        return _diff_page(args, cli, result["id"])
    if result.get("over"):
        print(f"figaro: {_too_big(result, MAX_LAYERS)}", file=sys.stderr)
        return 1
    if not result.get("tree"):
        why = f": {result['error']}" if result.get("error") else ""
        print(f"figaro: couldn't read {args.node_id}{why}", file=sys.stderr)
        return 1
    nid, tree = result["id"], result["tree"]
    key, name = answer.get("fileKey"), answer.get("file")
    broken = []
    # its own snapshot, else the nearest ancestor's, as far as it has the layer
    record, why = load(fid, nid)
    if why:
        broken.append(why)
    within = None
    if not record:
        for ancestor in result.get("chain") or []:
            record, why = load(fid, ancestor["id"])
            if why:
                broken.append(why)
            if record:
                within = ancestor
                break
    if not record:
        return _no_snapshot(_layer(result) + " or of a layer above it", broken)
    for why in broken:
        print(f"  ⚠ {why}: compared with an older one", file=sys.stderr)
    data = {"file": name, "fileKey": key, "node": {k: result[k] for k in ("id", "name", "type")},
            "url": figma_links.node_url(key, name, nid), "since": _since(record)}
    if within:
        data["within"] = within
    old, old_parent = subtree(record["tree"], nid)
    if old is None and nid.startswith("I"):
        # a layer inside an instance is read through the instance's overrides
        instance = next((a for a in result.get("chain") or []
                         if subtree(record["tree"], a["id"])[0] is not None), None)
        if instance:
            print(f"  {_layer(result)} is inside an instance: comparing {_layer(instance)}", file=sys.stderr)
            args.node_id = instance["id"]
            return run_diff(args, cli)
    if old is None:
        inside = sum(1 for _ in _ids(tree)) - 1
        data["layers"] = [{"id": nid, "name": result["name"], "type": result["type"], "path": [result["name"]],
                           "status": "added", "changes": [], "inside": inside}]
    else:
        if old_parent is None:
            was = record.get("parent")
        else:
            was = {"id": old_parent["id"], "name": old_parent.get("name")}
        data["layers"] = compare(old, tree, was, result.get("parent"))
    data["totals"] = totals(data["layers"])
    return _emit_data(args, data, render(data, None if args.all else PRINT_MAX))


def _since(record):
    return {"taken": record["taken"], "how": record.get("how"), "by": record.get("by"),
            "node": record["node"]}


def _diff_gone(args, fid, answer, result):
    nid = str(result.get("id"))
    record, why = load(fid, nid)
    record = record or find_inside(fid, nid)
    old = subtree(record["tree"], nid)[0] if record else None
    if old is None:
        print(f"figaro: {result.get('error') or 'no layer ' + nid}", file=sys.stderr)
        if why:
            print(f"figaro: {why}", file=sys.stderr)
        return 1
    inside = sum(1 for _ in _ids(old)) - 1
    node = {"id": nid, "name": old.get("name"), "type": old.get("type")}
    data = {"file": answer.get("file"), "fileKey": answer.get("fileKey"), "node": node,
            "since": _since(record),
            "layers": [dict(node, path=[old.get("name")], status="removed", changes=[], inside=inside)]}
    data["totals"] = totals(data["layers"])
    return _emit_data(args, data, render(data))


def _diff_page(args, cli, page_id=None):
    info, rc = _read(args, cli, page_code(page_id))
    if info is None:
        return rc
    key, name, page = info.get("fileKey"), info.get("file"), info.get("page") or {}
    fid = file_id(key, name)
    records, broken = load_all(fid)
    mine = [r for r in records if r.get("top") and (r.get("page") or {}).get("id") == page.get("id")]
    if not mine:
        return _no_snapshot(f'a top-level layer of page "{page.get("name")}"', broken)
    for why in broken:
        print(f"  ⚠ {why}: left out", file=sys.stderr)
    mine.sort(key=lambda r: r["taken"])
    snapped = {r["node"] for r in mine}
    seen_then = set(mine[0].get("pageTop") or [])
    new = [t for t in info.get("top") or [] if t["id"] not in seen_then and t["id"] not in snapped]
    ids = {t["id"] for t in new}
    new = [t for t in new if t.get("parent") not in ids]  # a new section says its layers
    code = read_code([r["node"] for r in mine], count=[t["id"] for t in new], own=True)
    answer, rc = _read(args, cli, code)
    if answer is None:
        return rc
    read = {r.get("id"): r for r in answer.get("results") or []}
    groups = []
    for r in mine:
        result = read.get(r["node"]) or {"gone": True}
        chain = [c["id"] for c in result.get("chain") or []]
        if any(c in snapped for c in chain):
            continue  # inside another snapped layer, which tells its changes
        old = r["tree"]
        group = {"node": {"id": r["node"], "name": result.get("name") or old.get("name"),
                          "type": result.get("type") or old.get("type")},
                 "since": _since(r), "url": figma_links.node_url(key, name, r["node"]), "layers": []}
        if result.get("gone"):
            group["layers"] = [dict(group["node"], path=[old.get("name")], status="removed", changes=[],
                                    inside=sum(1 for _ in _ids(old)) - 1)]
            group.pop("url")
        elif (result.get("page") or {}).get("id") != page.get("id"):
            group["note"] = f'moved to page "{(result.get("page") or {}).get("name")}"'
        elif result.get("tree"):
            group["layers"] = compare(old, result["tree"], r.get("parent"), result.get("parent"))
        else:
            group["note"] = ("has over " + str(MAX_LAYERS) + " layers: not compared" if result.get("over")
                             else f"couldn't be read: {result.get('error') or 'out of time'}")
        groups.append(group)
    added = [{"id": t["id"], "name": t["name"], "type": t["type"], "path": [t["name"]], "status": "added",
              "changes": [], "inside": (answer.get("counts") or {}).get(t["id"], 0)} for t in new]
    data = {"file": name, "fileKey": key, "page": page, "url": figma_links.node_url(key, name, page.get("id")),
            "snapped": groups, "added": added}
    data["totals"] = totals([e for g in groups for e in g["layers"]] + added)
    return _emit_data(args, data, render_page(data, None if args.all else PRINT_MAX))


# ─── done ─────────────────────────────────────────────────────────────────

NOT_ALL = "not everything you changed was kept for \"figaro diff\""
OLDER = "an older snapshot, if there is one, is from before these changes"
SNAP_IT = "figaro snap <frame> keeps one"


def after_done(snap, request, agent=None, target=None):
    """What `figaro done` keeps: the top-level frames that hold what the agent changed, and the
    snapshots that had a layer it changed or removed. `snap`: the bridge's {fileKey, changed,
    removed, partial?, pages?}, the last one {id: whole} of the pages the agent made, whose
    top-level frames its reports may not name; `request`: figaro._request. The lines to print, never an exception to
    the caller's exit code (the caller catches). All of it within DONE_WAIT."""
    until = _clock() + DONE_WAIT
    key = snap.get("fileKey")
    changed = [i for i in snap.get("changed") or [] if isinstance(i, str)]
    removed = [i for i in snap.get("removed") or [] if isinstance(i, str)]
    pages = {i: bool(whole) for i, whole in (snap.get("pages") or {}).items()}
    also, complete = [], True
    if key and figma_links.FILE_KEY.match(key):
        # the older snapshots get what the read can spare
        also, complete = holding(file_id(key, None), changed + removed, until - DONE_RUN)
    partial = bool(snap.get("partial")) or not complete
    if not changed and not also:
        return [f"  {NOT_ALL}: {SNAP_IT}"] if partial else []
    failed = f"  ⚠ couldn't keep how the frames look now ({OLDER}): "
    left = until - _clock()
    if left < DONE_LEAST:
        return [failed + f"the {num(DONE_WAIT)} s were gone before the read"]
    # the latest changes first: they win when there are more frames than it keeps
    code = read_code(changed[::-1], frames=True, also=also, max_layers=DONE_LAYERS, max_roots=DONE_FRAMES,
                     budget=min(DONE_BUDGET, int((left - 0.3) * 1000)), pages=pages)
    payload = {"code": code, "timeout": min(DONE_RUN, left), "queue_timeout": min(DONE_QUEUE, left),
               "quick": True, "probe": True}
    if key or target:
        payload["target"] = key or target
    if agent:
        payload["agent"] = agent
    status, resp = request("POST", "/exec", payload, timeout=left)
    if not resp.get("ok"):
        return [failed + str(resp.get("error") or "no answer")]
    answer = resp.get("value") or {}
    saved = keep(answer, "done", agent)
    results = answer.get("results") or []
    fid = file_id(answer.get("fileKey"), answer.get("file"))
    for r in results:  # a frame the agent removed has nothing to compare with any more
        if r.get("gone") and r.get("id") in removed:
            try:
                path_of(fid, r["id"]).unlink()
            except OSError:
                pass
    skipped = [f'"{r.get("name")}" {r.get("id")} (over {DONE_LAYERS} layers)' for r in results if r.get("over")]
    skipped += [f'"{r.get("name")}" {r.get("id")} (out of time)' for r in results if r.get("late")]
    skipped += [f'"{r.get("name")}" {r.get("id")} (couldn\'t be read: {r["error"]})' for r in results
                if r.get("error") and not r.get("gone")]
    if answer.get("more"):
        skipped.append(f"{_n(answer['more'], 'more frame')} (at most {DONE_FRAMES} a done)")
    said = []
    if saved:
        said.append(f"kept how {_n(len(saved), 'frame')} look{'s' if len(saved) == 1 else ''} now: \"figaro "
                    f"diff\" shows what changes in {'it' if len(saved) == 1 else 'them'} later")
    elif skipped:
        said.append("no frame's look was kept")
    if skipped:
        said.append(f"not kept: {', '.join(skipped)} ({OLDER})")
    if partial:
        said.append(NOT_ALL)
    if not said:
        return []
    line = "; ".join(said) + (f": {SNAP_IT}" if skipped or partial else "")
    return ["  " + line]
