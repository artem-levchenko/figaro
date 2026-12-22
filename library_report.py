"""`figaro libs`: what a file takes from libraries, what of it is dead or foreign, and what a
library file has still to publish.

Two read-only scripts of this module run as quick scripts, so nothing is needed from the
plugin's code. The first walks the layers and collects the components, styles and variables
they use: an instance is read by its main component, its overrides and the nested instances
swapped in it, not layer by layer, and a local component it comes from is walked once. What a
library's own component holds is the library's, not the file's, and isn't counted. The second
(`--publish`) asks Figma for the publish status of the file's own components, styles,
variables and collections.

Figma's Plugin API says which library a variable is from, but not a component or a style: only
the REST API does, key by key (`POST /library/keys`, with the designer's token), and a
catalogue `figaro ds` read lists a whole library's keys. The answers are kept beside the
catalogues. Without a token the report still comes, and says what it could not tell.
"""
from __future__ import annotations

import json
import sys
import time

import catalog
import figma_links

MAX_LAYERS = 20000     # layers one report reads, nested instances among them
BUDGET = 0.7           # of --timeout: after it the script starts no more layers, so it can answer
LIBRARY_WAIT = 10      # s: a library request (figma.teamLibrary) may hang while Figma answers
STATUS_WAIT = 5        # s: the same for one publish status
STATUS_AT_ONCE = 25    # publish statuses asked together
AT = 3                 # layers named for each problem
LINES = 30             # lines a section prints without --all
NAMES = 3              # variable names a problem line shows
CHECK = ("elsewhere", "hidden")  # the kinds of line that are to check, not problems
ASK_MAX = 40           # keys asked in one run; the bridge takes no more
ASK_TIMEOUT = 75       # s for the bridge to answer them

# Both bodies are those of an async function in the plugin, with `figma` and `h`; they only read.
_COMMON = r"""
const safe = (f) => { try { return f(); } catch (e) { return undefined; } };
const started = Date.now();
const late = () => Date.now() - started > job.budget;
// A request that may never answer while the rest of Figma does: each gets a limit of its own.
const within = async (promise, ms) => {
  let timer;
  try {
    return await Promise.race([promise, new Promise((_, no) => {
      timer = setTimeout(() => no(new Error("no answer in " + ms / 1000 + " s")), ms);
    })]);
  } finally { clearTimeout(timer); }
};
const why = (e) => String((e && e.message) || e);
"""

_USES = r"""
const job = __JOB__;
""" + _COMMON + r"""
// A script before may have left this on, and then a hidden layer inside an instance can't be read.
const skipping = figma.skipInvisibleInstanceChildren;
figma.skipInvisibleInstanceChildren = false;
try {
const libraries = (async () => {
  try {
    const list = await within(figma.teamLibrary.getAvailableLibraryVariableCollectionsAsync(), job.libraryWait);
    return { list: list.map((c) => ({ key: c.key, name: c.name, library: c.libraryName })) };
  } catch (e) { return { error: why(e) }; }
})();

const comps = new Map(), styleIds = new Map(), varIds = new Map(), localMains = [];
let layers = 0, unread = 0, stopped = null;
const full = () => {
  if (!stopped && (layers >= job.max || late())) stopped = layers >= job.max ? "layers" : "time";
  return !!stopped;
};
const use = (map, id, layer, make) => {
  let u = map.get(id);
  if (!u) map.set(id, u = Object.assign({ seen: new Map() }, make && make()));
  if (!u.seen.has(layer.id)) u.seen.set(layer.id, layer);
  return u;
};

const styleUse = (id, layer) => { if (typeof id === "string" && id) use(styleIds, id, layer); };
// The variables layers bind, each with the style the field takes its value from: what a library's
// style holds is the library's, as with a component.
const bindings = [];
const aliases = (v, layer, style) => {
  if (!v || typeof v !== "object") return;
  if (v.type === "VARIABLE_ALIAS" && v.id) bindings.push([v.id, layer, style]);
  else for (const k of Object.keys(v)) aliases(v[k], layer, style);
};
const paints = (list, layer, style) => {
  if (!Array.isArray(list)) return;
  for (const p of list) {
    aliases(p.boundVariables, layer, style);
    for (const s of p.gradientStops || []) aliases(s.boundVariables, layer, style);
  }
};
const TEXT_FIELDS = ["fontSize", "fontFamily", "fontStyle", "fontWeight", "lineHeight", "letterSpacing",
  "paragraphSpacing", "paragraphIndent"];
const STYLE_OF = { fills: "fillStyleId", textRangeFills: "fillStyleId", strokes: "strokeStyleId",
  effects: "effectStyleId", layoutGrids: "gridStyleId" };
for (const f of TEXT_FIELDS) STYLE_OF[f] = "textStyleId";
// figma.mixed: a text's segments say which style each of them has.
const styleOf = (n, field) => (STYLE_OF[field] ? safe(() => n[STYLE_OF[field]]) : null);
// The overridden fields that may stand for a key of boundVariables that isn't a field itself.
const BOUND_BY = {
  textRangeFills: ["fills", "styledTextSegments"], fontSize: ["styledTextSegments"],
  fontFamily: ["fontName", "styledTextSegments"], fontStyle: ["fontName", "styledTextSegments"],
  fontWeight: ["fontName", "styledTextSegments"], strokeTopWeight: ["stokeTopWeight", "strokeWeight"],
  strokeBottomWeight: ["strokeWeight"], strokeLeftWeight: ["strokeWeight"], strokeRightWeight: ["strokeWeight"],
  topLeftRadius: ["cornerRadius"], topRightRadius: ["cornerRadius"], bottomLeftRadius: ["cornerRadius"],
  bottomRightRadius: ["cornerRadius"],
};
const STYLES = ["fillStyleId", "strokeStyleId", "effectStyleId", "gridStyleId", "textStyleId"];
// The styles and variables of a layer; `only`: just those of its overridden fields.
const reads = (n, only) => {
  const wants = (f) => !only || only.has(f);
  const bound = safe(() => n.boundVariables) || {};
  // A text's mixed field is read from its segments; another layer has none to read it from.
  const bySegments = (style) => style === figma.mixed && n.type === "TEXT";
  for (const k of Object.keys(bound)) {
    if (!(wants(k) || (BOUND_BY[k] || []).some(wants))) continue;
    const style = styleOf(n, k);
    if (!bySegments(style)) aliases(bound[k], n, style);
  }
  for (const f of ["fills", "strokes"]) {
    const style = wants(f) && styleOf(n, f);
    if (wants(f) && !bySegments(style)) paints(safe(() => n[f]), n, style);
  }
  if (n.type === "PAGE") paints(safe(() => n.backgrounds), n);
  for (const f of ["effects", "layoutGrids"]) {
    const list = wants(f) && safe(() => n[f]);
    if (Array.isArray(list)) for (const e of list) aliases(e.boundVariables, n, styleOf(n, f));
  }
  for (const f of STYLES) {
    if (wants(f) || (f === "fillStyleId" && wants("backgroundStyleId"))) styleUse(safe(() => n[f]), n);
  }
  if (n.type !== "TEXT" || !["styledTextSegments", "fills", "fillStyleId", "textStyleId"].some(wants)) return;
  if (![safe(() => n.textStyleId), safe(() => n.fillStyleId), safe(() => n.fills)].includes(figma.mixed)) return;
  const segments = safe(() => n.getStyledTextSegments(["textStyleId", "fillStyleId", "fills", "boundVariables"]));
  for (const s of segments || []) {
    styleUse(s.textStyleId, n);
    styleUse(s.fillStyleId, n);
    paints(s.fills, n, s.fillStyleId);
    aliases(s.boundVariables, n, s.textStyleId);
  }
};

const mains = new Map();
const mainOf = async (n) => {
  if (!mains.has(n.id)) {
    let main = null;
    try { main = await n.getMainComponentAsync(); } catch (e) { h.ck(); unread++; }
    mains.set(n.id, main);
  }
  return mains.get(n.id);
};
const onPage = (n) => { for (let p = n; p; p = p.parent) if (p.type === "PAGE") return true; return false; };
// A file may hold two published versions of one thing under ids of their own: they are one by key.
const component = (main, layer) => {
  use(comps, (main.remote && main.key) || main.id, layer, () => {
    const set = safe(() => (main.parent && main.parent.type === "COMPONENT_SET" ? main.parent : null));
    const o = { key: main.key, name: main.name, remote: !!main.remote };
    if (set) o.set = { key: set.key, name: set.name };
    if (!o.remote) {
      if (!onPage(main)) o.noPage = true;
      localMains.push(main);
    }
    return o;
  });
};
const instancesIn = (n) => safe(() => n.findAllWithCriteria({ types: ["INSTANCE"] })) || [];
// The components a component holds by itself: an instance of it shows them without anyone choosing them.
const owns = new Map();
const ownOf = async (main) => {
  if (!main) return new Set();
  if (!owns.has(main.id)) {
    const got = new Set();
    for (const c of instancesIn(main)) {
      h.ck();
      const m = await mainOf(c);
      if (m) got.add(m.id);
    }
    owns.set(main.id, got);
  }
  return owns.get(main.id);
};
const instance = async (n) => {
  const main = await mainOf(n);
  if (main) component(main, n);
  for (const over of safe(() => n.overrides) || []) {
    h.ck();
    const layer = over.id === n.id ? n : safe(() => figma.getNodeById(over.id));
    if (layer) reads(layer, new Set(over.overriddenFields));
  }
  const nested = instancesIn(n);
  if (!nested.length) return;
  const own = await ownOf(main), inside = new Set();  // the nested instances seen, in their order
  for (const c of nested) {
    h.ck();
    if (full()) return;
    layers++;
    const m = await mainOf(c);
    inside.add(c.id);
    if (!m || own.has(m.id)) continue;
    let up = c.parent;
    while (up && up.id !== n.id && !inside.has(up.id)) up = up.parent;
    if (up && up.id !== n.id && (await ownOf(await mainOf(up))).has(m.id)) continue;
    component(m, c);  // swapped here
  }
};

const visited = new Set();
// False when it stopped before the end.
const walk = async (root) => {
  const stack = [root];
  while (stack.length) {
    h.ck();
    if (full()) return false;
    const n = stack.pop();
    if (visited.has(n.id)) continue;
    visited.add(n.id);
    if (n.type !== "PAGE") layers++;
    try {
      if (n.type === "INSTANCE") await instance(n);
      else {
        reads(n, null);
        const kids = n.children;
        if (kids) for (let i = kids.length - 1; i >= 0; i--) stack.push(kids[i]);
      }
    } catch (e) { h.ck(); unread++; }
  }
  return !stopped;
};

let scope, roots = [];
const left = [];
if (job.scope === "file") {
  scope = { type: "file" };
  for (const page of figma.root.children) {
    h.ck();
    if (full()) { left.push(page.name); continue; }
    if (typeof page.loadAsync === "function") await page.loadAsync();
    if (!(await walk(page))) left.push(page.name);
  }
} else {
  if (job.scope === "page") roots = [figma.currentPage];
  else if (job.scope === "sel") {
    roots = figma.currentPage.selection.slice();
    if (!roots.length) throw new Error("nothing is selected in Figma");
  } else roots = [await h.resolve(job.scope)];
  const first = roots[0];
  scope = job.scope === "sel" ? { type: "selection" }
    : { type: first.type === "PAGE" ? "page" : "layer", id: first.id, name: first.name };
  for (const root of roots) {
    if (root.type === "PAGE" && typeof root.loadAsync === "function") await root.loadAsync();
    await walk(root);
  }
}
// The local components the instances come from, wherever they are, and theirs in turn.
for (let i = 0; i < localMains.length && !full(); i++) await walk(localMains[i]);

const at = (seen) => {
  const out = [];
  for (const layer of seen.values()) {
    if (out.length === job.at) break;
    out.push({ id: layer.id, name: safe(() => layer.name) || "" });
  }
  return out;
};
// A number for each layer: what counts several things together counts each layer once.
const numbers = new Map();
const num = (id) => {
  if (!numbers.has(id)) numbers.set(id, numbers.size);
  return numbers.get(id);
};
const said = (u, o) => Object.assign(o, { layers: u.seen.size, at: at(u.seen), ids: [...u.seen.keys()].map(num) });
const styleCache = new Map();
const styleAt = async (id) => {
  if (!styleCache.has(id)) {
    let s = null;
    try { s = await figma.getStyleByIdAsync(id); } catch (e) { h.ck(); unread++; }
    styleCache.set(id, s);
  }
  return styleCache.get(id);
};
for (const [id, layer, style] of bindings) {
  h.ck();
  const s = typeof style === "string" && style ? await styleAt(style) : null;
  if (!(s && s.remote)) use(varIds, id, layer);
}
const components = [];
for (const u of comps.values()) {
  if (!u.remote && !u.noPage) continue;
  components.push(said(u, { key: u.key, name: u.name, set: u.set, remote: u.remote, noPage: u.noPage }));
}
const byKey = new Map();
for (const [id, u] of styleIds) {
  h.ck();
  const s = await styleAt(id);
  if (!s || !s.remote) continue;
  if (!byKey.has(s.key || id)) byKey.set(s.key || id, { key: s.key, name: s.name, type: s.type, seen: new Map() });
  for (const [lid, layer] of u.seen) byKey.get(s.key || id).seen.set(lid, layer);
}
const styles = [...byKey.values()].map((g) => said(g, { key: g.key, name: g.name, type: g.type }));
// The remote variables by their collection, and those Figma has no more. A collection is one by
// its key: a file may hold several copies of it, under ids of their own, and a variable of each.
const groups = new Map(), known = new Map();
for (const [id, u] of varIds) {
  h.ck();
  let v = null, c = null;
  try {
    v = await figma.variables.getVariableByIdAsync(id);
    if (v && v.remote) {
      const cid = v.variableCollectionId;
      if (!known.has(cid)) known.set(cid, await figma.variables.getVariableCollectionByIdAsync(cid));
      c = known.get(cid);
    }
  } catch (e) { h.ck(); unread++; continue; }
  if (v && !v.remote) continue;
  const gid = v ? (c && c.key) || v.variableCollectionId : "missing";
  if (!groups.has(gid)) {
    groups.set(gid, { key: c ? c.key : null, name: c ? c.name : null, missing: !v, variables: new Map(),
                      seen: new Map() });
  }
  const g = groups.get(gid);
  g.variables.set((v && v.key) || id, v ? v.name : id);
  for (const [lid, layer] of u.seen) g.seen.set(lid, layer);
}
const got = await libraries;
// The file keeps a collection's name from when it took it: the library's present one, by key.
const present = new Map((got.list || []).map((c) => [c.key, c.name]));
return {
  fileKey: figma.fileKey || null, file: figma.root.name, scope, layers, stopped, pagesLeft: left, unread,
  components, styles, collections: [...groups.values()].map((g) => said(g, {
    key: g.key, name: present.get(g.key) || g.name, missing: g.missing,
    variables: [...g.variables.values()] })),
  enabled: got.list || null, enabledError: got.error || null,
};
} finally { figma.skipInvisibleInstanceChildren = skipping; }
"""

_PUBLISH = r"""
const job = __JOB__;
""" + _COMMON + r"""
const hidden = (name) => /^[._]/.test(name);
// No component is inside an instance: skipping their hidden layers makes the search much faster.
const skipping = figma.skipInvisibleInstanceChildren;
figma.skipInvisibleInstanceChildren = true;
try {
const items = [], total = { component: 0, style: 0, variable: 0, collection: 0 };
let current = 0, left = 0, failed = 0, unread = 0, stopped = false;
const todo = [];  // what to ask about: the hidden are only counted
const add = (kind, o, hide, extra) => {
  if (hide) left++;
  else todo.push({ kind, o, extra });
};
const pages = [];
// Reading the pages gets half of the time, so that what was found is asked about.
for (const page of figma.root.children) {
  h.ck();
  if (Date.now() - started > job.budget / 2) { stopped = true; pages.push(page.name); continue; }
  if (typeof page.loadAsync === "function") await page.loadAsync();
  for (const n of page.findAllWithCriteria({ types: ["COMPONENT", "COMPONENT_SET"] })) {
    h.ck();
    // a variant counts through its set: Figma gives the set and its variants one status
    if (n.remote || (n.type === "COMPONENT" && n.parent && n.parent.type === "COMPONENT_SET")) continue;
    add("component", n, hidden(n.name), { id: n.id, page: page.name });
  }
}
for (const list of ["getLocalPaintStylesAsync", "getLocalTextStylesAsync", "getLocalEffectStylesAsync",
  "getLocalGridStylesAsync"]) {
  for (const s of await figma[list]()) {
    h.ck();
    add("style", s, hidden(s.name), {});
  }
}
const collections = new Map();
for (const c of await figma.variables.getLocalVariableCollectionsAsync()) {
  h.ck();
  const hide = !!c.hiddenFromPublishing || hidden(c.name);
  collections.set(c.id, { name: c.name, hide });
  add("collection", c, hide, {});
}
for (const v of await figma.variables.getLocalVariablesAsync()) {
  h.ck();
  const c = collections.get(v.variableCollectionId) || { name: "", hide: false };
  add("variable", v, c.hide || !!v.hiddenFromPublishing || hidden(v.name), { collection: c.name });
}
// Asked a batch at a time: one after another, a kit's components take half a minute. A page that
// took longer than its share still leaves a quarter of the budget to ask in, but no batch starts
// that could run into the script's deadline, where the whole report would be lost.
const askBy = Math.min(Math.max(job.budget, Date.now() - started + job.budget / 4),
  job.limit - job.statusWait - job.limit / 20);
let silent = false;
const ask = async ({ o }) => {
  try {
    return { status: await within(o.getPublishStatusAsync(), job.statusWait) };
  } catch (e) { return { error: why(e) }; }
};
for (let i = 0; i < todo.length; i += job.atOnce) {
  h.ck();
  if (Date.now() - started > askBy) { stopped = true; unread += todo.length - i; break; }
  const batch = todo.slice(i, i + job.atOnce);
  for (const t of batch) total[t.kind]++;
  if (silent) { failed += batch.length; continue; }
  const got = await Promise.all(batch.map(ask));
  h.ck();
  // a whole batch that never answered: no more waiting
  silent = got.every((g) => g.error && g.error.startsWith("no answer"));
  batch.forEach(({ kind, o, extra }, n) => {
    if (got[n].error) failed++;
    else if (got[n].status === "CURRENT") current++;
    else items.push(Object.assign({ kind, name: o.name, status: got[n].status }, extra));
  });
}
return { fileKey: figma.fileKey || null, file: figma.root.name, items, total, current, hidden: left, failed,
         stopped, unread, pagesLeft: pages };
} finally { figma.skipInvisibleInstanceChildren = skipping; }
"""


def uses_code(scope, budget, max_layers=MAX_LAYERS, library_wait=LIBRARY_WAIT * 1000):
    """The script of the report. `scope`: "page", "file", "sel" or a layer's id; `budget` in ms."""
    job = {"scope": scope, "budget": budget, "max": max_layers, "at": AT, "libraryWait": library_wait}
    return _USES.replace("__JOB__", json.dumps(job))


def publish_code(budget, status_wait=STATUS_WAIT * 1000, at_once=STATUS_AT_ONCE, limit=None):
    """The script of `--publish`. `limit`: the script's deadline in ms; a batch of statuses waits
    a fifth of it at most."""
    limit = limit or int(budget / BUDGET)
    job = {"budget": budget, "statusWait": min(status_wait, limit // 5), "atOnce": at_once, "limit": limit}
    return _PUBLISH.replace("__JOB__", json.dumps(job))


def say(text):
    print(text, file=sys.stderr)


def _count(n, word, many=None):
    return f"{n:,} {word if n == 1 else many or word + 's'}"


def _hidden(name):
    return name.startswith((".", "_"))


# ─── which library a key is from ─────────────────────────────────────────

def _listed():
    """{(what, key): (file key, when read)} and {file key: name} of the catalogues `ds` keeps."""
    keys, names = {}, {}
    for file_key in catalog.kept():
        kept = catalog.load(file_key)
        if not kept:
            continue
        if kept["name"] != file_key:
            names[file_key] = kept["name"]
        where = (file_key, kept["read"])
        for entry in kept["sets"]:
            for _, key in entry.get("variants", []):
                keys["components", key] = where
        for plural, what in (("sets", "components"), ("components", "components"), ("styles", "styles")):
            for entry in kept[plural]:
                keys[what, entry["key"]] = where
    return keys, names


def _know(what, key, answers, listed, now):
    """What is kept about a key: {file, fresh}, {gone: True, fresh} or {closed: True, fresh};
    None for nothing. `fresh`: said within a day, so there is nothing to ask (a closed key is
    asked all the same: see `plan`)."""
    answer = answers.get(f"{what}:{key}")
    catalogue = listed.get((what, key))
    young = catalogue is not None and now - catalogue[1] < catalog.FRESH
    if answer:
        fresh = now - answer["at"] < catalog.FRESH
        refused = next((word for word in ("gone", "closed") if answer.get(word)), None)
        if refused:
            if catalogue and catalogue[1] > answer["at"]:  # listed since
                return {"file": catalogue[0], "fresh": young}
            return {refused: True, "fresh": fresh}
        return {"file": answer["file"], "fresh": fresh or young}
    return {"file": catalogue[0], "fresh": young} if catalogue else None


def _groups(components):
    """The remote components by set: a variant is its set's."""
    out = {}
    for c in components:
        if not c.get("remote"):
            continue
        of = c.get("set") or c
        out.setdefault(of["key"], {"name": of["name"], "items": []})["items"].append(c)
    return list(out.values())


def plan(groups, styles, answers, listed, now):
    """The keys to ask, most needed first: one of each thing nothing places, then the other keys
    nothing is known of, then those known from more than a day ago, then those in files the
    account couldn't open: the next token may, so they are asked with what is left."""
    first, rest, old, shut, asked = [], [], [], [], set()
    wanted = [[("components", c) for c in g["items"]] for g in groups] + [[("styles", s)] for s in styles]
    for keys in wanted:
        keys = sorted(keys, key=lambda k: -k[1]["layers"])
        known = [(_know(what, item["key"], answers, listed, now), what, item) for what, item in keys]
        placed = any(k and "file" in k for k, _, _ in known)
        for k, what, item in known:
            pair = (what, item["key"])
            closed = bool(k and k.get("closed"))
            if pair in asked or (k and k["fresh"] and not closed):
                continue
            asked.add(pair)
            if closed:
                shut.append((item["layers"], pair))
            elif k and "file" in k:
                old.append((item["layers"], pair))
            elif not placed:
                first.append((item["layers"], pair))
                placed = True
            else:
                rest.append((item["layers"], pair))
    return [pair for batch in (first, rest, old, shut) for _, pair in sorted(batch, key=lambda x: -x[0])]


def nameless(groups, styles, answers, listed, cached, now):
    """The files of the used keys that Figma hasn't named, or did more than a day ago."""
    out = []
    used = [("components", c["key"]) for g in groups for c in g["items"]] + [("styles", s["key"]) for s in styles]
    for what, key in used:
        file_key = (_know(what, key, answers, listed, now) or {}).get("file")
        if not file_key or file_key in out:
            continue
        if file_key not in cached or now - cached[file_key]["at"] >= catalog.FRESH:
            out.append(file_key)
    return out


def look_up(cli, wanted, unnamed=()):
    """Ask the bridge about the first ASK_MAX of `wanted`, and the names of the `unnamed` files,
    and keep the answers. Returns (the new answers, {file key: name}, the lines that say what
    could not be asked)."""
    if not wanted and not unnamed:
        return {}, {}, []
    body = {"components": [], "styles": [], "files": list(unnamed)[:ASK_MAX]}
    for what, key in wanted[:ASK_MAX]:
        body[what].append(key)
    status, resp = cli._request("POST", "/library/keys", body, timeout=ASK_TIMEOUT)
    unknown = ("Which library a component or style is from (unless `figaro ds` read it) and whether it is "
               "still published ")
    if not resp.get("ok"):
        if status == 404:  # an older bridge has no such route
            import cli_extras
            return {}, {}, [unknown + "wasn't asked: the bridge runs older code. Restart it when no other "
                            "agent is using it:  " + cli_extras.start_hint(restart=True)]
        if resp.get("needs_token"):
            return {}, {}, [unknown + "needs a Figma token with library_assets:read, added in the Figaro "
                            "window's settings (⚙ → Figma token)"]
        return {}, {}, [unknown + f"wasn't asked: {resp.get('error') or 'no answer'}"]
    now = time.time()
    new = {f"{what}:{key}": dict(answer, at=now)
           for what in ("components", "styles") for key, answer in (resp.get(what) or {}).items()}
    names = resp.get("names") or {}
    if new or names:
        for answer in new.values():  # a catalogue this run leans on: the save below sweeps
            if answer.get("file"):
                catalog._used(answer["file"])
        try:
            catalog.keep_keys(new, {k: {"name": name, "at": now} for k, name in names.items()})
        except OSError as e:
            say(f"  ⚠ can't keep the answers in {catalog.folder()}: {e.strerror or e}")
    stop = resp.get("stopped")
    lines = [unknown + f"wasn't all asked: {stop['error']}"] if stop else []
    return new, names, lines


# ─── the report ──────────────────────────────────────────────────────────

def _problem(kind, text, items, **more):
    """A problem over one or more entries, with up to AT of the layers that use them, and how
    many layers do: one that uses two of them counts once."""
    layers = list({layer["id"]: layer for item in items for layer in item["at"]}.values())[:AT]
    return dict(more, kind=kind, text=text, layers=layers,
                count=len({number for item in items for number in item["ids"]}))


def _shown(names):
    return ", ".join(f'"{n}"' for n in names[:NAMES]) + (f" +{len(names) - NAMES}" if len(names) > NAMES else "")


def _several(kind, things, tail="", head="", **more):
    """One line for several components and styles: `things` is [(what, name, items)]."""
    counts = [_count(sum(1 for w, _, _ in things if w == word), word)
              for word in ("component", "style") if any(w == word for w, _, _ in things)]
    names = [name for _, name, _ in things]
    return _problem(kind, f"{head}{' and '.join(counts)}{tail} ({_shown(names)})",
                    [i for _, _, items in things for i in items], names=names, **more)


def build(answer, answers, listed, names, now, told=None):
    """(libraries, lines, keys not judged) from the script's answer and what is known. A line of
    a kind in CHECK is something to check, the others are problems. `names` are shown;
    `told`, the ones Figma itself gave within a day (all of `names` without it), are compared with
    the enabled libraries': an older name, or one read off a link, may differ from the library's."""
    told = names if told is None else told
    enabled = answer.get("enabled")
    by_key = {c["key"]: c["library"] for c in enabled or []}
    enabled_names = set(by_key.values())
    libraries, unknown = {}, {"components": 0, "styles": 0, "variables": 0}
    unjudged = 0

    def library(ident, name, file_key):
        return libraries.setdefault(ident, {"name": name, "fileKey": file_key, "components": 0,
                                            "styles": 0, "variables": 0, "collections": []})

    deleted, gone, foreign, closed, elsewhere = [], [], [], [], {}
    hidden, hidden_collections = [], []  # named . or _: maybe a library's hidden parts, a line a kind
    for c in answer["components"]:
        if c.get("noPage"):
            name = (c.get("set") or c)["name"]
            deleted.append(_problem("deleted", f'local component "{name}" was deleted (it is on no page) '
                                    "but is still used", [c], name=name))

    def place(what, what_name, name, items):
        nonlocal unjudged
        known = [(_know(what, i["key"], answers, listed, now), i) for i in items]
        unjudged += sum(1 for k, _ in known if not (k and (k["fresh"] or k.get("closed"))))
        dead = [i for k, i in known if k and k.get("gone") and k["fresh"]]
        where = next((k["file"] for k, _ in known if k and "file" in k), None)
        if where:
            library(where, names.get(where), where)[what] += 1
            if enabled is not None and where in told and told[where] not in enabled_names:
                elsewhere.setdefault(where, []).append((what_name, name, items))
        else:
            unknown[what] += 1
            shut = [i for k, i in known if k and k.get("closed")]
            if shut:
                closed.append((what_name, name, shut))
        if not dead:
            return
        if _hidden(name):
            hidden.append((what_name, name, dead))
            return
        variants = [i["name"] for i in dead if i.get("set")]
        label = f'{what_name} "{name}"'
        if variants:
            label += " (variant " + ", ".join(f'"{v}"' for v in variants[:NAMES]) + (
                f" +{len(variants) - NAMES}" if len(variants) > NAMES else "") + ")"
        gone.append(_problem("unpublished", f"{label} is published no more, or was never in a library "
                             "REST can see", dead, name=name))

    for group in _groups(answer["components"]):
        place("components", "component", group["name"], group["items"])
    for style in answer["styles"]:
        place("styles", "style", style["name"], [style])

    for c in answer["collections"]:
        n = len(c["variables"])
        if c.get("missing"):
            foreign.append(_problem("missing", f"{_count(n, 'bound variable')} that Figma no longer has", [c],
                                    variables=c["variables"]))
            continue
        name = c.get("name") or "?"
        from_library = by_key.get(c.get("key"))
        if from_library:
            same = [ident for ident, lib in libraries.items() if lib["name"] == from_library]
            ident = same[0] if len(same) == 1 else ("name", from_library)
            entry = library(ident, from_library, None)
            entry["variables"] += n
            if c.get("name") and c["name"] not in entry["collections"]:
                entry["collections"].append(c["name"])
            continue
        unknown["variables"] += n
        if enabled is None or not c.get("key"):
            continue  # Figma didn't say what is enabled, or what the collection is: nothing is judged
        if _hidden(name):
            hidden_collections.append(c)
            continue
        listed_names = ", ".join(c["variables"][:NAMES]) + (f", +{n - NAMES}" if n > NAMES else "")
        head = f'{_count(n, "variable")} of collection "{name}" ({listed_names})'
        foreign.append(_problem("foreign", f"{head}: in no enabled library", [c], name=name,
                                variables=c["variables"]))

    out = []
    for lib in libraries.values():
        lib["enabled"] = True if lib["name"] in enabled_names else None
        out.append(lib)
    out.sort(key=lambda x: (-(x["components"] + x["styles"] + x["variables"]), x["name"] or x["fileKey"] or ""))
    if any(unknown.values()):
        out.append(dict(unknown, name=None, fileKey=None, enabled=None, unknown=True))
    # To check, not problems: Figma tells a plugin only of the enabled libraries that have variables,
    # and what is named . or _ is left unpublished on purpose.
    check = [_several("elsewhere", things, fileKey=where,
                      head=f'"{told[where]}", not among the enabled libraries with variables: ')
             for where, things in elsewhere.items()]
    if hidden:
        on = len({number for _, _, items in hidden for item in items for number in item["ids"]})
        check.append(_several("hidden", hidden, f" on {_count(on, 'layer')}",
                              "not published, maybe hidden parts of a library: "))
    if hidden_collections:
        names = [c["name"] for c in hidden_collections]
        variables = [v for c in hidden_collections for v in c["variables"]]
        on = len({number for c in hidden_collections for number in c["ids"]})
        check.append(_problem("hidden", "maybe hidden collections of an enabled library: "
                              f"{_count(len(names), 'collection')} with {_count(len(variables), 'variable')} "
                              f"on {_count(on, 'layer')} ({_shown(names)})", hidden_collections,
                              names=names, variables=variables))
    if closed:
        closed = [_several("closed", closed, " from a library your account can't open")]
    return out, check + deleted + gone + closed + foreign, unjudged


def _where(scope):
    kind = scope.get("type")
    if kind == "file":
        return "in the whole file"
    if kind == "selection":
        return "in the selection"
    if kind == "page":
        return f'on the page "{scope.get("name")}"'
    return f'in "{scope.get("name")}" {scope.get("id")}'


def _library_line(lib):
    if lib.get("unknown"):
        head = "library unknown"
    elif lib["name"]:
        head = f'"{lib["name"]}"' + (" (enabled)" if lib["enabled"] else "")
    else:
        head = f"file https://www.figma.com/design/{lib['fileKey']} (name unknown)"
    counts = ", ".join(_count(lib[k], k[:-1]) for k in ("components", "styles", "variables") if lib[k])
    return f"  {head}: {counts}"


def _problem_line(p):
    layers = ", ".join(f'"{x["name"]}" {x["id"]}' for x in p["layers"])
    more = p["count"] - len(p["layers"])
    return f"  {p['text']}: {layers}" + (f" +{_count(more, 'layer')} more" if more > 0 else "")


def _capped(lines, every):
    if every or len(lines) <= LINES:
        return lines
    return lines[:LINES] + [f"  … {len(lines) - LINES} more (--all)"]


def _partial(answer):
    """The lines that say what was left out."""
    lines = []
    if answer.get("stopped"):
        limit = f"{MAX_LAYERS:,} layers" if answer["stopped"] == "layers" else "the time (--timeout)"
        left = answer.get("pagesLeft") or []
        pages = (f"; pages not read to the end: " + ", ".join(f'"{p}"' for p in left[:5])
                 + (f" +{len(left) - 5}" if len(left) > 5 else "")) if left else ""
        lines.append(f"stopped after {_count(answer['layers'], 'layer')}, at {limit}{pages}: run it on a page "
                     "or a layer for the rest")
    if answer.get("unread"):
        lines.append(f"{_count(answer['unread'], 'thing')} Figma didn't give")
    if answer.get("enabledError"):
        lines.append(f"Figma didn't say which libraries are enabled ({answer['enabledError']}): variables "
                     "aren't judged")
    return lines


def report(args, cli, answer):
    answers, (listed, names) = catalog.key_answers(), _listed()
    cached, groups, now = catalog.file_names(), _groups(answer["components"]), time.time()
    wanted = plan(groups, answer["styles"], answers, listed, now)
    unnamed = nameless(groups, answer["styles"], answers, listed, cached, now)
    used = [("components", c["key"]) for g in groups for c in g["items"]]
    for what, key in used + [("styles", s["key"]) for s in answer["styles"]]:
        leans = (_know(what, key, answers, listed, now) or {}).get("file")
        if leans:
            catalog._used(leans)  # before `look_up` saves: a save sweeps what nothing uses
    new, said_names, notes = look_up(cli, wanted, unnamed)
    answers.update(new)
    told = {k: a["name"] for k, a in cached.items() if now - a["at"] < catalog.FRESH}
    told.update(said_names)
    shown = dict({k: a["name"] for k, a in cached.items()}, **dict(names, **told))
    libraries, found, unjudged = build(answer, answers, listed, shown, time.time(), told)
    check = [p for p in found if p["kind"] in CHECK]
    problems = [p for p in found if p["kind"] not in CHECK]
    partial = _partial(answer)
    if not unjudged:
        notes = []
    elif not notes and any(not (answers.get(f"{what}:{key}") or {}).get("closed")
                           for what, key in wanted[ASK_MAX:]):
        notes = [f"{_count(unjudged, 'key')} not checked, {ASK_MAX} are asked a run: run it again for the rest"]
    elif not notes:
        notes = [f"Figma didn't say whether {_count(unjudged, 'key')} {'is' if unjudged == 1 else 'are'} "
                 "published: run it again"]
    if args.json:
        said = lambda lines: [{k: v for k, v in p.items() if k != "text"} | {"says": p["text"]} for p in lines]
        data = {"ok": True, "file": answer["file"], "fileKey": answer["fileKey"], "scope": answer["scope"],
                "layers": answer["layers"], "libraries": libraries, "check": said(check),
                "problems": said(problems),
                "unchecked": unjudged, "notes": partial + notes}
        print(json.dumps(data, ensure_ascii=False))
        return 0
    where = f"{_where(answer['scope'])} ({_count(answer['layers'], 'layer')})"
    if libraries:
        print(f"Libraries used {where}:")
        print("\n".join(_capped([_library_line(x) for x in libraries], args.all)))
        if (answer.get("enabled") is not None and any(not (x["enabled"] or x.get("unknown")) for x in libraries)
                and not any(p["kind"] == "elsewhere" for p in check)):
            print("  (Figma tells a plugin only which libraries with variables are enabled)")
    else:
        print(f"No library is used {where}.")
    if check:
        print("Check them, none is a problem by itself:")
        print("\n".join(_capped([_problem_line(p) for p in check], args.all)))
    if problems:
        print("Problems:")
        print("\n".join(_capped([_problem_line(p) for p in problems], args.all)))
    elif partial or unjudged or answer.get("enabled") is None:
        print("No problems found in what was checked.")
    else:
        print("No problems: nothing dead or foreign.")
    for line in partial:
        say(f"  ⚠ {line}")
    for line in notes:
        print(line)
    return 0


# ─── --publish ───────────────────────────────────────────────────────────

_PLURALS = (("component", "components", "Components"), ("style", "styles", "Styles"),
            ("variable", "variables", "Variables"), ("collection", "variable collections", "Variable collections"))


def _totals(total):
    parts = [_count(total[k], k if k != "collection" else "variable collection", many)
             for k, many, _ in _PLURALS if total.get(k)]
    return ", ".join(parts)


def _url(answer, item):
    """A link to a component; a style or a variable has no layer to link to."""
    return figma_links.node_url(answer.get("fileKey"), answer["file"], item.get("id"))


_DELETED = "(deleted ones aren't visible to a plugin: Figma's Publish dialog shows them)"


def publish_text(answer, every=False):
    """The lines of `libs --publish`."""
    name, total, items = answer["file"], answer["total"], answer["items"]
    all_of = sum(total.values())
    hidden = f"; {answer['hidden']} hidden left out" if answer.get("hidden") else ""
    checked = all_of - answer.get("failed", 0)
    complete = not answer.get("failed") and not answer.get("stopped")
    if not all_of:
        if not complete:
            return [f'"{name}": nothing was read']
        return [f'"{name}": it has no components, styles or variables to publish{hidden}', _DELETED]
    if complete and not answer["current"] and len(items) == all_of and all(i["status"] == "UNPUBLISHED"
                                                                          for i in items):
        return [f'"{name}" was never published: {_totals(total)}{hidden}']
    if not items:
        where = f'"{name}"' if complete else f'the {checked:,} checked of "{name}"'
        return [f'Nothing new or changed to publish in {where} ({_totals(total)}){hidden}', _DELETED]
    new = sum(1 for i in items if i["status"] == "UNPUBLISHED")
    lines = [f'To publish from "{name}": {new} new, {len(items) - new} changed '
             f"({answer['current']:,} published and unchanged{hidden})"]
    for kind, _, title in _PLURALS:
        of_kind = [i for i in items if i["kind"] == kind]
        if of_kind:
            rows = _by_page(answer, of_kind) if kind == "component" else [
                (_row(answer, i), None) for i in sorted(of_kind, key=_new_first)]
            lines += [f"{title}:", *_capped_pages(rows, every)]
    return lines


def _new_first(item):
    return item["status"] != "UNPUBLISHED", item["name"].casefold()


def _row(answer, item, indent="  "):
    word = "new    " if item["status"] == "UNPUBLISHED" else "changed"
    row = f'{indent}{word} "{item["name"]}"'
    if item.get("collection"):
        row += f" ({item['collection']})"
    url = _url(answer, item)
    return row + (f"  {url}" if url else "")


def _by_page(answer, components):
    """[(line, the page of a new component it stands for, else None)]: the changed ones, then the
    new ones under their pages, in the file's order: a kit keeps sandboxes and drafts unpublished."""
    by_name = sorted(components, key=lambda i: i["name"].casefold())
    rows = [(_row(answer, i), None) for i in by_name if i["status"] != "UNPUBLISHED"]
    pages = dict.fromkeys(i.get("page") for i in components if i["status"] == "UNPUBLISHED")
    for page in pages:
        new = [i for i in by_name if i["status"] == "UNPUBLISHED" and i.get("page") == page]
        rows.append((f'  new on page "{page}" ({len(new)}):', None))
        rows += [(_row(answer, i, "    "), page) for i in new]
    return rows


def _capped_pages(rows, every):
    """`_capped`, which also says how many new ones each page has when some are cut off."""
    lines = _capped([line for line, _ in rows], every)
    if len(lines) == len(rows):
        return lines
    new = {}
    for _, page in rows:
        if page is not None:
            new[page] = new.get(page, 0) + 1
    if any(page is not None for _, page in rows[LINES:]):
        lines[-1] += "; new by page: " + ", ".join(f'"{page}" {n}' for page, n in new.items())
    return lines


def _publish_partial(answer):
    lines = []
    if answer.get("failed"):
        lines.append(f"Figma didn't give the status of {answer['failed']:,}: run it again")
    if answer.get("stopped"):
        pages = answer.get("pagesLeft") or []
        left = [f"pages not read: " + ", ".join(f'"{p}"' for p in pages[:5])
                + (f" +{len(pages) - 5}" if len(pages) > 5 else "")] if pages else []
        if answer.get("unread"):
            left.append(f"{answer['unread']:,} found but not asked about")
        lines.append("stopped at the time limit" + (f" ({'; '.join(left)})" if left else "")
                     + ": run it again with a longer --timeout")
    return lines


# ─── the command ─────────────────────────────────────────────────────────

def run(args, cli):
    scope = args.node_id or "page"
    if args.publish and scope != "page" and scope != "file":
        sys.exit("figaro: libs --publish reads the whole file: give no layer (-T names the file)")
    budget = max(500, int(args.timeout * 1000 * BUDGET))
    code = (publish_code(budget, limit=int(args.timeout * 1000)) if args.publish
            else uses_code(scope, budget))
    status, resp = cli._exec(code, args.timeout, quick=True, import_timeout=LIBRARY_WAIT)
    if args.raw or not resp.get("ok"):
        return cli._emit(resp, raw=args.raw)
    import cli_extras
    cli_extras.report(resp)
    answer = resp.get("value") or {}
    if not args.publish:
        return report(args, cli, answer)
    partial = _publish_partial(answer)
    if args.json:
        items = [dict(i, url=_url(answer, i)) if i.get("id") else i for i in answer["items"]]
        print(json.dumps(dict(answer, items=items, ok=True, notes=partial), ensure_ascii=False))
        return 0
    print("\n".join(publish_text(answer, args.all)))
    for line in partial:
        say(f"  ⚠ {line}")
    return 0
