// The plugin's helpers in plugin/code.js against a stub of Figma:
// links in place of ids, quick reads, --lib, h.inspect, h.shot, fonts and
// Font Awesome, the auto-layout helpers and h.find.
//
//     node tests/commands.test.js
const fs = require("fs");
const path = require("path");
const src = fs.readFileSync(path.join(__dirname, "..", "plugin", "code.js"), "utf8");

const KEY = "AbCdEfGhIjKlMnOpQrStUv";
const MIXED = Symbol("mixed");
const solid = (r, g, b, extra) => Object.assign({ type: "SOLID", visible: true, opacity: 1, color: { r, g, b } }, extra);

// A layer with what Figma's nodes do that the helpers rely on: resize() makes
// both axes FIXED, findAll skips invisible layers inside instances when
// figma.skipInvisibleInstanceChildren is on.
function makeFigma(opts) {
  opts = opts || {};
  const nodes = new Map();
  const loads = [];
  const missingFonts = new Set(opts.missingFonts || []);
  const figma = {
    mixed: MIXED,
    root: { type: "DOCUMENT", name: opts.fileName || "Sandbox 5$", children: [] },
    fileKey: KEY,
    skipInvisibleInstanceChildren: false,
    showUI() {},
    ui: { onmessage: null, posted: [], postMessage(m) { this.posted.push(m); } },
    currentPage: { selection: [] },
    on() {}, off() {},
    commitUndo() { figma.commits = (figma.commits || 0) + 1; },
    triggerUndo() {},
    getNodeById(id) { return nodes.get(String(id)) || null; },
    async getNodeByIdAsync(id) { return nodes.get(String(id)) || null; },
    async getStyleByIdAsync(id) { return (opts.styles || {})[id] || null; },
    variables: {
      async getVariableByIdAsync(id) { return (opts.variables || {})[id] || null; },
      async getVariableCollectionByIdAsync(id) { return (opts.collections || {})[id] || null; },
    },
    async loadFontAsync(f) {
      loads.push(f.family + " " + f.style);
      if (missingFonts.has(f.family)) throw new Error("The font \"" + f.family + "\" could not be loaded");
    },
    async listAvailableFontsAsync() {
      return ["Inter|Regular", "Inter|Bold", "Font Awesome 7 Pro|Light", "Font Awesome 7 Pro|Solid",
              "Font Awesome 6 Free|Solid", "Font Awesome Kit a1b2c3d4e5|Regular",
              "Font Awesome Kit Duotone a1b2c3d4e5|Regular"]
        .map((s) => ({ fontName: { family: s.split("|")[0], style: s.split("|")[1] } }));
    },
    base64Encode(bytes) { return Buffer.from(bytes).toString("base64"); },
  };
  const proto = {
    remove() { this.removed = true; if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); },
    resize(w, h) {
      this.width = w; this.height = h;
      if ("layoutSizingHorizontal" in this) { this.layoutSizingHorizontal = "FIXED"; this.layoutSizingVertical = "FIXED"; }
    },
    findAll(fn) { return descendants(this).filter((n) => !fn || fn(n)); },
    findAllWithCriteria(q) { figma.criteria = (figma.criteria || 0) + 1; return descendants(this).filter((n) => q.types.indexOf(n.type) !== -1); },
    async exportAsync(settings) { this.exported = settings; return new Uint8Array([1, 2, 3]); },
  };
  const inInstance = (n) => { for (let p = n.parent; p; p = p.parent) if (p.type === "INSTANCE") return true; return false; };
  function descendants(n) {
    const out = [];
    for (const c of n.children || []) {
      if (figma.skipInvisibleInstanceChildren && c.visible === false && inInstance(c)) continue;
      out.push(c, ...descendants(c));
    }
    return out;
  }
  // A top-level layer sits on a page, as in Figma, unless the spec says `orphan: true`
  // (a deleted layer Figma still keeps) or is a page itself (a child of the document).
  const home = { type: "PAGE", id: "0:0", name: "Page 1", parent: figma.root, children: [] };
  function build(spec, parent) {
    const top = spec.type === "PAGE" ? figma.root : spec.orphan ? null : home;
    const n = Object.assign(Object.create(proto), { visible: true, removed: false }, spec, { parent: parent || top });
    if (spec.children) {
      let kids = spec.children.map((c) => build(c, n));
      // with the flag on, a layer lists no hidden layer inside an instance
      Object.defineProperty(n, "children", {
        configurable: true,
        get() { return figma.skipInvisibleInstanceChildren ? kids.filter((c) => !(c.visible === false && inInstance(c))) : kids; },
        set(v) { kids = v; },
      });
    }
    nodes.set(n.id, n);
    return n;
  }
  const env = { figma, nodes, loads, build };
  env.api = new Function("figma", "__html__", src + "\nreturn { HELPERS, LIBS };")(figma, "");
  return env;
}

let seq = 0;
async function exec(env, code, extra) {
  const id = "e" + (++seq);
  const posted = env.figma.ui.posted;
  await env.figma.ui.onmessage(Object.assign({ type: "exec", id, code, timeout: 10, quick: true }, extra));
  const reply = posted.find((m) => m.id === id && (m.type === "result" || m.type === "error"));
  const logs = [].concat(...posted.filter((m) => m.id === id && m.type === "log").map((m) => m.lines));
  const value = typeof reply.valueJson === "string" ? JSON.parse(reply.valueJson) : reply.value;
  return Object.assign({}, reply, { value, logs });
}

let failed = 0;
function check(label, actual, expected) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected);
  const ok = a === e;
  if (!ok) failed++;
  console.log(`${ok ? "  ok  " : " FAIL "} ${label}${ok ? "" : `\n         got ${a}\n         want ${e}`}`);
}

// A card as the UI kit has them: auto-layout frame, a two-style title, a
// button instance from a library set, a hidden badge.
function card(env) {
  const set = env.build({ id: "50:1", name: "Button", type: "COMPONENT_SET", key: "setkey", remote: true,
    componentPropertyDefinitions: {
      Size: { type: "VARIANT", defaultValue: "M", variantOptions: ["S", "M", "L"] },
      "Icon#2:0": { type: "INSTANCE_SWAP", defaultValue: "9:9", preferredValues: [{ type: "COMPONENT", key: "pk1" }] },
    },
    children: [{ id: "50:2", name: "Size=M", type: "COMPONENT", key: "compkey", remote: true,
      children: [{ id: "50:3", name: "Icon", type: "FRAME", componentPropertyReferences: { visible: "Show#1:0" } }] }] });
  env.build({ id: "9:9", name: "Star", type: "COMPONENT", key: "starkey" });
  return env.build({
    id: "1:1", name: "Card", type: "FRAME", width: 320, height: 200, x: 10, y: 20,
    layoutMode: "VERTICAL", itemSpacing: 12, primaryAxisAlignItems: "MIN", counterAxisAlignItems: "CENTER",
    layoutWrap: "NO_WRAP", paddingTop: 24, paddingRight: 16, paddingBottom: 24, paddingLeft: 16,
    layoutSizingHorizontal: "FIXED", layoutSizingVertical: "HUG", layoutPositioning: "AUTO",
    cornerRadius: 12, clipsContent: true, opacity: 1, fillStyleId: "S:fill",
    fills: [solid(1, 1, 1, { boundVariables: { color: { type: "VARIABLE_ALIAS", id: "V:1" } } })],
    strokes: [], effects: [{ type: "DROP_SHADOW", visible: true, radius: 8, offset: { x: 0, y: 4 }, spread: 0,
                             color: { r: 0, g: 0, b: 0, a: 0.25 } }],
    boundVariables: { itemSpacing: { type: "VARIABLE_ALIAS", id: "V:2" } },
    explicitVariableModes: { "C:1": "m2" },
    children: [
      { id: "1:2", name: "Title", type: "TEXT", width: 288, height: 24, x: 16, y: 24,
        layoutSizingHorizontal: "FILL", layoutSizingVertical: "HUG", layoutPositioning: "AUTO",
        characters: "Hello world", fontName: MIXED, fontSize: 20, textStyleId: "S:text",
        lineHeight: { unit: "PIXELS", value: 24 }, letterSpacing: { unit: "PIXELS", value: 0 },
        textAlignHorizontal: "LEFT", textCase: "ORIGINAL", textAutoResize: "HEIGHT", hasMissingFont: false,
        hyperlink: null, fills: [solid(0, 0, 0)],
        getRangeAllFontNames() { return [{ family: "Inter", style: "Semi Bold" }, { family: "Inter", style: "Bold" }]; },
        getStyledTextSegments() {
          return [
            { characters: "Hello ", start: 0, end: 6, fontName: { family: "Inter", style: "Semi Bold" }, fontSize: 20,
              textDecoration: "NONE", textCase: "ORIGINAL", fills: [solid(0, 0, 0)], textStyleId: "S:text",
              hyperlink: null, listOptions: { type: "NONE" } },
            { characters: "world", start: 6, end: 11, fontName: { family: "Inter", style: "Bold" }, fontSize: 20,
              textDecoration: "UNDERLINE", textCase: "ORIGINAL", fills: [solid(1, 0, 0)], textStyleId: "",
              hyperlink: { type: "URL", value: "https://example.com" }, listOptions: { type: "NONE" } },
          ];
        } },
      { id: "1:3", name: "Button", type: "INSTANCE", width: 120, height: 40, x: 16, y: 60,
        layoutSizingHorizontal: "HUG", layoutSizingVertical: "HUG", layoutPositioning: "AUTO",
        async getMainComponentAsync() { return set.children[0]; },
        componentProperties: { "Label#1:0": { type: "TEXT", value: "Go" }, "Icon#2:0": { type: "INSTANCE_SWAP", value: "9:9" } },
        children: [
          { id: "I1:3;5:1", name: "Label", type: "TEXT", visible: true, characters: "Go",
            fontName: { family: "Inter", style: "Regular" }, fontSize: 14, textStyleId: "",
            lineHeight: { unit: "AUTO" }, letterSpacing: { unit: "PERCENT", value: 0 },
            textAlignHorizontal: "CENTER", textCase: "ORIGINAL", textAutoResize: "WIDTH_AND_HEIGHT",
            hasMissingFont: false, hyperlink: null,
            getStyledTextSegments() { return [{ characters: "Go", fontName: this.fontName, fontSize: 14 }]; } },
          { id: "I1:3;5:2", name: "Spinner", type: "FRAME", visible: false },
        ] },
      { id: "1:4", name: "Badge", type: "RECTANGLE", visible: false, width: 8, height: 8 },
    ],
  });
}

const kit = () => ({
  styles: { "S:fill": { id: "S:fill", name: "Surface/Card", key: "fillkey", type: "PAINT", remote: true },
            "S:text": { id: "S:text", name: "Heading/H3", key: "textkey", type: "TEXT", remote: true } },
  variables: { "V:1": { id: "V:1", name: "surface/card", key: "v1key", resolvedType: "COLOR", variableCollectionId: "C:1", remote: false },
               "V:2": { id: "V:2", name: "space/md", key: "v2key", resolvedType: "FLOAT", variableCollectionId: "C:1", remote: false } },
  collections: { "C:1": { name: "Tokens", key: "ckey", remote: false,
                          modes: [{ modeId: "m1", name: "Light" }, { modeId: "m2", name: "Dark" }] } },
});

process.exitCode = 1;  // a check that hangs must not pass: only the end sets 0
(async () => {
  // ─── links ──────────────────────────────────────────────────────────────
  {
    const env = makeFigma();
    card(env);
    const url = "https://www.figma.com/design/" + KEY + "/Sandbox-5-?node-id=1-2&t=abc";
    let r = await exec(env, "return (await h.node(" + JSON.stringify(url) + ")).name");
    check("h.node takes a link into this file", r.value, "Title");
    r = await exec(env, "return (await h.resolve('1-3')).name");
    check("h.resolve takes a link-form id", r.value, "Button");
    r = await exec(env, "return (await h.node('I1-3;5-1')).name");
    check("an instance sublayer id in link form", r.value, "Label");
    r = await exec(env, "return await h.node('https://www.figma.com/design/QqQqQqQqQqQqQqQqQqQqQq/X?node-id=1-2')");
    check("a link into another file is refused", [r.type, /another file \(QqQqQqQqQqQqQqQqQqQqQq\).*-T/.test(r.text)], ["error", true]);
    r = await exec(env, "return await h.node('https://www.figma.com/design/" + KEY + "/X')");
    check("a link without node-id says so", [r.type, /has no node-id/.test(r.text)], ["error", true]);
    r = await exec(env, "return [h.link('1:2'), h.link(await h.node('I1:3;5:1'))]");
    check("h.link", r.value, ["https://www.figma.com/design/" + KEY + "/Sandbox-5-?node-id=1-2",
                              "https://www.figma.com/design/" + KEY + "/Sandbox-5-?node-id=I1-3%3B5-1"]);
    env.figma.currentPage.selection = [env.nodes.get("1:2")];
    r = await exec(env, "return h.sel()[0].url");
    check("h.sel gives each layer's link", r.value, "https://www.figma.com/design/" + KEY + "/Sandbox-5-?node-id=1-2");
  }

  // ─── quick reads ────────────────────────────────────────────────────────
  {
    const env = makeFigma();
    card(env);
    let t0 = Date.now();
    let r = await exec(env, "return 1");
    const quickMs = Date.now() - t0;
    check("a quick read: no undo step, no change report", [r.value, env.figma.commits || 0, "changes" in r], [1, 0, false]);
    t0 = Date.now();
    r = await exec(env, "return 1", { quick: false });
    const readMs = Date.now() - t0;
    await new Promise((resolve) => setTimeout(resolve, 200));  // the window after that read
    t0 = Date.now();
    r = await exec(env, 'const n = await h.node("1:2"); if (n.name === "nope") n.name = "x"; return 1;', { quick: false });
    const fullMs = Date.now() - t0;
    check("a normal exec that may write waits for Figma's report; a quick one, or one that only reads, does not",
      [quickMs < 60, readMs < 60, fullMs >= 140, env.figma.commits >= 4], [true, true, true, true]);
  }

  // ─── --lib ──────────────────────────────────────────────────────────────
  {
    const env = makeFigma();
    card(env);
    const grid = { hash: "h1", name: "grid.js",
      code: "export function col(n) { return n * 72; }\nconst GAP = 24;\nmodule.exports.extra = 5;\n" +
            "async function title() { print('reading'); return (await h.node('1:2')).name + ' in ' + figma.root.name; }" };
    let r = await exec(env, "return [lib.col(2), lib.GAP, lib.extra, await lib.title()]", { libs: [grid] });
    check("top-level functions, consts and module.exports become lib.*", r.value, [144, 24, 5, "Title in Sandbox 5$"]);
    check("a lib gets the script's print", r.logs, ["reading"]);
    r = await exec(env, "return lib.col(1)", { libs: [{ hash: "h1", name: "grid.js" }] });
    check("then the hash is enough", r.value, 72);
    const twice = { hash: "h2", name: "twice.js", code: "const twice = (n) => lib.col(n) * 2;" };
    r = await exec(env, "return lib.twice(1)", { libs: [{ hash: "h1", name: "grid.js" }, twice] });
    check("a later lib sees the earlier ones", r.value, 144);
    r = await exec(env, "return 1", { libs: [{ hash: "gone", name: "old.js" }] });
    check("a hash the plugin lost: error and libMissing", [r.type, r.libMissing, /old\.js/.test(r.text)], ["error", ["gone"], true]);
    const broken = { hash: "h3", name: "broken.js",
      code: "function ok() { return 1; }\n\nfunction boom(n) {\n  return n.width.height;\n}" };
    r = await exec(env, "const a = 1;\nreturn lib.boom({});", { libs: [broken] });
    check("an error inside a lib names its file and line", [r.type, r.lib], ["error", { name: "broken.js", line: 4, source: "return n.width.height;" }]);
    check("the script line that called it", [r.line, r.source], [2, "return lib.boom({});"]);
    check("the stack names the lib", /broken\.js:4:\d+/.test(r.stack), true);
    check("…then the script's line, and no other frame",
      r.stack.split("\n").filter((l) => /^\s*at\s/.test(l)).map((l) => (/(broken\.js|script):(\d+):\d+/.exec(l) || [l]).slice(1).join(":")),
      ["broken.js:4", "script:2"]);
    r = await exec(env, "return 1", { libs: [{ hash: "h4", name: "syntax.js", code: "function (" }] });
    check("a lib that does not compile", r.type, "error");
    check("…with no stack: none of its frames is the script's or a lib's", r.stack, null);
    for (let i = 0; i < 52; i++) {
      await exec(env, "return 1", { libs: [{ hash: "n" + i, name: "n.js", code: "const N = " + i }] });
      if (i >= 40) await exec(env, "return 1", { libs: [{ hash: "h1", name: "grid.js" }] });  // keep grid.js in use
    }
    check("the plugin keeps the last 50", [env.api.LIBS.size, env.api.LIBS.has("n0"), env.api.LIBS.has("n51"),
                                           env.api.LIBS.has("h1")], [50, false, true, true]);
    const bases = Array.from(env.api.LIBS.values(), (e) => e.base);
    check("no two kept libs share their lines", new Set(bases).size, bases.length);
    r = await exec(env, "return lib.boom({})", { libs: [broken] });
    check("…so an error still names the right lib", [r.lib && r.lib.name, r.lib && r.lib.line], ["broken.js", 4]);
    const sloppy = { hash: "h5", name: "sloppy.js", code: "function leak() {\n  leaked = 1;\n}" };
    r = await exec(env, "return lib.leak()", { libs: [sloppy] });
    check("a lib runs in strict mode, as a script does, and its lines stay",
      [r.type, /leaked is not defined/.test(r.text), r.lib && r.lib.line], ["error", true, 2]);
  }

  // ─── inspect ────────────────────────────────────────────────────────────
  {
    const env = makeFigma(kit());
    card(env);
    let r = await exec(env, "return await h.inspect('1:1')");
    const v = r.value;
    check("inspect: file, link, count (the hidden badge is not walked)",
      [v.file, v.fileKey, v.url, v.nodes], ["Sandbox 5$", KEY, "https://www.figma.com/design/" + KEY + "/Sandbox-5-?node-id=1-1", 4]);
    const root = v.node;
    check("layout and sizing", [root.layout, root.sizing, root.radius, root.clip],
      [{ mode: "VERTICAL", gap: 12, main: "MIN", cross: "CENTER", pad: [24, 16, 24, 16] }, "FIXED/HUG", 12, true]);
    check("the root has no position", ["x" in root, root.children[0].x], [false, 16]);
    check("fill with its style and variable", [root.fills, root.styles],
      [[{ type: "SOLID", color: "#ffffff", var: "surface/card" }], { fill: "Surface/Card" }]);
    check("shadow", root.effects, [{ type: "DROP_SHADOW", radius: 8, offset: [0, 4], color: "#000000/0.25" }]);
    check("bound variables and modes", [root.vars, root.modes], [{ itemSpacing: "space/md" }, { Tokens: "Dark" }]);
    check("hidden children counted", root.hiddenKids, 1);
    const title = root.children[0];
    check("text: font, style, auto-resize", [title.text, title.font.family, title.font.lineHeight, title.textStyle, title.autoResize],
      ["Hello world", "mixed", "24px", "Heading/H3", "HEIGHT"]);
    check("text segments", title.segments, [
      { text: "Hello ", font: "Inter Semi Bold", size: 20, style: "Heading/H3", fills: [{ type: "SOLID", color: "#000000" }] },
      { text: "world", font: "Inter Bold", size: 20, fills: [{ type: "SOLID", color: "#ff0000" }], decoration: "UNDERLINE",
        link: "https://example.com" }]);
    const button = root.children[1];
    check("instance: component and props (a swap by name)", [button.component, button.props],
      ["Button / Size=M", { "Label#1:0": "Go", "Icon#2:0": "Star" }]);
    check("invisible layers inside the instance are counted too", [button.children.length, button.hiddenKids], [1, 1]);
    // Ids too — what the file already uses goes by id, import by key may not answer
    check("keys: components", v.components, { "Button / Size=M": { id: "50:2", key: "compkey", remote: true, set: "Button", setKey: "setkey" } });
    check("keys: styles", v.styles, { "Surface/Card": { id: "S:fill", key: "fillkey", type: "PAINT", remote: true },
                                      "Heading/H3": { id: "S:text", key: "textkey", type: "TEXT", remote: true } });
    check("keys: variables", v.variables, { "surface/card": { id: "V:1", key: "v1key", type: "COLOR", collection: "Tokens", remote: false },
                                            "space/md": { id: "V:2", key: "v2key", type: "FLOAT", collection: "Tokens", remote: false } });
    check("keys: collections", v.collections, { Tokens: { key: "ckey", remote: false, modes: ["Light", "Dark"] } });

    r = await exec(env, "return await h.inspect('50:1')");
    check("a component set: key and property definitions", [r.value.node.key, r.value.node.remote, r.value.node.propDefs],
      ["setkey", true, { Size: { type: "VARIANT", default: "M", options: ["S", "M", "L"] },
                         "Icon#2:0": { type: "INSTANCE_SWAP", default: "Star", preferred: ["pk1"] } }]);
    check("a layer says which property drives it", r.value.node.children[0].children[0].refs, { visible: "Show#1:0" });
    r = await exec(env, "return await h.inspect('1:1', {depth: 0})");
    check("depth 0: the children are only counted", [r.value.nodes, r.value.node.childrenCut, "children" in r.value.node], [1, 3, false]);
    r = await exec(env, "return await h.inspect('1:1', {hidden: true})");
    check("hidden: true walks hidden layers too", [r.value.nodes, r.value.node.children.length], [6, 3]);
    r = await exec(env, "return await h.inspect('1:1', {maxNodes: 2})");
    check("maxNodes cuts the walk and says so", [r.value.nodes, r.value.cut, r.value.node.childrenCut], [2, true, 1]);
    r = await exec(env, "return await h.inspect.call({aborted: () => true}, '1:1')");
    check("an inspect past its timeout stops", [r.type, /aborted/.test(r.text)], ["error", true]);
  }

  // ─── shot ───────────────────────────────────────────────────────────────
  {
    const env = makeFigma();
    card(env);
    const wide = env.build({ id: "2:1", name: "Page", type: "FRAME", width: 3200, height: 9000 });
    const mid = env.build({ id: "2:2", name: "Hero", type: "FRAME", width: 1000, height: 600 });
    let r = await exec(env, "return [await h.shot('1:1'), await h.shot('2:2'), await h.shot('2:1')]");
    check("default scale: 2×, 1×, at most 1600 px wide", r.value.map((s) => s.scale), [2, 1, 0.5]);
    check("the picture as base64 with its link", [r.value[0].kind, r.value[0].data, r.value[0].size, r.value[0].url, r.value[0].w],
      ["shot", "AQID", 3, "https://www.figma.com/design/" + KEY + "/Sandbox-5-?node-id=1-1", 320]);
    check("export settings", [wide.exported, mid.exported],
      [{ format: "PNG", constraint: { type: "SCALE", value: 0.5 } }, { format: "PNG", constraint: { type: "SCALE", value: 1 } }]);
    await exec(env, "return await h.shot('2:2', {format: 'svg'})");
    check("svg outlines text by default", mid.exported, { format: "SVG", svgOutlineText: true, svgIdAttribute: false });
    await exec(env, "return await h.shot('2:2', {format: 'jpeg', width: 400})");
    check("jpg by width", mid.exported, { format: "JPG", constraint: { type: "WIDTH", value: 400 } });
    await exec(env, "return await h.shot('2:2', {width: 400, absolute: true})");
    check("absolute bounds only when asked", mid.exported,
      { format: "PNG", constraint: { type: "WIDTH", value: 400 }, useAbsoluteBounds: true });
    for (const f of ["svg", "pdf"]) {
      await exec(env, "return await h.shot('2:2', {format: '" + f + "', absolute: true})");
      check(f + " takes absolute bounds too", mid.exported.useAbsoluteBounds, true);
    }
    r = await exec(env, "return await h.shot('2:2', {format: 'gif'})");
    check("an unknown format", [r.type, /png, jpg, svg/.test(r.text)], ["error", true]);
    // Figma exports a hidden layer, and one inside a hidden layer, as an empty 1×1 picture (#11).
    env.build({ id: "2:5", name: "Drawer", type: "FRAME", width: 300, height: 600, visible: false,
                children: [{ id: "2:6", name: "Menu", type: "FRAME", width: 300, height: 40 }] });
    r = await exec(env, "return [await h.shot('2:5'), await h.shot('2:6'), await h.shot('2:2')]");
    check("a hidden layer says so, and one in a hidden layer names it", r.value.map((s) => s.hidden),
      [true, { id: "2:5", name: "Drawer" }, undefined]);
  }

  // ─── fonts ──────────────────────────────────────────────────────────────
  {
    const env = makeFigma({ missingFonts: ["Font Awesome 6 Pro"] });
    const icons = env.build({ id: "3:1", name: "Icons", type: "TEXT", characters: "star bell", fontName: MIXED,
      getRangeAllFontNames() { return [{ family: "Inter", style: "Regular" }, { family: "Font Awesome 6 Pro", style: "Solid" }]; } });
    const plain = env.build({ id: "3:2", name: "Plain", type: "TEXT", characters: "a", fontName: MIXED,
      getRangeAllFontNames() { return [{ family: "Inter", style: "Regular" }, { family: "Inter", style: "Bold" }]; } });
    let r = await exec(env, "return await h.fonts('3:1')".replace("'3:1'", "await h.node('3:1')"));
    check("h.fonts loads the rest and names the missing one", [r.value.loaded, r.value.missing], [1, ["Font Awesome 6 Pro Solid"]]);
    check("…with the Font Awesome installed here",
      /Font Awesome installed here: Font Awesome 7 Pro \(Light, Solid\); Font Awesome Kit a1b2c3d4e5 — custom icons/.test(r.value.note), true);
    check("…and says so in the log", r.logs.length === 1 && r.logs[0] === r.value.note, true);
    r = await exec(env, "return await h.fa()");
    check("h.fa", [r.value.pro, r.value.kit, Object.keys(r.value.families).length],
      ["Font Awesome 7 Pro", "Font Awesome Kit a1b2c3d4e5", 4]);
    r = await exec(env, "await h.setText(await h.node('3:1'), 'x'); return 1");
    check("h.setText refuses a text whose font is missing", [r.type, /fonts not installed/.test(r.text), icons.characters], ["error", true, "star bell"]);
    r = await exec(env, "await h.setText(await h.node('3:2'), 'new'); return 1");
    check("h.setText on a mixed-font text", [r.value, plain.characters, env.loads.indexOf("Inter Bold") !== -1], [1, "new", true]);
    r = await exec(env, "return await h.withFonts(await h.node('3:1'), async () => 'ran')");
    check("h.withFonts runs with a font missing", [r.value, r.logs.length], ["ran", 1]);
  }

  // ─── auto-layout ────────────────────────────────────────────────────────
  {
    const env = makeFigma();
    const box = (id, extra) => Object.assign({ id, name: id, type: "FRAME", width: 100, height: 40,
      layoutSizingHorizontal: "FIXED", layoutSizingVertical: "FIXED", layoutPositioning: "AUTO" }, extra);
    const row = env.build(box("4:1", { layoutMode: "HORIZONTAL", layoutSizingHorizontal: "HUG", children: [
      box("4:2"), Object.assign(box("4:3"), { type: "TEXT", characters: "Long text", fontName: { family: "Inter", style: "Regular" } }),
      box("4:4", { layoutPositioning: "ABSOLUTE" })] }));
    const loose = env.build(box("4:9", { children: [box("4:10")] }));
    let r = await exec(env, "const n = await h.node('4:2'); await h.fill(n); return n.layoutSizingHorizontal");
    check("h.fill", r.value, "FILL");
    check("…warns when the parent hugs that axis", /HUG/.test(r.logs[0] || ""), true);
    r = await exec(env, "await h.fill(await h.node('4:10')); return 1");
    check("h.fill outside auto-layout", [r.type, /only a child of an auto-layout frame can FILL/.test(r.text)], ["error", true]);
    r = await exec(env, "await h.fill(await h.node('4:4'), 'y'); return 1");
    check("h.fill on an absolute child", [r.type, /absolute/.test(r.text)], ["error", true]);
    r = await exec(env, "await h.hug(await h.node('4:9')); return 1");
    check("h.hug on a frame without auto-layout", [r.type, /without a layoutMode/.test(r.text)], ["error", true]);
    r = await exec(env, "const n = await h.node('4:1'); await h.hug(n, 'y'); return [n.layoutSizingHorizontal, n.layoutSizingVertical]");
    check("h.hug one axis", r.value, ["HUG", "HUG"]);
    r = await exec(env, "const n = await h.node('4:1'); await h.fixed(n, 300); return [n.width, n.height, n.layoutSizingHorizontal, n.layoutSizingVertical]");
    check("h.fixed keeps the other axis as it was", r.value, [300, 40, "FIXED", "HUG"]);
    r = await exec(env, "const n = await h.node('4:3'); await h.wrapText(n); return [n.textAutoResize, n.layoutSizingHorizontal]");
    check("h.wrapText in auto-layout", r.value, ["HEIGHT", "FILL"]);
    check("…after its font loaded", env.loads.indexOf("Inter Regular") !== -1, true);
    r = await exec(env, "const n = await h.node('4:3'); await h.wrapText(n, 320); return [n.width, n.textAutoResize]");
    check("h.wrapText to a width", r.value, [320, "HEIGHT"]);
    r = await exec(env, "await h.fill(await h.node('4:2'), 'diagonal'); return 1");
    check("a bad axis", [r.type, /the axis is/.test(r.text)], ["error", true]);
    void row; void loose;
  }

  // ─── find ───────────────────────────────────────────────────────────────
  {
    const env = makeFigma();
    card(env);
    let r = await exec(env, "return h.find(await h.node('1:1'), {type: 'text'}).map((n) => n.name)");
    check("by type, with findAllWithCriteria", [r.value, env.figma.criteria], [["Title", "Label"], 1]);
    check("the flag is back as it was", env.figma.skipInvisibleInstanceChildren, false);
    r = await exec(env, "return h.find(await h.node('1:1'), {nameHas: 'S'}).map((n) => n.name)");
    check("hidden layers inside instances are skipped", r.value, []);
    r = await exec(env, "return h.find(await h.node('1:1'), {nameHas: 'S', hidden: true}).map((n) => n.name)");
    check("…unless hidden: true", r.value, ["Spinner"]);
    r = await exec(env, "return h.find(await h.node('1:1'), {name: 'Badge'}).map((n) => n.id)");
    check("a hidden layer outside an instance is found", r.value, ["1:4"]);
    r = await exec(env, "return h.find(await h.node('1:1'), {textHas: 'wor'})");
    check("by text", r.value, [{ id: "1:2", name: "Title", type: "TEXT", w: 288, h: 24, chars: "Hello world" }]);
    r = await exec(env, "return h.find(await h.node('1:1'), {type: 'frame', textHas: 'x', hidden: true})");
    check("text asked of a type that has none finds nothing", [r.type, r.value], ["result", []]);
    env.figma.skipInvisibleInstanceChildren = true;
    r = await exec(env, "return h.find(await h.node('1:1'), {nameHas: 'S', hidden: true}).map((n) => n.name)");
    check("hidden: true finds them though a script before left the flag on",
      [r.value, env.figma.skipInvisibleInstanceChildren], [["Spinner"], true]);
    env.figma.skipInvisibleInstanceChildren = false;
    env.nodes.get("1:2").characters = "Hello\nworld";
    r = await exec(env, "return h.dumpTree(await h.node('1:1'), {maxDepth: 1})");
    check("tree: a text of two lines stays on its layer's line", r.value.split("\n")[1],
      '  Title [TEXT] 1:2 288×24 "Hello\\nworld"');
  }

  // ─── find in slices, tree caps (the CLI's find and tree) ───────────────
  {
    const busy = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);  // longer than a slice
    // The layer's name, read through a hook: the walk's reads are what the tests watch.
    const spy = (n, hook) => {
      const real = n.name;
      Object.defineProperty(n, "name", { configurable: true, get() { hook(n); return real; } });
    };
    const box = (id, name, extra) => Object.assign({ id, name, type: "FRAME", width: 1, height: 1, children: [] }, extra);
    const ids = (r) => (r.value || []).map((x) => x.id);

    {
      // same results, same order as h.find
      const env = makeFigma();
      card(env);
      for (const q of [{ nameHas: "S" }, { nameHas: "S", hidden: true }, { name: "Badge" }, { type: "TEXT" }, { textHas: "wor" },
                       { nameHas: "e" }]) {
        const a = await exec(env, "return h.find(await h.node('1:1'), " + JSON.stringify(q) + ")");
        const b = await exec(env, "return await h.findAsync(await h.node('1:1'), " + JSON.stringify(q) + ")");
        check("findAsync answers as find does: " + JSON.stringify(q), [b.type, b.value], [a.type, a.value]);
      }
    }
    {
      // an instance's inside is one findAll; its place among the results is where a walk would meet it
      const env = makeFigma();
      env.build(box("9:1", "Frame", { children: [
        box("9:2", "a-inst", { type: "INSTANCE", children: [
          box("9:3", "a-in", { children: [box("9:4", "a-deep"), box("9:5", "a-hid", { visible: false })] }),
          box("9:6", "a-nested", { type: "INSTANCE", children: [box("9:7", "a-last")] })] }),
        box("9:8", "a-after")] }));
      for (const [q, want] of [[{ nameHas: "a-" }, ["9:2", "9:3", "9:4", "9:6", "9:7", "9:8"]],
                               [{ nameHas: "a-", hidden: true }, ["9:2", "9:3", "9:4", "9:5", "9:6", "9:7", "9:8"]]]) {
        const a = await exec(env, "return h.find(await h.node('9:1'), " + JSON.stringify(q) + ")");
        const b = await exec(env, "return await h.findAsync(await h.node('9:1'), " + JSON.stringify(q) + ")");
        check("find through instances keeps findAll's order: " + JSON.stringify(q), [ids(b), ids(a)], [want, want]);
      }
    }
    {
      // b: the flag is on while it reads layers, off in every pause, on again after, put back at the end
      const env = makeFigma();
      const flag = () => env.figma.skipInvisibleInstanceChildren;
      env.build(box("9:1", "Frame", { children: [box("9:2", "a1"), box("9:3", "a2"), box("9:4", "a3")] }));
      const atRead = [], inPause = [];
      let stalled = false;
      spy(env.nodes.get("9:2"), () => {
        atRead.push(flag());
        if (!stalled) { stalled = true; setTimeout(() => inPause.push(flag()), 0); busy(60); }
      });
      const afterPause = [];
      spy(env.nodes.get("9:3"), () => afterPause.push(flag()));  // its first read comes after the pause
      const r = await exec(env, "return await h.findAsync(await h.node('9:1'), {nameHas: 'a'})");
      check("find in slices: all layers, in order", ids(r), ["9:2", "9:3", "9:4"]);
      check("…layers are read with hidden-in-instance skipping on, again after a pause",
        [atRead[0], afterPause[0]], [true, true]);
      check("…and a pause sees the value from before it (another script, an undo)", inPause, [false]);
      check("…which is back at the end", flag(), false);
      env.figma.skipInvisibleInstanceChildren = true;
      const h = await exec(env, "return (await h.findAsync(await h.node('9:1'), {nameHas: 'a', hidden: true})).length");
      check("…and hidden: true leaves the flag as the script before had it", [h.value, flag()], [3, true]);
    }
    {
      // b: also when the walk throws
      const env = makeFigma();
      env.build(box("9:1", "Frame", { children: [box("9:2", "a1"), box("9:3", "a2")] }));
      spy(env.nodes.get("9:3"), () => { throw new Error("node does not exist"); });
      const r = await exec(env, "return await h.findAsync(await h.node('9:1'), {nameHas: 'a'})");
      check("a layer that throws mid-search: the error, the flag back", [r.type, /node does not exist/.test(r.text),
        env.figma.skipInvisibleInstanceChildren], ["error", true, false]);
    }
    {
      // c: a layer deleted in a pause is skipped, not read
      const env = makeFigma();
      env.build(box("9:1", "Frame", { children: [box("9:2", "a1"), box("9:3", "a2"), box("9:4", "a3")] }));
      const gone = env.nodes.get("9:3");
      spy(gone, (n) => { if (n.removed) throw new Error("node does not exist"); });
      let stalled = false;
      spy(env.nodes.get("9:2"), () => {
        if (!stalled) { stalled = true; setTimeout(() => gone.remove(), 0); busy(60); }
      });
      const r = await exec(env, "return await h.findAsync(await h.node('9:1'), {nameHas: 'a'})");
      check("a layer removed during a pause is left out, nothing throws", [r.type, ids(r)], ["result", ["9:2", "9:4"]]);
    }
    {
      // c: …and one found before it was deleted is in the answer: its fields were read when it was found
      const env = makeFigma();
      env.build(box("9:1", "Frame", { children: [box("9:2", "a1"), box("9:3", "a2"), box("9:4", "a3")] }));
      const first = env.nodes.get("9:2");
      let stalled = false;
      spy(first, (n) => { if (n.removed) throw new Error("node does not exist"); });
      spy(env.nodes.get("9:3"), () => {
        if (!stalled) { stalled = true; setTimeout(() => first.remove(), 0); busy(60); }
      });
      const r = await exec(env, "return await h.findAsync(await h.node('9:1'), {nameHas: 'a'})");
      check("a layer deleted after it was found: no throw", [r.type, ids(r), first.removed], ["result", ["9:2", "9:3", "9:4"], true]);
    }
    {
      // b: as Figma does, a hidden layer of an instance can't be read while the flag is on
      const env = makeFigma();
      env.build(box("8:1", "Inst", { type: "INSTANCE", children: [box("8:2", "a-hid", { visible: false })] }));
      spy(env.nodes.get("8:2"), () => { if (env.figma.skipInvisibleInstanceChildren) throw new Error("hidden instance sublayer"); });
      env.figma.skipInvisibleInstanceChildren = true;  // left by a script before, or held by one beside it
      const r = await exec(env, "return await h.findAsync(await h.node('8:1'), {nameHas: 'a', hidden: true})");
      check("hidden: true finds hidden layers though the flag was on", [r.type, ids(r)], ["result", ["8:2"]]);
    }
    {
      // d: Stop and --timeout end the walk at the next slice
      const env = makeFigma();
      env.build(box("9:1", "Frame", { children: [box("9:2", "a1"), box("9:3", "a2"), box("9:4", "a3")] }));
      let later = 0;
      spy(env.nodes.get("9:2"), () => busy(80));
      spy(env.nodes.get("9:3"), () => later++);
      spy(env.nodes.get("9:4"), () => later++);
      const r = await exec(env, "return await h.findAsync(await h.node('9:1'), {nameHas: 'a'})", { timeout: 0.05 });
      check("the deadline ends the search at the next slice: the rest is not read, the flag is back",
        [r.type, /^aborted/.test(r.text), later, env.figma.skipInvisibleInstanceChildren], ["error", true, 0, false]);
    }
    {
      // e: a root that is hidden inside an instance is walked without the skip
      const env = makeFigma();
      env.build(box("8:1", "Inst", { type: "INSTANCE", children: [
        box("8:2", "Hid", { visible: false, children: [box("8:3", "a-x"), box("8:4", "a-y", { visible: false })] })] }));
      const seen = [];
      for (const id of ["8:3", "8:4"]) spy(env.nodes.get(id), () => seen.push(env.figma.skipInvisibleInstanceChildren));
      let r = await exec(env, "return await h.findAsync(await h.node('8:2'), {nameHas: 'a'})");
      check("find under a hidden layer of an instance: no throw, everything under it, flag off",
        [r.type, ids(r), [...new Set(seen)]], ["result", ["8:3", "8:4"], [false]]);
      r = await exec(env, "return await h.findAsync(await h.node('8:1'), {nameHas: 'a'})");
      check("…while from the instance itself its hidden layers stay skipped", [r.type, ids(r)], ["result", []]);
    }
    {
      // the CLI's tree: hidden layers of instances, the cap, depth, the deadline
      const env = makeFigma();
      const flag = () => env.figma.skipInvisibleInstanceChildren;
      const inst = env.build(box("7:2", "Inst", { type: "INSTANCE", children: [box("7:3", "Vis"), box("7:4", "Hid", { visible: false })] }));
      const kids = inst.children;
      // as Figma does with the flag on: an instance does not list its hidden layers
      Object.defineProperty(inst, "children", { get: () => (flag() ? kids.filter((c) => c.visible !== false) : kids) });
      const frame = env.build(box("7:1", "Frame", { children: [box("7:5", "Plain")] }));
      frame.children.push(inst);
      const tree = async (opts, id) => (await exec(env, "return h.dumpTree(await h.node('" + (id || "7:1") + "'), " + JSON.stringify(opts) + ")")).value;
      let t = await tree({ skipHidden: true });
      check("tree skipHidden: hidden layers of instances are left out, the flag is back",
        [/Vis/.test(t), /Hid/.test(t), flag()], [true, false, false]);
      t = await tree({ skipHidden: false });
      check("…skipHidden false shows them", [/Hid/.test(t), flag()], [true, false]);
      env.figma.skipInvisibleInstanceChildren = true;
      t = await tree({ skipHidden: false });
      check("…and puts back what a script before had left", [/Hid/.test(t), flag()], [true, true]);
      t = await tree({});
      check("a script that names none of the options: the flag as it was, nothing is cut", [/Hid/.test(t), flag()], [false, true]);
      env.figma.skipInvisibleInstanceChildren = false;
      t = await tree({});
      check("…and with it off the hidden layers are shown", [/Hid/.test(t), flag()], [true, false]);

      // a hidden layer inside an instance as the root
      const seen = [];
      const hid = kids[1];
      hid.children = [env.build(box("6:2", "Under"), hid)];
      spy(env.nodes.get("6:2"), () => seen.push(flag()));
      t = await tree({ skipHidden: true }, "7:4");
      check("tree of a layer hidden inside an instance: no throw, walked without the skip",
        [/Under/.test(t), seen], [true, [false]]);

      spy(env.nodes.get("7:5"), () => { throw new Error("node does not exist"); });
      const bad = await exec(env, "return h.dumpTree(await h.node('7:1'), {skipHidden: true})");
      check("a layer that throws mid-tree: the flag is back", [bad.type, flag()], ["error", false]);
    }
    {
      // the cap
      const env = makeFigma();
      const many = (n) => { const c = []; for (let i = 0; i < n; i++) c.push(box("5:" + i, "L" + i)); return c; };
      env.build(box("4:1", "Big", { children: many(3005) }));
      env.build(box("4:2", "Exact", { children: many(2999) }));
      const tree = async (id, opts) => {
        const r = await exec(env, "return h.dumpTree(await h.node('" + id + "'), " + JSON.stringify(opts) + ")");
        return { lines: r.value.split("\n"), logs: r.logs };
      };
      let t = await tree("4:1", { maxLines: 3000 });
      check("tree stops at the cap and says so beside the tree, not in it",
        [t.lines.length, t.lines[2999], t.logs.length, /⚠ tree: stopped at 3000 lines.*--depth/.test(t.logs[0])],
        [3000, "  L2998 [FRAME] 5:2998 1×1", 1, true]);
      t = await tree("4:2", { maxLines: 3000 });
      check("…a tree of exactly the cap is whole, with no such line", [t.lines.length, t.logs], [3000, []]);
      t = await tree("4:1", {});
      check("…and without the option nothing is cut", [t.lines.length, t.logs], [3006, []]);
    }
    {
      // depth: the children of a layer at the depth limit are not read
      const env = makeFigma();
      env.build(box("3:1", "Top", { children: [box("3:2", "Deep", { children: [box("3:3", "Deeper")] })] }));
      const deep = env.nodes.get("3:2");
      const kids = deep.children;
      let reads = 0;
      Object.defineProperty(deep, "children", { get() { reads++; return kids; } });
      const r = await exec(env, "return h.dumpTree(await h.node('3:1'), {maxDepth: 1})");
      check("tree --depth: the layers past it are neither listed nor read", [r.value.split("\n").length, reads], [2, 0]);
    }
    {
      // the deadline reaches a long walk
      const env = makeFigma();
      const c = []; for (let i = 0; i < 10; i++) c.push(box("2:" + i, "N" + i));
      env.build(box("2:99", "Many", { children: c }));
      for (const n of env.nodes.get("2:99").children) spy(n, () => busy(30));
      const r = await exec(env, "return h.dumpTree(await h.node('2:99'), {skipHidden: true, maxLines: 3000})", { timeout: 0.05 });
      check("tree with the CLI's options stops at --timeout", [r.type, /^aborted/.test(r.text), env.figma.skipInvisibleInstanceChildren],
        ["error", true, false]);
    }
  }

  // ─── a layer on no page ─────────────────────────────────────────────────
  {
    const env = makeFigma();
    card(env);
    env.build({ id: "7:1", name: "Old Set", type: "COMPONENT_SET", orphan: true, children: [
      { id: "7:2", name: "Size=M", type: "COMPONENT", children: [] }] });
    const warns = (r) => r.logs.filter((l) => /is on no page/.test(l));
    let r = await exec(env, "const a = await h.node('7:1'); const b = await h.node('7:1'); return [a.id, b.id]");
    check("h.node returns a layer on no page, and warns once", [r.value, warns(r).length], [["7:1", "7:1"], 1]);
    check("…the warning names the id and what to expect", /7:1 "Old Set" is on no page.*remove\(\) may be refused/.test(warns(r)[0]), true);
    r = await exec(env, "await h.resolve('7:1'); await figma.getNodeByIdAsync('7:1'); await figma.getNodeByIdAsync('7:2'); return 1");
    check("resolve and getNodeByIdAsync warn too, once per id", warns(r).map((l) => l.split(" ")[1]), ["7:1", "7:2"]);
    r = await exec(env, "await h.node('1:1'); await h.resolve('1:2'); await figma.getNodeByIdAsync('1:1'); return 1");
    check("a layer on a page makes no warning", warns(r).length, 0);
    r = await exec(env, "await h.node('7:1'); return 1");
    check("the next run warns again", warns(r).length, 1);
    r = await exec(env, "return await h.inspect('7:1')");
    check("inspect --json gets noPage: true", r.value.noPage, true);
    r = await exec(env, "return await h.inspect('1:1')");
    check("…and nothing for a layer on a page", [r.value.noPage, "node" in r.value], [undefined, true]);
    r = await exec(env, "return await h.node('8:8')");
    check("no such node: says Figma may not have it yet",
      [r.type, /Figma's MCP, another person/.test(r.text), /wait a few seconds/.test(r.text)], ["error", true, true]);
    r = await exec(env, "return await figma.getNodeByIdAsync('8:8')");
    check("the getNodeByIdAsync line says it too", r.logs.filter((l) => /wait a few seconds/.test(l)).length, 1);
  }

  // ─── tree says what it left out ──────────────────────────────────────────
  {
    const env = makeFigma();
    card(env);
    const NOTE = /layers hidden inside instances are left out: --hidden shows them/;
    // [the hidden layer is in the tree, the note is in the tree, the note is printed]
    const tree = async (id, o, name) => {
      const r = await exec(env, "return h.dumpTree(await h.node('" + id + "'), " + JSON.stringify(o) + ")");
      return [r.value.includes(name || "Spinner"), NOTE.test(r.value), r.logs.filter((l) => NOTE.test(l)).length];
    };
    check("tree without the hidden layers of instances says so, beside the tree", await tree("1:1", { skipHidden: true }), [false, false, 1]);
    check("…with them it says nothing", await tree("1:1", { skipHidden: false }), [true, false, 0]);
    check("…nor with no instance opened", await tree("1:1", { skipHidden: true, maxDepth: 1 }), [false, false, 0]);
    check("…nor for a script that names no option", await tree("1:1", {}), [true, false, 0]);
    const box = (id, name, extra) => Object.assign({ id, name, type: "FRAME", width: 1, height: 1, children: [] }, extra);
    env.build(box("8:1", "Inst", { type: "INSTANCE", children: [
      box("8:2", "Row", { children: [box("8:3", "Ghost", { visible: false })] }),
      box("8:4", "Off", { visible: false, children: [box("8:5", "Nested", { type: "INSTANCE", children: [box("8:6", "Dim", { visible: false })] })] })] }));
    check("a root that is a layer of an instance: its hidden layers are left out, and it says so",
      await tree("8:2", { skipHidden: true }, "Ghost"), [false, false, 1]);
    check("a root hidden inside an instance: all is shown, an instance in it too, and nothing says otherwise",
      await tree("8:4", { skipHidden: true }, "Dim"), [true, false, 0]);
    // a flag left on by a script before: Figma refuses to read a layer hidden inside an instance
    const spinner = env.nodes.get("I1:3;5:2");
    Object.defineProperty(spinner, "visible", { get() { if (env.figma.skipInvisibleInstanceChildren) throw new Error("does not exist"); return false; } });
    env.figma.skipInvisibleInstanceChildren = true;
    const r = await exec(env, "return h.dumpTree(await h.node('I1:3;5:2'), {skipHidden: true})");
    check("tree of a hidden layer works with the skip flag left on, and leaves it as it was",
      [r.type, /Spinner/.test(r.value), env.figma.skipInvisibleInstanceChildren], ["result", true, true]);
  }

  // ─── find file ──────────────────────────────────────────────────────────
  {
    const env = makeFigma();
    const btn = (id, name) => ({ id, name, type: "COMPONENT", width: 10, height: 10, children: [] });
    const p1 = env.build({ type: "PAGE", id: "0:1", name: "Cover", children: [btn("1:1", "Hero"), btn("1:2", "Button/Cover")] });
    const p2 = env.build({ type: "PAGE", id: "0:2", name: "Buttons", children: [btn("2:1", "Button/Primary"), btn("2:2", "Button/Ghost")] });
    const p3 = env.build({ type: "PAGE", id: "0:3", name: "Forms", children: [btn("3:1", "Input"), btn("3:2", "Button/Form")] });
    env.figma.root.children.push(p1, p2, p3);
    let r = await exec(env, "return h.find(await h.resolve('file'), {nameHas: 'Button'})");
    check("find file searches every page and names each result's page",
      r.value.map((x) => [x.id, x.page, x.pageId]),
      [["1:2", "Cover", "0:1"], ["2:1", "Buttons", "0:2"], ["2:2", "Buttons", "0:2"], ["3:2", "Forms", "0:3"]]);
    env.figma.currentPage = p1;  // the designer has the Cover page open
    r = await exec(env, "return h.find(await h.resolve('page'), {nameHas: 'Button'}).map((x) => x.id)");
    check("page is still only the page the designer has open: its match, none from the other pages",
      [r.type, r.value], ["result", ["1:2"]]);
    // the deadline: a slow page, a one-second run, a second page that never gets its turn
    let later = 0;
    p1.loadAsync = () => new Promise((res) => setTimeout(res, 1300));
    p2.loadAsync = p3.loadAsync = async () => { later++; };
    r = await exec(env, "return h.find(await h.resolve('file'), {nameHas: 'Button'})", { timeout: 1 });
    check("find file stops at the script's deadline, on the page that was loading: no later page loaded",
      [r.type, /^aborted: loadAsync\(\) did not answer before --timeout ran out/.test(r.text), later], ["error", true, 0]);
    // findAsync, what the CLI calls: it ends just before the deadline and keeps what it has
    later = 0;
    delete p1.loadAsync;
    p2.loadAsync = () => new Promise((res) => setTimeout(res, 1600));
    r = await exec(env, "return h.findAsync(await h.resolve('file'), {nameHas: 'Button'})", { timeout: 1.2 });
    check("find file by findAsync: out of time, it gives what it has found and says how many pages it searched",
      [r.type, (r.value || []).map((x) => x.id), later, r.logs.filter((l) => /ran out after 1 of 3 pages/.test(l)).length],
      ["result", ["1:2"], 0, 1]);
    r = await exec(env, "return h.findAsync(await h.resolve('file'), {nameHas: 'No such layer'})", { timeout: 1.2 });
    check("…with nothing found and pages left it fails, with the same text",
      [r.type, /^aborted: find file: --timeout ran out after 1 of 3 pages, so there may be more/.test(r.text), later], ["error", true, 0]);
    p2.loadAsync = async () => { throw new Error("no such page"); };
    r = await exec(env, "return h.findAsync(await h.resolve('file'), {nameHas: 'Button'})");
    check("…a page that fails to load is still an error", [r.type, /no such page/.test(r.text)], ["error", true]);
    delete p2.loadAsync; delete p3.loadAsync;
    {
      const FIND = "return h.findAsync(await h.resolve('file'), {nameHas: 'Button'})";
      const ms = (n) => { const t = Date.now(); while (Date.now() - t < n) {} };
      const pause = (n) => new Promise((res) => setTimeout(res, n));
      // `count` pages of one button each, whose name takes `slow` ms to read
      const file = (count, slow, per) => {
        const e = makeFigma();
        for (let i = 0; i < count; i++) {
          const kids = [];
          for (let k = 0; k < (per || 1); k++) kids.push(btn(i + 1 + ":" + k, "Button"));
          const p = e.build({ type: "PAGE", id: "0:" + (i + 1), name: "P" + i, children: kids });
          if (slow) for (const n of p.children) Object.defineProperty(n, "name", { get() { ms(slow); return "Button"; } });
          e.figma.root.children.push(p);
        }
        return e;
      };
      const ranOut = (x) => x.logs.filter((l) => /--timeout ran out/.test(l)).length;
      // another script in the pause takes CURRENT_PRINT with it
      let e = file(3);
      e.figma.root.children[1].loadAsync = () => pause(2000);
      const going = exec(e, FIND, { timeout: 0.8 });
      await pause(30);
      const other = await exec(e, "return 1");
      r = await going;
      check("find file out of time beside another script: the warning is its own", [r.value.length, ranOut(r), other.logs], [1, 1, []]);
      e = file(3);
      r = await exec(e, FIND, { timeout: 0.4 });
      check("…a short --timeout still searches", [r.value.length, ranOut(r)], [3, 0]);
      e = file(1, 0, 1);
      const only = e.figma.root.children[0].children[0];
      Object.defineProperty(only, "name", { get() { ms(200); return "Button"; } });
      r = await exec(e, FIND, { timeout: 0.5 });
      check("…a page searched to its end counts, though the time was up by then", [r.type, (r.value || []).length, ranOut(r)], ["result", 1, 0]);
      e = file(2, 15, 60);
      r = await exec(e, FIND, { timeout: 0.6 });
      check("…out of time in the middle of a page, it keeps what that page gave",
        [r.type, !!r.value && r.value.length > 0 && r.value.length < 60, r.logs.filter((l) => /after 0 of 2 pages/.test(l)).length], ["result", true, 1]);
      // pages under a slice each still let go between them
      e = file(30, 10);
      let last = Date.now(), freeze = 0;
      const beat = setInterval(() => { freeze = Math.max(freeze, Date.now() - last); last = Date.now(); }, 5);
      r = await exec(e, FIND);
      const byName = freeze;
      last = Date.now(); freeze = 0;
      await exec(e, FIND.replace("{nameHas", "{type: 'COMPONENT', nameHas"));
      clearInterval(beat);
      check("…nor when a search by type takes each page in one call", freeze > 0 && freeze < 250, true);
      freeze = byName;
      check("small pages add up to one slice: no long freeze over many of them", [r.value.length, freeze > 0 && freeze < 250], [30, true]);
      const stop = e.figma.ui.onmessage({ type: "exec", id: "stop1", code: FIND, timeout: 60, quick: true });
      setTimeout(() => e.figma.ui.onmessage({ type: "abort", id: "stop1" }), 60);
      await stop;
      check("…and Stop gets in between them", e.figma.ui.posted.filter((m) => m.id === "stop1").map((m) => m.type), ["error"]);
    }
    r = await exec(env, "return h.findAsync(await h.resolve('file'), {nameHas: 'Button'})");
    check("…and a search that ends in time says nothing", [r.value.length, r.logs.length], [4, 0]);
    // the cap
    const many = [];
    for (let i = 0; i < 520; i++) many.push(btn("5:" + i, "Item " + i));
    const p4 = env.build({ type: "PAGE", id: "0:4", name: "Big", children: many });
    env.figma.root.children.push(p4);
    r = await exec(env, "return h.find(await h.resolve('file'), {nameHas: 'Item'})");
    check("find file stops at 500 layers and says so",
      [r.value.length, r.logs.filter((l) => /stopped at 500 layers/.test(l)).length], [500, 1]);
    r = await exec(env, "return h.findAsync(await h.resolve('file'), {nameHas: 'Item'})");
    check("…by findAsync too", [r.value.length, r.logs.filter((l) => /stopped at 500 layers/.test(l)).length], [500, 1]);
    r = await exec(env, "return h.findAsync(await h.resolve('file'), {nameHas: 'No such layer'})");
    check("a whole file searched with nothing found is an empty answer, not an error", [r.type, r.value, r.logs], ["result", [], []]);
  }

  console.log(failed ? `\n${failed} FAILED` : "\nall command checks passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
