// The exec core in plugin/code.js against a stub of Figma that reports
// edits the way Figma does — `documentchange` in a batch a moment after them —
// and keeps an undo stack: what a script changed, one Cmd+Z step per script,
// read-only rollback, whose change it was, a script that only reads answering
// at once and the window after it, `undo`, line numbers in errors, the guarded
// `figma`.
//
//     node tests/exec.test.js
const fs = require("fs");
const path = require("path");
const src = fs.readFileSync(path.join(__dirname, "..", "plugin", "code.js"), "utf8");
const html = fs.readFileSync(path.join(__dirname, "..", "plugin", "ui.html"), "utf8");

// "+5:1 Box" creates ("+8:1 Home @PAGE": a page), "-5:1" deletes, "~1:1 Card fills strokes" changes
// properties ("~1:1 Card y=10" sets a value the layer then has), "s9 Brand"
// creates a style.
function parse(spec, origin) {
  const [head, name, ...props] = spec.split(" ");
  const op = head[0], id = head.slice(1);
  // A deleted node is a RemovedNode: id, type and `removed`, no name.
  const node = op === "-" ? { id, type: "FRAME", removed: true } : { id, name, type: "FRAME", removed: false };
  // "+5:2 Label ^5:1": made inside 5:1
  const up = props.find((p) => p[0] === "^");
  if (up) node.parent = { id: up.slice(1) };
  const kind = props.find((p) => p[0] === "@");
  if (kind) node.type = kind.slice(1);
  if (op === "+") return { origin, type: "CREATE", id, node };
  if (op === "-") return { origin, type: "DELETE", id, node };
  if (op === "~") {
    const values = {};
    const properties = props.map((p) => {
      const i = p.indexOf("=");
      if (i < 0) return p;
      const raw = p.slice(i + 1);
      try { values[p.slice(0, i)] = JSON.parse(raw); } catch (e) { values[p.slice(0, i)] = raw; }
      return p.slice(0, i);
    });
    return { origin, type: "PROPERTY_CHANGE", id, node, properties, values };
  }
  if (op === "s") return { origin, type: "STYLE_CREATE", id, style: { name } };
  throw new Error("bad spec " + spec);
}

function makeFigma() {
  const handlers = [];
  const posted = [];
  const shown = [];
  const saved = [];
  const fontLoads = [];
  const undo = { steps: [], pending: [], log: [], reverted: [] };
  const nodes = new Map([["1:1", { id: "1:1", name: "Card", type: "FRAME" }]]);
  const made = new Map();  // nodes created by edit(), to remove some with a parent
  const gone = new Map();  // deleted nodes, for an undo to bring back
  const keepAlive = new Set();  // nodes an undo fails to remove (a broken Figma)
  const others = {};  // listeners of the events but documentchange: selectionchange, currentpagechange
  // Variables the script can edit: setValueForMode changes what a comparison before and after sees.
  const variableList = ["Brand", "Accent", "Gap"].map((name, i) => {
    const v = { id: "VariableID:" + i, name, resolvedType: "COLOR", variableCollectionId: "c1",
      valuesByMode: { m1: { r: 0, g: 0, b: 0 } }, scopes: ["ALL_SCOPES"], description: "", codeSyntax: {} };
    v.setValueForMode = (mode, value) => { v.valuesByMode = Object.assign({}, v.valuesByMode, { [mode]: value }); };
    return v;
  });
  // The document follows the edits, and an undo puts it back.
  const apply = (changes) => {
    for (const c of changes) {
      if (c.type === "CREATE") nodes.set(c.id, c.node);
      if (c.type === "DELETE") { gone.set(c.id, nodes.get(c.id) || c.node); nodes.delete(c.id); }
      const n = c.values && nodes.get(c.id);
      if (n) {
        c.before = {};
        for (const k of Object.keys(c.values)) { c.before[k] = n[k]; n[k] = c.values[k]; }
      }
    }
  };
  const unapply = (changes) => {
    for (const c of changes.slice().reverse()) {
      if (c.type === "SELECTION") { figma.currentPage = c.page; figma.currentPage.selection = c.selection; continue; }
      if (c.type === "CREATE" && !keepAlive.has(c.id)) nodes.delete(c.id);
      if (c.type === "DELETE") nodes.set(c.id, gone.get(c.id) || { id: c.id, name: "?", type: "FRAME" });
      const n = c.before && nodes.get(c.id);
      if (n) for (const k of Object.keys(c.before)) { if (c.before[k] === undefined) delete n[k]; else n[k] = c.before[k]; }
    }
  };
  let buffer = [];
  let timer = null;
  let failSave = false;
  let saveDelay = 0;
  let hangVariables = false;
  let listCalls = 0, hangAfter = Infinity;
  // Figma batches its reports ~100 ms after an edit; 20 ms here.
  const emit = (changes) => {
    buffer.push(...changes);
    if (!timer) {
      timer = setTimeout(() => {
        timer = null;
        const batch = buffer;
        buffer = [];
        for (const fn of handlers.slice()) fn({ documentChanges: batch });
      }, 20);
    }
  };
  const figma = {
    root: { name: "Draft", children: [{ id: "0:1" }] },
    fileKey: "KEY",
    showUI(h) { shown.push(h); },
    ui: { onmessage: null, postMessage(m) { posted.push(m); } },
    currentPage: { id: "0:1", selection: [] },
    variables: {
      setValueForMode() {},
      getVariableByIdAsync: () => Promise.resolve(null),
      getLocalVariablesAsync: () => (hangVariables || ++listCalls > hangAfter) ? new Promise(() => {}) : Promise.resolve(variableList),
      // An import by key that never settles, as in a draft; "gone" is a key Figma refuses.
      importVariableByKeyAsync: (key) => key === "gone"
        ? Promise.reject(new Error("could not find variable with key")) : new Promise(() => {}),
    },
    importComponentByKeyAsync: () => new Promise(() => {}),
    // An import by key that answers, slowly, as one from a large library does.
    importStyleByKeyAsync: () => new Promise((r) => setTimeout(() => r({ name: "Style" }), 150)),
    // A library call that never settles, as figma.teamLibrary sometimes does.
    teamLibrary: { getAvailableLibraryVariableCollectionsAsync: () => new Promise(() => {}) },
    on(event, fn) {
      if (event === "documentchange") handlers.push(fn);
      else (others[event] = others[event] || []).push(fn);
    },
    off(event, fn) {
      const list = event === "documentchange" ? handlers : others[event] || [];
      const i = list.indexOf(fn);
      if (i !== -1) list.splice(i, 1);
    },
    commitUndo() {
      undo.log.push("commit");
      if (undo.pending.length) { undo.steps.push(undo.pending); undo.pending = []; }
    },
    triggerUndo() {
      undo.log.push("undo");
      // As in Figma: edits not yet committed go together with the
      // step before them.
      const reverted = undo.pending.concat(undo.steps.pop() || []);
      undo.pending = [];
      const doc = reverted.filter((c) => c.type !== "SELECTION");  // a selection change is never reported
      undo.reverted.push(doc.map((c) => c.id));
      unapply(reverted);
      if (reverted.length > doc.length) fire("selectionchange");
      if (doc.length) {
        emit(doc.map((c) => ({ origin: "LOCAL", type: "PROPERTY_CHANGE", id: c.id,
          node: c.node, properties: ["undo"] })));
      }
    },
    getNodeById(id) { return nodes.get(String(id)) || null; },
    async getNodeByIdAsync(id) { return nodes.get(String(id)) || null; },
    async saveVersionHistoryAsync(title) {
      if (saveDelay) await new Promise((r) => setTimeout(r, saveDelay));
      if (failSave) throw new Error("no edit access");
      saved.push(title);
      return { id: "v" + saved.length };
    },
    async loadFontAsync(font) { fontLoads.push(font.family + " " + font.style); },
    // Figma's pictures: it takes PNG, JPEG and GIF, and names an image by a hash of its bytes.
    base64Decode(text) { return new Uint8Array(Buffer.from(text, "base64")); },
    createImage(bytes) {
      const png = bytes[0] === 0x89 && bytes[1] === 0x50;
      if (!png) throw new Error("Image type is unsupported");
      return { hash: require("crypto").createHash("sha1").update(bytes).digest("hex") };
    },
    // A script's edits: they wait in the undo stack until committed.
    edit(...specs) {
      const changes = specs.map((s) => parse(s, "LOCAL"));
      for (const c of changes) if (c.type === "CREATE") made.set(c.id, c.node);
      apply(changes);
      undo.pending.push(...changes);
      emit(changes);
    },
    // What Figma does inside addComponentProperty: it closes an undo step.
    splitUndo() {
      if (undo.pending.length) { undo.steps.push(undo.pending); undo.pending = []; }
    },
    // A node removed with its parent: Figma reports only the parent's removal.
    removeWith(parent, ...children) {
      for (const id of children) made.get(id).removed = true;
      figma.edit("-" + parent);
    },
    remoteEdit(...specs) { emit(specs.map((s) => parse(s, "REMOTE"))); },
  };
  // Someone working in Figma by hand: each action is its own undo step.
  const userEdit = (...specs) => {
    const changes = specs.map((s) => parse(s, "LOCAL"));
    apply(changes);
    undo.steps.push(changes);
    emit(changes);
  };
  // Figma changing layers itself, as in a large file that was just opened:
  // reported as local, never an undo step.
  const figmaEdit = (...specs) => {
    const changes = specs.map((s) => parse(s, "LOCAL"));
    apply(changes);
    emit(changes);
  };
  const fire = (event) => { for (const fn of (others[event] || []).slice()) fn({}); };
  // The designer selects layers, or switches to another page: Figma keeps it as a Cmd+Z step of its own,
  // reports it in no documentchange, and fires selectionchange or currentpagechange — or, `folded`, none
  // (one event for several steps).
  const pick = (ids, page, folded) => {
    undo.steps.push([{ type: "SELECTION", page: figma.currentPage, selection: figma.currentPage.selection }]);
    if (page) figma.currentPage = { id: page, selection: [] };
    figma.currentPage.selection = ids.map((id) => ({ id }));
    if (!folded) fire(page ? "currentpagechange" : "selectionchange");
  };
  return { figma, handlers, posted, shown, saved, fontLoads, undo, userEdit, figmaEdit, nodes, keepAlive, others, fire, pick,
           failSaves() { failSave = true; }, slowSaves(ms) { saveDelay = ms; }, hangVariableList() { hangVariables = true; }, hangListAfter(n) { hangAfter = n; },
           variableList };
}

function load(patch) {
  const env = makeFigma();
  env.api = new Function("figma", "__html__", (patch ? patch(src) : src) +
    "\nreturn { HISTORY, OUTSIDE, RUNS, ABORTED, GATES, markAborted, SCRIPT_LINE_OFFSET, codeMayWrite, whyMayWrite };")(env.figma, html);
  return env;
}

// The reply as the bridge sees it: the value parsed, the log lines gathered.
let seq = 0;
async function send(env, msg) {
  const id = (msg.type === "undo" ? "u" : "e") + (++seq);
  await env.figma.ui.onmessage(Object.assign({ id }, msg));
  const reply = env.posted.find((m) => m.id === id && (m.type === "result" || m.type === "error"));
  const logs = [].concat(...env.posted.filter((m) => m.id === id && m.type === "log").map((m) => m.lines));
  const value = typeof reply.valueJson === "string" ? JSON.parse(reply.valueJson) : reply.value;
  return Object.assign({}, reply, { value, logs });
}
const exec = (env, code, opts) => send(env, Object.assign({ type: "exec", code, timeout: 10 }, opts));
const undoLast = (env, opts) => send(env, Object.assign({ type: "undo" }, opts));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let failed = 0;
function check(label, actual, expected) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected);
  const ok = a === e;
  if (!ok) failed++;
  console.log(`${ok ? "  ok  " : " FAIL "} ${label}${ok ? "" : `\n         got ${a}\n         want ${e}`}`);
}

process.exitCode = 1;  // a check that hangs must not pass: only the end sets 0
(async () => {
  // ─── a script that reads layers for long is told how to read less ───────
  {
    const env = load((s) => s.replace("const HEAVY_MS = 5000;", "const HEAVY_MS = 60;"));
    const busy = "const t = Date.now(); while (Date.now() - t < 90) {} ";
    const heard = async (code, opts) => (await exec(env, code, opts)).notice || "";
    const told = /went through layers for 0\.1 s .*search one section or frame.*skipInvisibleInstanceChildren = true.*`figaro find`/;
    check("a long search is told", told.test(await heard("const kids = figma.currentPage.children; " + busy + "return 1")), true);
    check("…without the advice it already follows", /skipInvisible/.test(
      await heard("figma.skipInvisibleInstanceChildren = true; const kids = figma.currentPage.children; " + busy + "return 1")), false);
    env.figma.skipInvisibleInstanceChildren = false;
    check("…also when it fails", told.test(await heard("const kids = figma.currentPage.children; " + busy + "throw new Error('x')")), true);
    check("a quick search is not", await heard("return figma.currentPage.children.length"), "");
    check("nor long work that reads no layers", await heard(busy + "return 1"), "");
    check("nor a search named in a comment only", await heard("// page.findAll\n" + busy + "return 1"), "");
    env.figma.loadFontAsync = () => sleep(90);
    const waited = await exec(env, "const kids = figma.currentPage.children; await figma.loadFontAsync({}); return 1");
    check("nor time spent waiting for Figma", [waited.type, waited.notice], ["result", undefined]);
    check("nor the CLI's own readers", await heard("const kids = figma.currentPage.children; " + busy + "return 1", { quick: true }), "");
    const w = await exec(env, "const kids = figma.currentPage.children; figma.edit('+5:1 Box'); " + busy + "return 1");
    check("nor a script that changed the file: its time went into the changes", [!!w.changes, w.notice], [true, undefined]);
    check("nor a script that slept on a timer", await heard("const kids = figma.currentPage.children; await new Promise((r) => setTimeout(r, 90)); return 1"), "");
    check("nor one whose only find is an array's", await heard("const a = [1, 2].find((x) => x > 1); " + busy + "return a"), "");
    const together = await heard("const kids = figma.currentPage.children; await Promise.all([1, 2, 3, 4].map((i) => figma.loadFontAsync({ family: 'F' + i, style: 'R' }))); " + busy + "return 1");
    check("calls waited for together count once: the search after them is told", told.test(together), true);
    const pair = [exec(env, "const kids = figma.currentPage.children; await figma.loadFontAsync({ family: 'P', style: 'R' }); " + busy + "return 1", { readOnly: true }),
      exec(env, busy + "return 1", { readOnly: true })];
    check("nor a script with another beside it: the time can be the other's", (await Promise.all(pair)).map((r) => r.notice || ""), ["", ""]);
    const own = await heard("h.findAsync; const r = h.find; " + busy + "return 1");
    check("a search by h.find is told without the flag it sets itself", [/went through layers/.test(own), /skipInvisible/.test(own)], [true, false]);
    check("nor a script that only calls h.findAsync, which the notice advises", await heard("h.findAsync; " + busy + "return 1"), "");
    const slow = { type: "PAGE", id: "0:7", name: "Slow", children: [] };
    Object.defineProperty(slow, "loadAsync", { value: () => sleep(90) });  // read-only, as Figma's methods are
    env.figma.root.children = [slow];
    const pages = await exec(env, "for (const p of figma.root.children) await p.loadAsync(); return 1");
    check("nor one that only waits for its pages to load", [pages.type, pages.notice], ["result", undefined]);
    check("the hint leaves no undo step", env.api.HISTORY.length, 1);  // the frame's alone
  }

  // ─── the script ─────────────────────────────────────────────────────────
  {
    const env = load();
    check("line 1 lands where it should", env.api.SCRIPT_LINE_OFFSET, 3);
    const r = await exec(env, "return 42 // the answer");
    check("a trailing comment does not eat the script's end", [r.type, r.value], ["result", 42]);

    const e = await exec(env, "const a = 1;\nconst b = 2;\nnull.boom;\nreturn a + b;");
    check("error names the script line", [e.type, e.line, e.source], ["error", 3, "null.boom;"]);
    check("stack points into the script", /script:3:\d+/.test(e.stack), true);
    check("…with its frames alone, not those of the plugin that ran it",
      e.stack.split("\n").filter((l) => /^\s*at\s/.test(l)).map((l) => /script:\d+:\d+/.test(l)), [true]);

    const bare = await exec(env, "throw {};");
    check("an error without text is explained", /^an error with no text/.test(bare.text), true);

    // Strict mode: a write that can't happen fails instead of doing nothing.
    const frozen = await exec(env, "const paint = Object.freeze({ color: 1 });\npaint.color = 2;\nreturn paint.color;");
    check("a write to a frozen object fails, on its line",
      [frozen.type, frozen.line, /read.only/.test(frozen.text)], ["error", 2, true]);
    const undeclared = await exec(env, "total = 1;\nreturn total;");
    check("…and so does a variable never declared",
      [undeclared.type, /total is not defined/.test(undeclared.text)], ["error", true]);

    const printed = await exec(env, 'const loop = { name: "a" }; loop.self = loop;\n' +
      'print(new Error("boom"), { e: new TypeError("t"), n: 10n });\nprint(loop, null, 1n);\nreturn 1;');
    check("print shows an error's text, a BigInt and a loop back to itself", printed.logs,
      ['Error: boom {\n  "e": "TypeError: t",\n  "n": "10"\n}',
       '{\n  "name": "a",\n  "self": "[Circular]"\n} null 1']);
  }

  // ─── what a script changed ──────────────────────────────────────────────
  {
    const env = load();
    const r = await exec(env, 'figma.edit("+5:1 Box", "~1:1 Card fills", "~1:1 Card strokes", "-2:2 Old"); return 1;');
    const c = r.changes;
    check("counts", [c.created, c.deleted, c.changed, c.styles], [1, 1, 1, 0]);
    check("properties", c.props, { fills: 1, strokes: 1 });
    check("items by node", c.items.map((i) => i.op + i.id + (i.name ? " " + i.name : "")),
      ["+5:1 Box", "~1:1 Card", "-2:2"]);
    check("item props merge", c.items[1].props, ["fills", "strokes"]);
    check("the script is one undo step", env.undo.steps.length, 1);

    const made = await exec(env, 'figma.edit("+6:1 New"); figma.edit("~6:1 New fills"); return 1;');
    check("a new node's first properties are part of creating it",
      [made.changes.created, made.changes.changed], [1, 0]);

    const gone = await exec(env, 'figma.edit("+7:1 Tmp"); figma.edit("-7:1 Tmp"); return 1;');
    check("made and dropped in one script: nothing to report", gone.changes, undefined);

    const nested = await exec(env, 'figma.edit("+7:2 Box", "+7:3 Label", "~1:1 Card fills");' +
      'figma.removeWith("7:2", "7:3"); return 1;');
    check("…and so is a layer that went with its new parent",
      [nested.changes.created, nested.changes.changed, nested.changes.items.map((i) => i.op + i.id)],
      [0, 1, ["~1:1"]]);

    const quiet = await exec(env, "return figma.root.name;");
    check("a script that changed nothing has no changes", [quiet.value, quiet.changes], ["Draft", undefined]);

    const style = await exec(env, 'figma.edit("s9 Brand"); return 1;');
    check("styles are counted", style.changes.styles, 1);

    const remote = await exec(env, 'figma.remoteEdit("~1:1 Card fills"); return 1;');
    check("other people's edits are counted apart", [remote.changes.remote, remote.changes.changed], [1, 0]);

    const many = Array.from({ length: 40 }, (_, i) => `"~${i + 100}:1 N${i} fills"`).join(", ");
    const big = await exec(env, `figma.edit(${many}); return 1;`);
    check("at most 30 items, the rest counted", [big.changes.items.length, big.changes.more], [30, 10]);
  }

  // ─── one undo step per script ───────────────────────────────────────────
  {
    const env = load();
    env.undo.pending.push(parse("~1:1 Card x", "LOCAL"));  // an edit nobody committed yet
    await exec(env, 'figma.edit("~1:1 Card fills"); return 1;');
    await exec(env, 'figma.edit("~1:1 Card opacity"); return 1;');
    check("what came before and each script are separate steps",
      env.undo.steps.map((s) => s.map((c) => c.properties[0])), [["x"], ["fills"], ["opacity"]]);
  }

  // ─── read-only ──────────────────────────────────────────────────────────
  {
    const env = load();
    const ok = await exec(env, "return figma.root.name;", { readOnly: true });
    check("a read-only script that reads", [ok.type, ok.value], ["result", "Draft"]);

    const r = await exec(env, 'figma.edit("~1:1 Card fills", "+8:1 Box"); return 1;', { readOnly: true });
    // The note says what in the code made it count as one that may write.
    const why = ". The code may write (`figma.edit()`), so every change made while it ran counted as its own, " +
      "Figma's updates on a page loaded for the first time too. If it only reads, keep what it gathers " +
      "in variables of its own and run it again";
    check("a read-only script that wrote fails", [r.type, r.text], ["error", "read-only: the script changed 2 — rolled back" + why]);
    check("…and is rolled back", [r.rolledBack, env.undo.steps.length, env.undo.reverted.length], [true, 0, 1]);
    check("…which is not news", [env.api.OUTSIDE.local, env.api.HISTORY.length], [0, 0]);

    const t = await exec(env, 'figma.edit("~1:1 Card fills"); throw new Error("oops");', { readOnly: true });
    check("a read-only script that wrote and threw", t.text, "oops — read-only: the script changed 1 — rolled back" + why);

    // Two at once: whose edit it was is unknown, so nothing is rolled back.
    const writer = exec(env, 'await new Promise((r) => setTimeout(r, 80)); figma.edit("~1:1 Card fills"); return 1;');
    const reader = exec(env, 'figma.edit("~1:1 Card opacity"); return 1;', { readOnly: true });
    const [w, rd] = await Promise.all([writer, reader]);
    check("overlapping read-only: a notice, no rollback", [rd.type, /nothing rolled back/.test(rd.notice), rd.changes.shared],
      ["result", true, true]);
    check("overlapping writer still reports", w.changes.changed, 1);
  }

  // ─── whose change it was ────────────────────────────────────────────────
  {
    const env = load();
    const may = (code, libs) => env.api.codeMayWrite(code, libs);
    const reads = [
      "return figma.root.name;",
      'const p = await figma.getNodeByIdAsync("0:1"); await p.loadAsync(); let n = 0;\n' +
        'for (const c of p.children) if ("findAll" in c) n += c.findAll(() => true).length;\nreturn n;',
      'const out = {}; out.count = 1; const rows = []; rows[0] = { id: 1 }; rows[1] = { name: "x" }; return [out, rows];',
      "const counts = {};\nfor (const n of figma.currentPage.findAll()) counts[n.type] = (counts[n.type] || 0) + 1;\nreturn counts;",
      "figma.skipInvisibleInstanceChildren = true; figma.currentPage = figma.root.children[1];" +
        " figma.currentPage.selection = []; return 1;",
      'const m = new Map(); m.set("a", 1); return [...m.keys()];',
      'return figma.currentPage.findAll((n) => n.name === "Header" || n.width >= 10 || n.x != 0).length;',
      'print("n.name = 1"); // n.visible = false\n/* n.remove() */ return 1;',
      "const [a, b] = [1, 2]; let x = 0; x += a; return x + b;",
      'const n = await h.node("1:1"); const data = await h.inspect(n); return [h.link(n), h.sel(), data];',
      'const notes = await h.annotations("page"); return notes.filter((r) => !r.visible);',
      'const r = await h.audit(await h.node("1:1"), { only: ["low-contrast"] }); return r.notes;',
      "return figma.currentPage.children.map((n) => n.name.replace(/\"/g, \"'\"));",
      "const half = figma.root.children.length / 2; const n = 10 / half; return n;",
      "const { width: w, height: h } = figma.currentPage.children[0]; return [{ w, h }];",
      "let a = 1, b = 2; [a, b] = [b, a]; return a;",
      'const stats = new Map()\nfor (const n of figma.currentPage.children) stats.set(n.id, n.name)\nreturn [...stats]',
      "return `${figma.root.name}: ${figma.root.children.map((p) => `${p.name}`).join(\", \")}`;",
      // importing by key, and what the team library lists
      'const c = await figma.importComponentByKeyAsync("k1"); return [c.name, c.key];',
      'const set = await figma.importComponentSetByKeyAsync("k1"); const st = await figma.importStyleByKeyAsync("k2"); return [set.name, st.name];',
      'const v = await figma.variables.importVariableByKeyAsync("k3"); return v.resolvedType;',
      'const c = await h.importComp("k1"); const v = await h.importVar("k3"); return [c.name, v.name];',
      "const cols = await figma.teamLibrary.getAvailableLibraryVariableCollectionsAsync();\n" +
        "return Promise.all(cols.map((c) => figma.teamLibrary.getVariablesInLibraryCollectionAsync(c.key)));",
    ];
    check("code that only reads", reads.map((c) => may(c)), reads.map(() => false));
    const writes = [
      'return figma.currentPage.findAll((n) => n.name = "Header").length;',
      '(await h.node("1:1")).name = "x";',
      'const n = await h.node("1:1"); n.fills = [];',
      "const n = {}; for (const n of figma.currentPage.children) n.visible = false;",
      'const n = await h.node("1:1"); n.resize(10, 10);',
      "figma.createFrame();",
      'await h.setText(await h.node("1:1"), "Hi");',
      'const n = await h.node("1:1"); n.setProperties({ Size: "L" });',
      'const n = await h.node("1:1"); Object.assign(n, { x: 1 });',
      'const n = await h.node("1:1"); n["opacity"] = 0.5;',
      'const n = await h.node("1:1"); n.x++;',
      'figma.edit("~1:1 Card fills");',
      'let o = {}; o = await h.node("1:1"); o.name = "x";',
      // through what an array or a map of its own holds
      'const rows = []; for (const n of figma.currentPage.children) rows.push(n); rows[0].name = "x";',
      'const by = {}; for (const n of figma.currentPage.children) by[n.name] = n; by["Card"].visible = false;',
      'const m = new Map(); m.set("a", figma.currentPage.children[0]); m.get("a").name = "x";',
      'const nodes = [figma.currentPage.children[0]]; ++nodes[0].x;',
      // a value that only starts as its own
      "const first = Array.from(figma.currentPage.children)[0]; first.name = \"x\";",
      "const n = [figma.currentPage.children[0]][0]; n.name = \"x\";",
      // a regular expression with a quote in it, then a write
      "const q = /\"/; figma.currentPage.children[0].name = \"x\";",
      // patterns, calls by name, aliases
      "const n = figma.currentPage.children[0]; [n.x, n.y] = [0, 0];",
      "const n = figma.currentPage.children[0]; ({ a: n.name } = { a: \"x\" });",
      'const n = figma.currentPage.children[0]; n["remove"]();',
      "const n = figma.currentPage.children[0]; const r = n.remove.bind(n); r();",
      "const n = figma.currentPage.children[0]; n.removeOverrides();",
      "const H = h; await H.fill(figma.currentPage.children[0]);",
      "const n = figma.currentPage.children[0]; with (n) { name = \"x\"; }",
      // optional calls, and code inside a template
      "const n = figma.currentPage.children[0]; n.remove?.();",
      "figma.createFrame?.();",
      "return `removed: ${figma.currentPage.children[0].remove()}`;",
      "return `${figma.root.name} ${`${(figma.currentPage.children[0].name = \"x\")}`}`;",
      // what is done with an import, and code from elsewhere
      'const c = await figma.importComponentByKeyAsync("k1"); figma.currentPage.appendChild(c.createInstance());',
      'const v = await h.importVar("k3"); await h.bF(figma.currentPage.children[0], 0, v.id);',
      'const m = await import("./more.js"); return m;',
    ];
    check("code that may write", writes.map((c) => may(c)), writes.map(() => true));
    check("…and so does code with --lib files", may("return 1;", [{ name: "a", hash: "x" }]), true);

    // One level deeper into an object of its own, through a key that only ever
    // holds the script's own objects: what a scan gathers (#11).
    const deepReads = [
      "const out = { types: {}, total: 0 };\nfor (const n of figma.currentPage.findAll()) {\n" +
        "  out.types[n.type] = (out.types[n.type] || 0) + 1; out.total++; }\nreturn out;",
      "const stats = { libs: {} }; stats.libs[\"k\"] = 1; ++stats.libs.k; return stats;",
      "const out = { by: {} }; for (const n of figma.currentPage.children) (out.by[n.type] ||= []).push(n.id); return out;",
      "const out = {}; out.libs = {}; out.libs.count = 1; return out;",
      "let out = { types: {} }; out = { types: {} }; out.types.FRAME = 1; return out;",
      "const counts = { a: 1 }; let k; for (k in counts) counts[k]++; return counts;",
      "const rows = []; let a, b; [a, b] = [1, 2]; rows[0] = a; for (const [x, y] of [[1, 2]]) rows[1] = x; return rows;",
      "const out = { by: {} }; let n; for (n of figma.currentPage.children) out.by[n.type] = 1; return out;",
    ];
    check("a slot of its own object's own object", deepReads.map((c) => may(c)), deepReads.map(() => false));
    const deepWrites = [
      "const out = { types: {} }; out.types = figma.currentPage.children[0]; out.types.name = \"x\";",
      "const base = {}; const out = { ...base, types: {} }; out.types.name = \"x\";",
      "const out = { types: {} }; out[k] = figma.currentPage; out.types.name = \"x\";",
      "const out = { types: {} }; Object.assign(out, { types: figma.currentPage }); out.types.name = \"x\";",
      "const out = { rows: [] }; out.rows.push(figma.currentPage); out.rows[0].name = \"x\";",
      "const out = { types: figma.currentPage }; out.types.name = \"x\";",
      "function walk(n, acc) { acc.count++; } walk(figma.currentPage, { count: 0 });",
      // a whole new value later: its literal counts too (found in review)
      "let out = { types: {} };\nfor (const n of figma.currentPage.children) { out = { types: n }; out.types.name = \"x\"; }",
      "let out = { types: {} }; out = JSON.parse(\"{}\"); out.types.name = \"x\";",
      // …and a new value with no `=` before it: a for head or a pattern (found in review)
      "let out = {};\nfor (out of figma.currentPage.children) out.name = \"x\";",
      "let out = { types: {} }; for await (out of figma.currentPage.children) out.types.name = \"x\";",
      "let out = {}; [out] = figma.currentPage.children; out.name = \"x\";",
      "let out = {}; let rest; [rest, out] = figma.currentPage.children; out.name = \"x\";",
      "let out = {}; ({ page: out } = { page: figma.currentPage }); out.name = \"x\";",
      "let out = {}; ({ out } = { out: figma.currentPage }); out.name = \"x\";",
      "let out = {}; for ([, out] of Object.entries(figma.currentPage.children)) out.name = \"x\";",
      "const n = await h.node(\"1:1\"); for (n.name of [\"a\", \"b\"]) {}",
    ];
    check("…not through a key that may hold a layer, nor a parameter", deepWrites.map((c) => may(c)),
      deepWrites.map(() => true));
    check("what in the code may write, quoted", [
      env.api.whyMayWrite("const out = { types: figma.currentPage }; out.types.name = \"x\";"),
      env.api.whyMayWrite("function walk(n, acc) { acc.count++; }"),
      env.api.whyMayWrite("figma.currentPage.children[0].remove();"),
      env.api.whyMayWrite("const n = await h.node(\"1:1\"); n.resize(10, 10);"),
      env.api.whyMayWrite("await h.fill(n, \"#fff\");"),
      env.api.whyMayWrite("figma.createFrame();"),
      env.api.whyMayWrite("const H = h; return H;"),
      env.api.whyMayWrite("rows[figma.currentPage.children.length - 1].name = 1;"),
      env.api.whyMayWrite("return 1;", [{ name: "a", hash: "x" }]),
      env.api.whyMayWrite("return figma.root.name;"),
      // the places in the code's order, three at most: the real write is among them (found in review)
      env.api.whyMayWrite("const acc = [0]; function count(a) { a.count++; }\n" +
        "for (const n of figma.currentPage.children) { count(acc); n.name = \"x\"; }"),
      env.api.whyMayWrite("n.x = 1; n.y = 2; n.resize(1, 1); n.name = \"a\"; n.x = 3;"),
      env.api.whyMayWrite("const n = await h.node(\"1:1\"); for (n.name of [\"a\"]) {}"),
      env.api.whyMayWrite("let out = {};\nfor (out of figma.currentPage.children) out.name = \"x\";"),
    ], ["`out.types.name =`", "`acc.count++`", "`figma.currentPage.children[0].remove()`", "`n.resize()`",
        "`h.fill()`", "`figma.createFrame()`", "it passes h on", "`rows[…].name =`", "it runs --lib files", null,
        "`a.count++`, `n.name =`", "`n.x =`, `n.y =`, `n.resize()`", "`n.name of`", "`out.name =`"]);
  }
  {
    // A read-only script in a large file that was just opened: Figma updates
    // layers while it runs. Its code only reads, so nothing is undone — an
    // undo would take back the user's last edit instead.
    const env = load();
    env.userEdit("~2:2 Header name");
    await sleep(50);
    const run = exec(env, 'const p = await figma.getNodeByIdAsync("0:1");' +
      " await new Promise((r) => setTimeout(r, 60)); return 1;", { readOnly: true });
    await sleep(20);
    env.figmaEdit("~1:1 Card width", "~1:1 Card height");
    const r = await run;
    check("Figma's own changes during a script that only reads are not rolled back",
      [r.type, r.value, r.rolledBack, r.changes, env.undo.log.includes("undo"), env.undo.steps.length],
      ["result", 1, undefined, undefined, false, 1]);
    check("…but told", r.notice, "read-only: 1 changed in the file while the script ran (Card) — not by the " +
      "script: its code only reads, so Figma itself or someone in the file made them; nothing rolled back");
    check("…and counted as made in Figma itself", env.api.OUTSIDE.local, 3);
  }
  {
    // The same with a scan that gathers its results in nested objects of its own (#11): it
    // used to count as a writer, and -R rolled back what Figma updated as the script's.
    const env = load();
    const run = exec(env, 'const out = { types: {}, total: 0 };\nconst p = await figma.getNodeByIdAsync("1:1");\n' +
      "await new Promise((r) => setTimeout(r, 60));\nout.types[p.id] = (out.types[p.id] || 0) + 1;\n" +
      "out.total++;\nreturn out;", { readOnly: true });
    await sleep(20);
    env.figmaEdit("~1:1 Card width");
    const r = await run;
    check("a scan into nested objects of its own: Figma's changes are not rolled back",
      [r.type, r.value, r.rolledBack, env.undo.log.includes("undo"), /^read-only: 1 changed/.test(r.notice)],
      ["result", { types: { "1:1": 1 }, total: 1 }, undefined, false, true]);
  }
  {
    // A write named only in a comment or a string is no write: Figma's own
    // changes during this read-only script are not rolled back as its own.
    const env = load();
    const run = exec(env, "// no addMode here, no .remove()\nconst note = 'n.remove()';" +
      " await new Promise((r) => setTimeout(r, 60)); return note;", { readOnly: true });
    await sleep(20);
    env.figmaEdit("~1:1 Card width");
    const r = await run;
    check("a write named in a comment or a string is no write",
      [r.type, r.rolledBack, env.undo.log.includes("undo")], ["result", undefined, false]);
  }
  {
    const env = load();
    const run = exec(env, "await new Promise((r) => setTimeout(r, 60)); return figma.root.name;", { readOnly: true });
    await sleep(20);
    env.userEdit("~1:1 Card fills");
    const r = await run;
    check("the user's edit while a read-only script reads stays",
      [r.type, env.undo.steps.length, env.undo.log.includes("undo")], ["result", 1, false]);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card fills"); return 1;', { agent: "anna" });
    const run = exec(env, "await new Promise((r) => setTimeout(r, 60)); return 1;", { agent: "anna" });
    await sleep(20);
    env.userEdit("~2:2 Header name");
    const r = await run;
    check("a script that only reads does not take the user's edit for its own",
      [r.changes, /^1 changed in the file while the script ran \(Header\) — not by the script/.test(r.notice),
       env.api.HISTORY.length], [undefined, true, 1]);
    const u = await undoLast(env, { agent: "anna" });
    check("…so undo does not revert past it",
      [u.type, /1 more changed in the file \(Header\)/.test(u.text), env.undo.log.includes("undo")],
      ["error", true, false]);
  }
  {
    // Code that may write, and Figma's own change while it ran: the undo meant
    // for the script takes back the user's step. It can't be redone from here.
    const env = load();
    env.userEdit("~2:2 Header name");
    await sleep(50);
    const code = 'const n = await h.node("1:1"); if (n.name === "nope") n.name = "x";' +
      " await new Promise((r) => setTimeout(r, 60)); return 1;";
    const run = exec(env, code, { readOnly: true });
    await sleep(20);
    env.figmaEdit("~1:1 Card width");
    const r = await run;
    check("an undo that took back someone else's step says how to bring it back",
      [r.type, r.rolledBack, /the undo meant to roll that back took back a step that was not the script's/.test(r.text),
       /press Cmd\+Shift\+Z in Figma at once/.test(r.text)], ["error", undefined, true, true]);

    env.userEdit("~2:2 Header name");
    await sleep(50);
    const again = exec(env, code);
    await sleep(20);
    env.figmaEdit("~1:1 Card width");
    await again;
    const u = await undoLast(env, {});
    check("…and so does undo", [u.type, /^undo: Figma's undo took back a step that was not the script's/.test(u.text),
      env.api.HISTORY.length], ["error", true, 0]);

    // A collaborator changes the script's layer just as the undo runs: no sign
    // that the undo took back the script's step.
    env.userEdit("~2:2 Header name");
    await sleep(50);
    const trigger = env.figma.triggerUndo;
    env.figma.triggerUndo = () => { trigger(); env.figma.remoteEdit("~1:1 Card width"); };
    const third = exec(env, code, { readOnly: true });
    await sleep(20);
    env.figmaEdit("~1:1 Card width");
    const t = await third;
    check("…also when someone else changes the script's layer meanwhile",
      [t.type, /press Cmd\+Shift\+Z/.test(t.text)], ["error", true]);
  }

  // ─── a script that only reads answers at once ──────────────────────────
  // It has no edits of its own to wait for. What Figma updates a moment after
  // it (a page it loaded for the first time) is made in Figma itself, and a
  // script that may write, started right after, must not take it as its own.
  {
    // The scripts call these to tell the test what Figma does meanwhile.
    const hookLater = (env) => { globalThis.__later = (...specs) => env.figmaEdit(...specs); };
    const readThenUpdate = 'const p = await figma.getNodeByIdAsync("0:1");' +
      ' globalThis.__later("~1:1 Card width", "~1:1 Card height"); return 1;';

    {
      const env = load();
      const t0 = Date.now();
      const r = await exec(env, "return figma.root.name;");
      check("a script that only reads answers before FLUSH_MS is over", [r.value, Date.now() - t0 < 100], ["Draft", true]);
      const t1 = Date.now();
      const again = await exec(env, "return figma.root.name;", { readOnly: true });
      check("…and reads do not wait for each other", [again.value, Date.now() - t1 < 100], ["Draft", true]);
    }
    {
      const env = load();
      hookLater(env);
      const r = await exec(env, readThenUpdate, { readOnly: true });
      check("a read answers before Figma's update after it comes",
        [r.type, r.value, r.notice, r.changes, env.api.OUTSIDE.local], ["result", 1, undefined, undefined, 0]);
      await sleep(60);
      check("…which is made in Figma itself: counted outside, in no run",
        [env.api.OUTSIDE.local, env.api.RUNS.size, env.api.HISTORY.length, env.undo.log.includes("undo")],
        [2, 0, 0, false]);
      const u = await undoLast(env, {});
      check("…and undo has no step of it", [u.type, /nothing to undo/.test(u.text)], ["error", true]);
    }
    {
      // What Figma reports while the script still runs is told, as before.
      const env = load();
      hookLater(env);
      const r = await exec(env, 'const p = await figma.getNodeByIdAsync("0:1");' +
        ' globalThis.__later("~1:1 Card width"); await new Promise((r) => setTimeout(r, 60)); return 1;', { readOnly: true });
      check("a batch that comes while a read still runs is told, not rolled back",
        [r.type, r.rolledBack, r.changes, /^read-only: 1 changed in the file while the script ran \(Card\) — not by the script/.test(r.notice),
         env.undo.log.includes("undo"), env.api.OUTSIDE.local], ["result", undefined, undefined, true, false, 1]);
    }
    {
      // A script that may write, right after a read: it starts once Figma has reported what it updated.
      const env = load();
      hookLater(env);
      let probe = null;
      globalThis.__probe = () => { probe = { outside: env.api.OUTSIDE.local, runs: env.api.RUNS.size, at: Date.now() }; };
      await exec(env, readThenUpdate);
      const read = Date.now();
      const w = await exec(env, 'globalThis.__probe(); figma.edit("+9:1 Box"); return 1;', { agent: "anna" });
      check("a writer after a read starts after Figma's update of it: counted outside, no run but its own open",
        [probe.outside, probe.runs], [2, 1]);
      check("…as soon as the update is reported, not FLUSH_MS later", probe.at - read < 100, true);
      check("…its report lists its own change alone",
        [w.changes.created, w.changes.changed, w.changes.items.map((i) => i.op + i.id), w.notice],
        [1, 0, ["+9:1"], undefined]);
      check("…and so does its step for undo", [env.api.HISTORY.length, env.api.HISTORY[0].own, env.api.OUTSIDE.local], [1, 1, 2]);
      const u = await undoLast(env, { agent: "anna" });
      check("…which undo reverts, and only that",
        [u.type, env.undo.reverted.slice(-1)[0], u.value && u.value.undone.changes], ["result", ["9:1"], "+1"]);
    }
    {
      // The same with -R: the rollback must not take Figma's step for the script's.
      const env = load();
      hookLater(env);
      await exec(env, 'const p = await figma.getNodeByIdAsync("0:1");' +
        ' globalThis.__later("~2:2 Header width", "~3:3 Footer width"); return 1;');
      const w = await exec(env, 'figma.edit("~1:1 Card fills"); return 1;', { readOnly: true });
      check("a -R writer after a read rolls back its own change alone",
        [w.type, w.text, w.rolledBack, env.undo.reverted.slice(-1)[0]],
        ["error", "read-only: the script changed 1 — rolled back" + ". The code may write (`figma.edit()`), so every change made while it ran counted as its own, " +
          "Figma's updates on a page loaded for the first time too. If it only reads, keep what it gathers " +
          "in variables of its own and run it again", true, ["1:1"]]);
    }
    {
      // No update comes: the window ends with FLUSH_MS, and the writer starts then.
      const env = load();
      let startedAt = null;
      globalThis.__probe = () => { startedAt = Date.now(); };
      await exec(env, "return figma.root.name;");
      const t0 = Date.now();
      const w = await exec(env, 'globalThis.__probe(); figma.edit("~1:1 Card fills"); return 1;');
      check("a writer after a read waits for the window, FLUSH_MS at most",
        [w.type, startedAt - t0 >= 100, startedAt - t0 < 1000, w.changes.changed], ["result", true, true, 1]);
      // …and a writer after a writer waits for nothing.
      const t1 = Date.now();
      await exec(env, 'globalThis.__probe(); figma.edit("~1:1 Card opacity"); return 1;');
      check("…not one after a writer", startedAt - t1 < 100, true);
    }
    {
      // Stop (the bridge's abort) while it waits: the script never starts.
      const env = load();
      await exec(env, "return figma.root.name;");
      const w = env.figma.ui.onmessage({ type: "exec", id: "w-stop", timeout: 10,
        code: 'figma.edit("~1:1 Card fills"); return 1;' });
      const t0 = Date.now();
      await env.figma.ui.onmessage({ type: "abort", id: "w-stop" });
      await w;
      const ended = env.posted.find((m) => m.id === "w-stop" && (m.type === "result" || m.type === "error"));
      check("a writer stopped while it waits never starts",
        [ended.type, /^aborted/.test(ended.text), env.undo.pending.length, env.api.RUNS.size, env.api.GATES.size,
         env.api.ABORTED.has("w-stop")], ["error", true, 0, 0, 0, false]);
      check("…and stops at once, not when the wait runs out", Date.now() - t0 < 100, true);
    }
    {
      // A --parallel read that ends while a writer waits: Figma's update after
      // it comes later than the writer's FLUSH_MS from its own start. The
      // writer waits for it, and its report says another script ran meanwhile.
      const env = load();
      hookLater(env);
      await exec(env, "return figma.root.name;");
      const w = exec(env, 'figma.edit("+9:1 Box"); return 1;', { agent: "anna" });
      await sleep(90);
      await exec(env, 'setTimeout(() => globalThis.__later("~1:1 Card width"), 60); return 1;', { readOnly: true });
      const r = await w;
      check("a read that ends while a writer waits: its update stays out of the writer's report",
        [r.type, r.changes.items.map((i) => i.op + i.id), r.changes.shared, env.api.HISTORY[0].own, env.api.OUTSIDE.local],
        ["result", ["+9:1"], true, 1, 1]);
    }
    delete globalThis.__later;
    delete globalThis.__probe;
  }

  // ─── undo ───────────────────────────────────────────────────────────────
  {
    const env = load();
    await exec(env, 'figma.edit("+5:1 Box", "~1:1 Card fills"); return 1;', { agent: "anna" });
    await exec(env, "return 1;", { agent: "anna" });                       // changed nothing
    await exec(env, 'figma.edit("~1:1 Card x"); return 1;', { readOnly: true });  // rolled back
    const u = await undoLast(env, { agent: "anna" });
    check("undo reverts the last script that changed something",
      [u.type, u.value.undone.agent, u.value.undone.changes, u.value.left], ["result", "anna", "+1 ~1", 0]);
    check("…and only it", [env.undo.steps.length, env.undo.reverted.slice(-1)[0]], [0, ["5:1", "1:1"]]);
    check("…which is not news", env.api.OUTSIDE.local, 0);
    const none = await undoLast(env, {});
    check("nothing left to undo", [none.type, /nothing to undo/.test(none.text)], ["error", true]);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card fills"); return 1;');
    await exec(env, 'figma.edit("~1:1 Card opacity"); return 1;');
    const a = await undoLast(env, {});
    const b = await undoLast(env, {});
    check("undo walks back script by script", [a.value.left, b.value.left, env.undo.steps.length], [1, 0, 0]);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card fills"); return 1;');
    env.userEdit("~1:1 Card name");
    const u = await undoLast(env, {});
    check("an edit by hand after the script blocks undo", [u.type, /1 more changed in the file \(Card\)/.test(u.text)], ["error", true]);
    check("…and nothing is reverted", env.undo.log.filter((x) => x === "undo").length, 0);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card fills"); return 1;', { agent: "anna" });
    const other = await undoLast(env, { agent: "bob" });
    check("another agent's script needs --force", [other.type, /by anna, not bob/.test(other.text)], ["error", true]);
    const forced = await undoLast(env, { agent: "bob", force: true });
    check("…and goes with it", forced.type, "result");
  }
  {
    const env = load();
    await exec(env, 'figma.variables.setValueForMode(); return 1;');
    const u = await undoLast(env, {});
    check("variable edits are invisible, so undo stops there", [u.type, /may have changed variables/.test(u.text)], ["error", true]);
    const ro = await exec(env, "const c = figma.root; if (false) c.remove(); return 1;", { readOnly: true });
    check("a read-only script that may remove what Figma does not report gets a notice",
      [ro.type, /-R cannot roll it back/.test(ro.notice)], ["result", true]);
  }
  {
    // A script that made layers and removed them left nothing, but Figma
    // still keeps its Cmd+Z step: undo must revert that step, not the one before.
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card fills"); return 1;');
    const tmp = await exec(env, 'figma.edit("+7:1 Tmp"); figma.edit("-7:1 Tmp"); return 1;');
    check("a script that only made and dropped layers reports nothing", tmp.changes, undefined);
    const u = await undoLast(env, {});
    check("…yet undo takes its own step",
      [u.type, u.value.undone.changes, u.value.left, env.undo.reverted.slice(-1)[0]],
      ["result", "nothing: layers made and removed", 1, ["7:1", "7:1"]]);
  }

  // ─── an undo that changes nothing ───────────────────────────────────────
  // Figma's undo history may no longer hold the script's step; then triggerUndo
  // does nothing and Figma reports nothing. A script that only changed layers
  // left no layer to look for, so its values say whether the undo took it back.
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card y=10 height=36"); return 1;', { agent: "anna" });
    env.undo.steps.length = 0;  // Figma's history lost the step
    const u = await undoLast(env, { agent: "anna" });
    check("an undo that changed nothing says so",
      [u.type, /^undo: Figma's undo changed nothing in the file/.test(u.text), /the script of anna \(\d+ s ago\) is not undone/.test(u.text),
       /Version history/.test(u.text)], ["error", true, true, true]);
    check("…keeps the script in the list, its changes in the file",
      [env.api.HISTORY.length, env.nodes.get("1:1").y, env.nodes.get("1:1").height], [1, 10, 36]);
    const again = await undoLast(env, { agent: "anna" });
    check("…and answers the same again", [again.type, /is not undone/.test(again.text)], ["error", true]);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card y=10 height=36"); return 1;');
    const u = await undoLast(env, {});
    check("an undo that took the values back is fine",
      [u.type, u.value.warning, env.nodes.get("1:1").y, env.nodes.get("1:1").height], ["result", undefined, undefined, undefined]);
  }
  {
    // A background window: Figma's report of the undo comes long after the answer.
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card y=10"); return 1;');
    const trigger = env.figma.triggerUndo;
    env.figma.triggerUndo = () => { const h = env.handlers.splice(0); trigger(); setTimeout(() => env.handlers.push(...h), 500); };
    const u = await undoLast(env, {});
    check("…also when Figma reports it late", [u.type, u.value.warning, env.nodes.get("1:1").y], ["result", undefined, undefined]);
    await sleep(600);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("+5:1 Box"); return 1;');
    env.undo.steps.length = 0;
    const u = await undoLast(env, {});
    check("an undo that left the new layer is not undone either",
      [u.type, /changed nothing in the file/.test(u.text), env.nodes.has("5:1"), env.api.HISTORY.length], ["error", true, true, 1]);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card fills"); return 1;');  // a property the stub's layer has no value of
    env.undo.steps.length = 0;
    const u = await undoLast(env, {});
    check("with nothing to check by, a silent undo gets a warning",
      [u.type, /Figma reported no change after the undo/.test(u.value && u.value.warning)], ["result", true]);
  }
  {
    // The designer clicks layers after the script: each click is a Cmd+Z step of Figma's, which the
    // undo takes back first (in 1.15.0 it took them for the script's and said "undone").
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card y=10 height=36"); return 1;', { agent: "anna" });
    env.pick(["4:1"]);
    env.pick(["4:2"]);
    const u = await undoLast(env, { agent: "anna" });
    check("selection steps after the script are taken back before it",
      [u.type, u.value && u.value.selections, u.value && u.value.steps, env.nodes.get("1:1").y, env.figma.currentPage.selection],
      ["result", 2, undefined, undefined, []]);
    check("…and not news", env.api.OUTSIDE.local, 0);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card y=10"); return 1;');
    env.pick([], "0:2");  // the designer opens another page
    const u = await undoLast(env, {});
    check("…a page switch too", [u.type, u.value && u.value.selections, env.figma.currentPage.id, env.nodes.get("1:1").y],
      ["result", 1, "0:1", undefined]);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card y=10"); return 1;');
    env.undo.steps.length = 0;  // Figma's history lost the step
    env.pick(["4:1"]);
    const u = await undoLast(env, {});
    check("selection steps, then nothing: not undone, and it says what was taken back",
      [u.type, /^undo: Figma's undo took back 1 selection or page change made in Figma after the script, then Figma's undo changed nothing/.test(u.text),
       env.nodes.get("1:1").y, env.api.HISTORY.length], ["error", true, 10, 1]);
  }
  {
    // A selection step from before the script: no event after it, so the undo does not go on past it.
    const env = load();
    env.pick(["4:1"]);
    await exec(env, 'figma.edit("~1:1 Card y=10"); return 1;');
    env.undo.steps.pop();  // the script's step is gone, the designer's older one is next
    const u = await undoLast(env, {});
    check("…and no selection step from before the script is skipped",
      [u.type, /^undo: Figma's undo changed nothing/.test(u.text), env.undo.log.filter((x) => x === "undo").length],
      ["error", true, 1]);
  }
  {
    // Figma fired one event for three selection steps: one past the count stops the undo, and says so.
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card y=10"); return 1;', { agent: "anna" });
    env.pick(["4:1"]);
    env.pick(["4:2"], undefined, true);
    env.pick(["4:3"], undefined, true);
    const u = await undoLast(env, { agent: "anna" });
    check("more selection steps than events: it stops, and says the script is not undone yet",
      [u.type, /^undo: Figma's undo took back 2 selection or page changes made in Figma after the script, more than Figaro counted, and stopped: the script of anna \(\d+ s ago\) is not undone yet/.test(u.text),
       /Run undo again to take back up to 50 more/.test(u.text), env.nodes.get("1:1").y, env.api.HISTORY.length],
      ["error", true, true, 10, 1]);
    const again = await undoLast(env, { agent: "anna" });
    check("…and the next undo goes on to the script",
      [again.type, again.value && again.value.selections, env.nodes.get("1:1").y, env.api.HISTORY.length],
      ["result", 1, undefined, 0]);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card y=10"); return 1;');
    for (let i = 0; i < 52; i++) env.pick(["4:" + i]);
    const u = await undoLast(env, {});
    check("no more than 50 selection steps at a time",
      [u.type, /took back 51 selection or page changes made in Figma after the script, more than 50 at a time, and stopped/.test(u.text),
       env.nodes.get("1:1").y], ["error", true, 10]);
    const again = await undoLast(env, {});
    check("…and the next undo takes the rest and the script",
      [again.type, again.value && again.value.selections, env.nodes.get("1:1").y], ["result", 1, undefined]);
  }
  {
    // What the undo itself puts back fires selectionchange too: no new step, so it is not counted.
    const env = load();
    env.pick(["4:9"]);  // older than the script
    await exec(env, 'figma.edit("~1:1 Card y=10"); return 1;');
    env.undo.steps[env.undo.steps.length - 1] = [];  // the script's step is there, but changes nothing
    env.pick(["4:1"]);
    const u = await undoLast(env, {});
    check("an undo's own selection events are not counted",
      [u.type, /^undo: Figma's undo took back 1 selection or page change made in Figma after the script, then Figma's undo changed nothing/.test(u.text)],
      ["error", true]);
    const before = env.undo.log.filter((x) => x === "undo").length;
    const again = await undoLast(env, {});
    check("…so the next undo takes back no selection step from before the script",
      [again.type, /^undo: Figma's undo changed nothing/.test(again.text), env.undo.log.filter((x) => x === "undo").length - before],
      ["error", true, 1]);
  }
  {
    const env = load();
    const trigger = env.figma.triggerUndo;
    env.figma.triggerUndo = () => { env.undo.log.push("undo"); };  // does nothing
    const r = await exec(env, 'figma.edit("~1:1 Card y=10"); return 1;', { readOnly: true });
    check("a -R rollback that changed nothing says the changes are still there",
      [r.type, r.rolledBack, /the undo meant to roll that back did not: Figma's undo changed nothing/.test(r.text),
       /The changes above are still there/.test(r.text), env.api.HISTORY.length], ["error", undefined, true, true, 0]);
    env.figma.triggerUndo = trigger;
  }

  // ─── the new layers a report links to ───────────────────────────────────
  {
    const env = load();
    const r = await exec(env, 'figma.edit("+5:2 Label ^5:1", "+5:3 Icon ^5:1", "+5:1 Set ^1:2", "+6:1 Note"); return 1;');
    check("the report names the new layers that are not inside other new ones",
      r.changes.top.map((t) => t.id + " " + t.name), ["5:1 Set", "6:1 Note"]);
    const many = await exec(env, "for (let i = 1; i <= 7; i++) figma.edit(\"+9:\" + i + \" Card\"); return 1;");
    check("…at most five of them", [many.changes.top.length, many.changes.topMore], [5, 2]);
  }
  {
    // six frames of six layers on an old page, then a page with a frame: more than `items` and `top` list
    const env = load();
    const specs = [];
    for (let f = 1; f <= 6; f++) {
      specs.push("+7:" + f + " Card ^0:1");
      for (let k = 1; k <= 6; k++) specs.push("+7:" + f + k + " Row ^7:" + f);
    }
    specs.push("+8:1 Mockups @PAGE ^0:0", "+8:2 Screen ^8:1");
    const r = await exec(env, "figma.edit(..." + JSON.stringify(specs) + "); return 1;");
    const c = r.changes;
    check("a made page comes first in the new layers, past the cap that drops the rest",
      [c.created, c.more, c.items.some((i) => i.id === "8:1"), c.top[0].id + " " + c.top[0].type, c.top.length, c.topMore],
      [44, 14, false, "8:1 PAGE", 5, 2]);
    const pages = await exec(env, "for (let i = 1; i <= 7; i++) figma.edit(\"+6:\" + i + \" Page @PAGE ^0:0\"); return 1;");
    check("…and no made page is cut", [pages.changes.top.length, pages.changes.topMore], [7, undefined]);
  }

  // ─── Figma's own undo steps inside a script ─────────────────────────────
  {
    const env = load();
    env.userEdit("~1:1 Card fills");  // the user's step, before the script
    await sleep(50);  // reported before the script starts
    const r = await exec(env, 'figma.edit("+5:1 Set", "+5:2 Label"); figma.splitUndo();' +
      ' figma.edit("~5:1 Set componentPropertyDefinitions"); figma.splitUndo(); figma.edit("+5:3 Icon"); return 1;');
    check("a script Figma split into steps reports as one", r.changes.created, 3);
    const u = await undoLast(env, {});
    check("undo reverts every step of it",
      [u.type, u.value.steps, ["5:1", "5:2", "5:3"].some((id) => env.nodes.has(id)), u.value.warning],
      ["result", 3, false, undefined]);
    check("…and not the step before it", [env.undo.steps.length, env.undo.steps[0][0].id], [1, "1:1"]);
  }
  {
    const env = load();
    env.userEdit("~1:1 Card fills");
    await sleep(50);
    const r = await exec(env, 'figma.edit("+6:1 Box"); figma.splitUndo(); figma.edit("-1:1 Card"); return 1;',
      { readOnly: true });
    check("a read-only script is rolled back across Figma's steps",
      [r.type, r.rolledBack, env.nodes.has("6:1"), env.nodes.has("1:1"), env.undo.steps.length],
      ["error", true, false, true, 1]);
  }
  {
    const env = load();
    await exec(env, 'figma.edit("~1:1 Card componentPropertyDefinitions"); figma.splitUndo();' +
      ' figma.edit("~1:1 Card componentPropertyDefinitions"); return 1;');
    const u = await undoLast(env, {});
    check("properties of a component that was there get a warning",
      [u.type, u.value.steps, /properties of existing components/.test(u.value.warning)], ["result", undefined, true]);
  }
  {
    // An undo that cannot remove what the script made must not eat the stack.
    const env = load();
    env.userEdit("~1:1 Card fills");
    env.userEdit("~1:1 Card name");
    await sleep(50);
    await exec(env, 'figma.edit("+8:1 Stuck"); return 1;');
    env.keepAlive.add("8:1");
    const u = await undoLast(env, {});
    check("undo stops once a step is not the script's",
      [u.type, u.value.steps, /not everything was undone: 1 layers/.test(u.value.warning), env.undo.steps.length],
      ["result", 2, true, 1]);
  }

  // ─── ids from elsewhere ─────────────────────────────────────────────────
  {
    const env = load();
    const e = await exec(env, 'return await h.node("9:9");');
    check("h.node fails at once for an id this file lacks", /no node 9:9 in "Draft"/.test(e.text), true);
    const n = await exec(env, 'const n = await figma.getNodeByIdAsync("9:9"); return n === null;');
    check("getNodeByIdAsync gives null at once", n.value, true);
    check("…and says why", /has no such node/.test(n.logs.join("\n")), true);
    const ok = await exec(env, 'return (await h.resolve("1:1")).name;');
    check("a real id still resolves", ok.value, "Card");
  }

  // ─── the figma a script gets ────────────────────────────────────────────
  {
    const env = load();
    const close = await exec(env, "figma.closePlugin();");
    check("closePlugin is off", /closePlugin\(\) is turned off/.test(close.text), true);
    const ui = await exec(env, "figma.ui.onmessage = () => {};");
    check("ui.onmessage is guarded", /keeps the plugin connected/.test(ui.text), true);
    const show = await exec(env, 'figma.showUI("<p>hi</p>");');
    check("showUI is off", /showUI\(\) is turned off/.test(show.text), true);
    const read = await exec(env, 'return [figma.root.name, "root" in figma, typeof figma.commitUndo];');
    check("everything else passes through", read.value, ["Draft", true, "function"]);

    const fonts = await exec(env, 'const f = {family: "Inter", style: "Regular"};' +
      "await figma.loadFontAsync(f); await figma.loadFontAsync(f); return 1;");
    check("a loaded font is not loaded again", [fonts.type, env.fontLoads], ["result", ["Inter Regular"]]);

    const late = await exec(env, 'await new Promise((r) => setTimeout(r, 120));' +
      'await figma.loadFontAsync({family: "Inter", style: "Bold"}); return 1;', { timeout: 0.05 });
    check("a Figma call past the deadline aborts", [late.type, /^aborted/.test(late.text)], ["error", true]);

    const hung = await exec(env, "return await figma.teamLibrary.getAvailableLibraryVariableCollectionsAsync();",
      { timeout: 0.05 });
    check("a Figma call that never settles ends at the deadline",
      [hung.type, /^aborted: figma\.teamLibrary\.getAvailableLibraryVariableCollectionsAsync\(\) did not answer before --timeout ran out/.test(hung.text)],
      ["error", true]);
    check("…and names the script's line that awaited it", [hung.line, /^return await figma\.teamLibrary/.test(hung.source)],
      [1, true]);
    check("…which is all its stack shows, not the plugin's gate",
      hung.stack.split("\n").filter((l) => /^\s*at\s/.test(l)).map((l) => (/script:(\d+):\d+/.exec(l) || [l])[1]), ["1"]);
    const stuck = env.figma.ui.onmessage({ id: "e-stuck", type: "exec", timeout: 10,
      code: "await figma.teamLibrary.getAvailableLibraryVariableCollectionsAsync(); return 1;" });
    await sleep(20);
    const t0 = Date.now();
    await env.figma.ui.onmessage({ type: "abort", id: "e-stuck" });
    await stuck;
    const ended = env.posted.find((m) => m.id === "e-stuck" && (m.type === "result" || m.type === "error"));
    check("…or at once on the bridge's abort", [ended.type, /^aborted/.test(ended.text), Date.now() - t0 < 1000],
      ["error", true, true]);
    check("no gate outlives its script", env.api.GATES.size, 0);
    const caught = await exec(env, "try { await figma.teamLibrary.getAvailableLibraryVariableCollectionsAsync(); }" +
      ' catch (e) { return "caught"; }', { timeout: 0.05 });
    check("a script may catch it and still answer", caught.value, "caught");
    // Without the deadline these would never answer: give up on them after a second.
    const within = (p) => Promise.race([p, sleep(1000).then(() => ({ type: "no answer", text: "" }))]);
    const comp = await within(exec(env, 'return await h.importComp("KEY");', { timeout: 0.05 }));
    check("a helper's import by key ends at the deadline too",
      [comp.type, /^aborted: figma\.importComponentByKeyAsync\(\) did not answer before --timeout ran out/.test(comp.text)],
      ["error", true]);
    const bound = await within(exec(env, 'return await h.bF({name: "Box", fills: []}, 0, "KEY");', { timeout: 0.05 }));
    check("…and h.bF with a library key, which imports it",
      [bound.type, /^aborted: figma\.variables\.importVariableByKeyAsync\(\) did not answer/.test(bound.text)],
      ["error", true]);
    // Many slow calls that each answer use the time up: the error says so, and where the time went (#11).
    const slow = await exec(env, 'for (const k of ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"])\n' +
      "  await figma.importStyleByKeyAsync(k);\nreturn 1;", { timeout: 1.1 });
    check("many slow calls: the time ran out while the script waited, not a call that hung",
      [slow.type, /^aborted: --timeout ran out while the script waited for figma\.importStyleByKeyAsync\(\) — the script was stopped; of the 1\.\d s it ran, its calls to Figma took 1\.\d s: figma\.importStyleByKeyAsync\(\) ×8, 1\.\d s$/.test(slow.text), slow.line],
      ["error", true, 2]);
    // A guarded loop that spent its time waiting for Figma was slow, not endless.
    const slowLoop = await exec(env, "for (let i = 0; ; i++) {\n  await figma.importStyleByKeyAsync(\"k\");\n" +
      "  if (i === 6) { const t = Date.now(); while (Date.now() - t < 400) {} }\n}", { timeout: 1.2 });
    check("a loop that waited for Figma most of its time says so, not that it never ended",
      [slowLoop.type, /^aborted: the loop on line 3 waited for Figma most of its time, and --timeout ran out — the script was stopped; of the 1\.\d s it ran, its calls to Figma took 1\.\d s: figma\.importStyleByKeyAsync\(\) ×7, 1\.\d s$/.test(slowLoop.text)],
      ["error", true]);
    // A for … of loop has no guard: the next call finds the time up.
    const slowOf = await exec(env, "for (const k of [1, 2, 3, 4, 5, 6, 7, 8, 9]) {\n  await figma.importStyleByKeyAsync(\"k\");\n" +
      "  if (k === 7) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 400);\n}",  // busy, no loop to guard
      { timeout: 1.2 });
    check("…and so does a for … of loop that finds the time up at its next call",
      [slowOf.type, /^aborted: --timeout ran out while the script waited for Figma most of its time — the script was stopped; of the 1\.\d s it ran, its calls to Figma took 1\.\d s: figma\.importStyleByKeyAsync\(\) ×7, 1\.\d s$/.test(slowOf.text)],
      ["error", true]);
    check("…and one call that hung still says so, with no time summary under a second",
      [/did not answer before --timeout ran out — the script was stopped$/.test(hung.text)], [true]);
    const refused = await exec(env, 'return await h.var_("gone");');
    check("a key Figma refuses is still null, not an error", [refused.type, refused.value], ["result", null]);
    check("no gate outlives a helper's script either", env.api.GATES.size, 0);

    // A library call has a shorter limit of its own (--import-timeout): the script can catch it and go on.
    const limited = await within(exec(env, 'figma.edit("~1:1 Card fills");\n' +
      'return await figma.importComponentByKeyAsync("k");', { importTimeout: 0.05 }));
    check("a library call past --import-timeout fails long before --timeout, naming the call and its limit",
      [limited.type, limited.text, limited.line],
      ["error", "figma.importComponentByKeyAsync() did not answer in 0.1 s, the limit for library requests (--import-timeout)", 2]);
    check("…and the report says what the script changed before it", limited.changes && limited.changes.changed, 1);
    const goesOn = await within(exec(env, "let got = null;\n" +
      'try { got = await figma.importComponentByKeyAsync("k"); } catch (e) { return ["went on", e.message.indexOf("(--import-timeout)") > 0]; }',
      { importTimeout: 0.05 }));
    check("…with an error the script can catch, and go on", goesOn.value, ["went on", true]);
    const libs = await within(exec(env, "const out = [];\n" +
      "for (const call of [() => figma.teamLibrary.getAvailableLibraryVariableCollectionsAsync(),\n" +
      '  () => figma.variables.importVariableByKeyAsync("k"), () => h.importComp("k"), () => h.var_("k")]) {\n' +
      "  try { await call(); out.push('answered'); } catch (e) { out.push(/^figma\\.(\\S+)\\(\\) did not answer in/.exec(e.message)[1]); }\n" +
      "}\nreturn out;", { importTimeout: 0.05 }));
    check("…for figma.teamLibrary, an imported variable and the helpers that import by key too",
      libs.value, ["teamLibrary.getAvailableLibraryVariableCollectionsAsync", "variables.importVariableByKeyAsync",
        "importComponentByKeyAsync", "variables.importVariableByKeyAsync"]);
    const answered = await exec(env, 'return (await figma.importStyleByKeyAsync("k")).name;', { importTimeout: 1 });
    check("a library call that answers within the limit is untouched", answered.value, "Style");
    const notLibrary = await within(exec(env, "await new Promise((r) => setTimeout(r, 100));\n" +
      'return (await figma.getNodeByIdAsync("1:1")).name;', { importTimeout: 0.05 }));
    check("…and other calls have no such limit", notLibrary.value, "Card");
    const limitSrc = /const IMPORT_LIMIT_MS = (\d+);/.exec(src);
    check("the limit is 20 s when the bridge sends none", limitSrc && limitSrc[1], "20000");
    check("no library limit's timer outlives its script", env.api.GATES.size, 0);

    for (let i = 0; i < 150; i++) env.api.markAborted("x" + i);
    check("aborted ids are bounded", [env.api.ABORTED.size, env.api.ABORTED.has("x0"), env.api.ABORTED.has("x149")],
      [100, false, true]);
  }

  // ─── h.findAsync is a read ────────────────────────────────────────────────
  // It pauses to let the plugin take messages. For a script that calls it that is a read like h.find: what
  // the designer changes meanwhile is made in Figma, not by the script, so no undo step is kept and -R must
  // not roll it back.
  {
    const busy = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
    const slowSearch = (env) => {
      let stalled = false;
      const kid = (id, hook) => ({ id, type: "FRAME", removed: false, visible: true, width: 1, height: 1,
        get name() { if (hook) hook(); return "a" + id; } });
      globalThis.__root = { type: "FRAME", id: "9:1", findAll() { throw new Error("h.find's path"); }, children: [
        kid("9:2", () => { if (!stalled) { stalled = true; setTimeout(() => env.userEdit("~2:2 Header name"), 0); busy(60); } }),
        kid("9:3"), kid("9:4")] };
    };
    const code = 'return (await h.findAsync(globalThis.__root, { nameHas: "a" })).length;';
    check("a script that calls h.findAsync only reads", load().api.codeMayWrite(code), false);
    for (const opts of [{ readOnly: true }, {}]) {
      const env = load();
      slowSearch(env);
      const r = await exec(env, code, opts);
      await sleep(80);
      check("a designer's edit during findAsync's pause is not the script's" + (opts.readOnly ? " (-R)" : ""),
        [r.type, r.value, r.rolledBack, env.undo.log.includes("undo"), env.api.HISTORY.length, env.api.OUTSIDE.local,
         env.undo.steps.length],
        ["result", 3, undefined, false, 0, 1, 1]);
    }
  }

  // ─── checkpoints ────────────────────────────────────────────────────────
  {
    const env = load();
    const r = await exec(env, 'figma.edit("~1:1 Card fills"); return 1;', { checkpoint: "Figaro · test" });
    check("a checkpoint is saved before the script", [env.saved, r.checkpoint.id, r.checkpoint.title],
      [["Figaro · test"], "v1", "Figaro · test"]);
    env.failSaves();
    const f = await exec(env, "return 2;", { checkpoint: "Figaro · again" });
    check("a failed checkpoint is reported, the script still runs",
      [f.value, f.checkpoint.error], [2, "no edit access"]);
  }
  {
    // The bridge's own checkpoint (checkpointAuto): saved only for a script that may change the document.
    const env = load();
    const auto = { checkpoint: "Figaro · before changes by lead", checkpointAuto: true };
    env.figma.viewport = { scrollAndZoomIntoView() {} };
    const select = await exec(env, 'const n = await figma.getNodeByIdAsync("1:1");\n' +
      "figma.currentPage.selection = [n];\nfigma.viewport.scrollAndZoomIntoView([n]);\nreturn n.name;", auto);
    check("a script that only selects saves no version, and says it skipped one",
      [select.value, env.saved, select.checkpoint && select.checkpoint.skipped], ["Card", [], "the script's code changes nothing in the document"]);
    const page = await exec(env, 'await figma.setCurrentPageAsync(figma.root.children[0]); return 1;', auto);
    check("…nor one that switches the page", [env.saved, !!page.checkpoint.skipped], [[], true]);
    const writes = await exec(env, 'figma.edit("~1:1 Card fills"); return 1;', auto);
    check("a writing script still gets its version", [env.saved, writes.checkpoint.title, writes.checkpoint.id],
      [["Figaro · before changes by lead"], "Figaro · before changes by lead", "v1"]);
    // The safety net must hold for every usual way a script writes (the lead's review, 2026-11-28).
    const usual = {
      "a property": 'const n = await figma.getNodeByIdAsync("1:1"); n.name = "X"; return 1;',
      "remove()": 'const n = await figma.getNodeByIdAsync("1:1"); try { n.remove(); } catch (e) {} return 1;',
      "a helper": 'try { await h.setText(await h.node("1:1"), "x"); } catch (e) {} return 1;',
      "figma.create…": "try { figma.createFrame(); } catch (e) {} return 1;",
      "resize()": 'const n = await figma.getNodeByIdAsync("1:1"); try { n.resize(10, 10); } catch (e) {} return 1;',
      "a computed key": 'const n = await figma.getNodeByIdAsync("1:1"); const k = "name"; n[k] = "Y"; return 1;',
    };
    for (const [how, code] of Object.entries(usual)) {
      const e2 = load();
      let reply = null;
      try { reply = await exec(e2, code, auto); } catch (err) { reply = { thrown: String(err) }; }
      check("a script that writes through " + how + " still gets its automatic version", e2.saved.length, 1);
    }
    const label = await exec(env, 'figma.currentPage.selection = []; return 1;', { checkpoint: "Figaro · by hand" });
    check("a label (--checkpoint) saves one even for a script that only selects",
      [env.saved.slice(-1)[0], label.checkpoint.id], ["Figaro · by hand", "v2"]);
  }

  // ─── hot reload ─────────────────────────────────────────────────────────
  {
    const env = load();
    const before = env.figma.ui.onmessage;
    await env.figma.ui.onmessage({ type: "reload", id: "r1", code: src, html: "<p>new</p>" });
    check("the new code shows its window", env.shown.slice(-1)[0], "<p>new</p>");
    check("…takes the messages", env.figma.ui.onmessage !== before, true);
    check("…and the old listener is gone", env.handlers.length, 1);
    const r = await exec(env, 'figma.edit("~1:1 Card fills"); return 1;');
    check("changes are counted once after a reload", r.changes.changed, 1);

    await env.figma.ui.onmessage({ type: "reload", id: "r2", code: "throw new Error('broken')", html: "" });
    const err = env.posted.find((m) => m.id === "r2");
    check("a broken reload says so", err && err.text, "reload: broken");
  }

  // ─── the window's Show all: several layers selected at once ──────────────
  {
    const env = load();
    const pageA = { id: "0:1", type: "PAGE", parent: null }, pageB = { id: "0:2", type: "PAGE", parent: null };
    const a1 = { id: "1:1", type: "FRAME", parent: pageA }, a2 = { id: "1:2", type: "FRAME", parent: pageA };
    const b1 = { id: "2:1", type: "FRAME", parent: pageB };
    for (const n of [a1, a2, b1]) env.nodes.set(n.id, n);
    env.figma.currentPage = pageA;
    env.figma.viewport = { scrollAndZoomIntoView() {} };
    env.figma.setCurrentPageAsync = async (p) => { env.figma.currentPage = p; };
    env.posted.length = 0;
    await env.figma.ui.onmessage({ type: "select", id: "1:1", ids: ["1:1", "2:1", "1:2", "9:9"] });
    check("Show all selects the layers of the first one's page together", env.figma.currentPage.selection.map((n) => n.id), ["1:1", "1:2"]);
    check("…and only a layer that is really gone is reported gone, not one on another page",
          env.posted.filter((m) => m.type === "selected").map((m) => [m.id, m.ok]),
          [["1:1", true], ["2:1", true], ["1:2", true], ["9:9", false]]);
    // Figma keeps only the ancestor when a frame and its child are both set: the plugin sets the specific ones
    let held = [];
    Object.defineProperty(env.figma.currentPage, "selection", { configurable: true, get: () => held,
      set(list) { held = list.filter((n) => !list.some((o) => o !== n && (() => { for (let q = n.parent; q; q = q.parent) if (q === o) return true; return false; })())); } });
    const card = { id: "1:5", type: "FRAME", parent: pageA }, kid = { id: "1:6", type: "TEXT", parent: card }, sib = { id: "1:7", type: "TEXT", parent: pageA };
    for (const n of [card, kid, sib]) env.nodes.set(n.id, n);
    env.posted.length = 0;
    await env.figma.ui.onmessage({ type: "select", id: "1:5", ids: ["1:5", "1:6", "1:7"] });
    check("Show all with a frame and its child selects the child, not only the frame",
          [env.figma.currentPage.selection.map((n) => n.id), env.posted.filter((m) => m.type === "selected").map((m) => m.id)],
          [["1:6", "1:7"], ["1:5", "1:6", "1:7"]]);
    env.posted.length = 0;
    await env.figma.ui.onmessage({ type: "select", id: "2:1" });
    check("one id works as before", [env.figma.currentPage.id, env.figma.currentPage.selection.map((n) => n.id), env.posted.filter((m) => m.type === "selected")],
          ["0:2", ["2:1"], [{ type: "selected", id: "2:1", ok: true }]]);
  }

  // ─── pictures that come with a script ───────────────────────────────────
  {
    const env = load();
    const png = Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47]), Buffer.from("-picture-")]);
    const files = [{ name: "image", data: png.toString("base64") },
                   { name: "logo", data: Buffer.from("not a picture").toString("base64") }];
    const rect = { id: "1:2", name: "Photo", type: "RECTANGLE", fills: [{ type: "SOLID" }] };
    env.nodes.set("1:2", rect);
    env.nodes.set("1:3", { id: "1:3", name: "Group", type: "GROUP" });  // a group has no fills
    const hash = require("crypto").createHash("sha1").update(png).digest("hex");

    const r = await exec(env, "return h.image(await h.resolve('1:2'), 'image', 'fit');", { images: files });
    check("a file that came with the script fills a layer", [r.type, r.value],
      ["result", { id: "1:2", name: "Photo", mode: "fit", hash }]);
    check("…instead of its fills, by the picture's hash",
      rect.fills, [{ type: "IMAGE", scaleMode: "FIT", imageHash: hash }]);
    await exec(env, "h.image(await h.resolve('1:2'), 'image');", { images: files });
    check("…fill is the default mode", rect.fills[0].scaleMode, "FILL");
    await exec(env, "h.image(await h.resolve('1:2'), 'image', 'CROP');", { images: files });
    check("crop starts with the whole picture", [rect.fills[0].scaleMode, rect.fills[0].imageTransform],
      ["CROP", [[1, 0, 0], [0, 1, 0]]]);
    await exec(env, "h.image(await h.resolve('1:2'), 'image', 'tile');", { images: files });
    check("tile keeps the picture's own size", [rect.fills[0].scaleMode, rect.fills[0].scalingFactor], ["TILE", 1]);
    await exec(env, "h.image(await h.resolve('1:2'), new Uint8Array([0x89, 0x50, 1, 2]), 'fit');");
    check("bytes work without a file", rect.fills[0].scaleMode, "FIT");

    const fails = async (code, opts) => {
      const e = await exec(env, code, opts);
      return e.type === "error" ? e.text : "no error: " + JSON.stringify(e.value);
    };
    check("a group has no fills, and the error says what to do instead",
      /GROUP .* has no fills.*frame, a rectangle or a shape/.test(
        await fails("h.image(await h.resolve('1:3'), 'image');", { images: files })), true);
    check("…and a bridge that dropped the file is named as a second cause",
      /bridge is older than the CLI.*start-bridge\.sh/.test(
        await fails("h.image(await h.resolve('1:2'), 'photo');")), true);
    check("a name that did not come lists those that did",
      /no file named "photo" came with the script \(it has: image, logo\)/.test(
        await fails("h.image(await h.resolve('1:2'), 'photo');", { images: files })), true);
    check("…and with none, says how to bring one",
      /no file named "photo".*figaro exec --image photo=FILE/.test(
        await fails("h.image(await h.resolve('1:2'), 'photo');")), true);
    check("a mode that does not exist is refused",
      /the mode is fill, fit, crop or tile, not "stretch"/.test(
        await fails("h.image(await h.resolve('1:2'), 'image', 'stretch');", { images: files })), true);
    check("Figma's refusal of the bytes comes with what it takes",
      /Figma refused the picture: Image type is unsupported \(it takes PNG, JPEG and GIF up to 4096 px/.test(
        await fails("h.image(await h.resolve('1:2'), 'logo');", { images: files })), true);
    check("a refused picture leaves the fills as they were", rect.fills[0].scaleMode, "FIT");
    check("a script that fills a layer counts as one that writes",
      [env.api.codeMayWrite("h.image(n, 'image');"), env.api.codeMayWrite("return h.shot(n);")], [true, false]);
  }

  // ─── -R and Figma's own relayout (#13) ───────────────────────────────────
  {
    const wait60 = "await new Promise((r) => setTimeout(r, 60)); ";
    const frameIn = (env, layoutMode) => { env.nodes.get("1:1").layoutMode = layoutMode; };
    const rollback = (r) => [r.rolledBack === true, /^read-only: the script changed/.test(r.text || "")];

    // --lib files are read like the script: a lib that only reads is no writer.
    {
      const env = load();
      const reader = { name: "count.js", hash: "c1", code: "async function slow() {\n  await new Promise((r) => setTimeout(r, 60));\n" +
        "  const out = {}; out.n = (out.n || 0) + 1; return out.n;\n}\nfunction tally(rows) { const acc = {}; " +
        "for (const r of rows) acc[r] = (acc[r] || 0) + 1; return acc; }" };
      check("code with a lib that only reads counts as reading",
        [env.api.codeMayWrite("return lib.tally([1]);", [reader]), env.api.whyMayWrite("return 1;", [reader])], [false, null]);
      const writer = { name: "touch.js", hash: "t1", code: "function touch(n) { n.name = 'x'; }\nfunction edit() { figma.edit('~1:1 Card fills'); }" };
      check("…a lib that may write is named", env.api.whyMayWrite("return 1;", [reader, writer]),
        "`n.name =`, `figma.edit()` in lib touch.js");
      check("…and one the plugin has no code of is a writer", env.api.whyMayWrite("return 1;", [{ name: "a", hash: "zz" }]),
        "it runs --lib files");
      frameIn(env, "VERTICAL");
      const run = exec(env, "return await lib.slow();", { readOnly: true, libs: [reader] });
      await sleep(20);
      env.figmaEdit("~1:1 Card height", "~1:1 Card y");
      const r = await run;
      check("-R with a --lib that only reads: Figma's relayout is not rolled back",
        [r.type, r.value, r.rolledBack, env.undo.log.includes("undo"), /^read-only: 1 changed .*nothing rolled back/.test(r.notice)],
        ["result", 1, undefined, false, true]);
      // by hash alone, as the second call sends it
      const again = exec(env, "return await lib.slow();", { readOnly: true, libs: [{ name: "count.js", hash: "c1" }] });
      await sleep(20);
      env.figmaEdit("~1:1 Card height");
      const r2 = await again;
      check("…the same when the call sends the hash only", [r2.type, r2.rolledBack, env.undo.log.includes("undo")],
        ["result", undefined, false]);
      const w = await exec(env, "lib.edit(); return 1;", { readOnly: true, libs: [writer] });
      check("-R with a lib that writes is rolled back, and the lib quoted",
        [w.type, w.rolledBack, /\(`n\.name =`, `figma\.edit\(\)` in lib touch\.js\)/.test(w.text)], ["error", true, true]);
    }

    // The script's own counters, deeper than one level or through a lookup (Eugene's shapes).
    {
      const env = load();
      const reads = [
        "const vars = {};\nfor (const n of figma.currentPage.findAll()) {\n  const varId = n.id;\n" +
          "  vars[varId] = vars[varId] || { n: 0, props: {}, inInst: 0 };\n  vars[varId].n += 1;\n" +
          "  vars[varId].props[n.type] = 1;\n  vars[varId].inInst += 1;\n}\nreturn vars;",
        "const acc = {};\nfor (const n of figma.currentPage.findAll()) {\n" +
          "  const e = acc[n.type] || { count: 0, sizes: {}, colors: {} };\n  e.count++;\n  e.sizes[n.width] = 1;\n" +
          "  e.colors[await vn(n)] = 1;\n  acc[n.type] = e;\n}\nreturn acc;",
        "const acc = {}; for (const n of xs) { const e = acc[n.type] || (acc[n.type] = { count: 0 }); e.count++; }",
        "const acc = {}; for (const n of xs) { let e = acc[n.type]; if (!e) { e = { count: 0 }; acc[n.type] = e; } e.count++; }",
        "const vars = {}; if (!vars[id]) vars[id] = { props: {} }; vars[id].props[p] = (vars[id].props[p] || 0) + 1;",
      ];
      check("counters in lookups of the script's own data are reading", reads.map((c) => env.api.codeMayWrite(c)), reads.map(() => false));
      const writes = [
        "const vars = {}; vars[k] = node; vars[k].name = 'x';",
        "const vars = {}; vars[k] = figma.currentPage; vars[k].name = 'x';",
        "const vars = {}; vars[k] = vars[k] || { props: {} }; vars[k].props = figma.currentPage; vars[k].props.name = 'x';",
        "const rows = Array.from(figma.currentPage.children); rows[0].name = 'x';",
        "const rows = []; rows.push(n); rows[0].name = 'x';",
        "const acc = {}; acc[k] = n; const e = acc[k]; e.count++;",
        "const acc = {}; const e = acc[k] || { node: null }; e.node = figma.currentPage; e.node.name = 'x';",
        "function bump(o) { o[0]++; } bump([0]);",
      ];
      check("…a layer kept in them, or a parameter, is still a write", writes.map((c) => env.api.codeMayWrite(c)), writes.map(() => true));
      frameIn(env, "VERTICAL");
      const run = exec(env, "const vars = {};\nconst n = await figma.getNodeByIdAsync('1:1');\n" + wait60 +
        "vars[n.id] = vars[n.id] || { n: 0 };\nvars[n.id].n += 1;\nreturn vars;", { readOnly: true });
      await sleep(20);
      env.figmaEdit("~1:1 Card height");
      const r = await run;
      check("-R with a counter in a lookup: Figma's change is not rolled back",
        [r.type, r.rolledBack, env.undo.log.includes("undo")], ["result", undefined, false]);
    }

    // Layout-only changes on auto-layout frames, whatever the verdict on the code.
    {
      const env = load();
      frameIn(env, "VERTICAL");
      const code = "function walk(n, acc) { acc.count++; } walk(figma.currentPage, { count: 0 }); " + wait60 + "return 1;";
      const run = exec(env, code, { readOnly: true });
      await sleep(20);
      env.figmaEdit("~1:1 Card height", "~1:1 Card y", "~1:1 Card relativeTransform");
      const r = await run;
      check("-R, code that looks like it writes, only layout on an auto-layout frame: not rolled back",
        [r.type, r.rolledBack, env.undo.log.includes("undo"), env.undo.steps.length], ["result", undefined, false, 0]);
      check("…and told", /^read-only: 1 changed in the file while the script ran \(Card\) — only layout \(height, relativeTransform, y\) on frames in auto layout/.test(r.notice) &&
        /writes no layout: not by the script, so nothing rolled back$/.test(r.notice), true);
      check("…the code's own history has no step for it", [env.api.HISTORY.length, r.changes], [0, undefined]);

      // the same code writing layout is the script's
      const resize = exec(env, "function walk(n, acc) { acc.count++; } walk(figma.currentPage, { count: 0 }); " + wait60 +
        "const n = figma.getNodeById('1:1'); if (n.width < 0) n.resize(1, 1); return 1;", { readOnly: true });
      await sleep(20);
      env.figmaEdit("~1:1 Card height");
      env.undo.pending.push(parse("~1:1 Card height", "LOCAL"));
      const rr = await resize;
      check("…with node.resize() in the code: rolled back", rollback(rr), [true, true]);
      const helper = exec(env, "const n = figma.getNodeById('1:1'); " + wait60 + "await h.hug(n); return 1;", { readOnly: true });
      await sleep(20);
      env.figmaEdit("~1:1 Card height");
      env.undo.pending.push(parse("~1:1 Card height", "LOCAL"));
      check("…and with a helper that may lay out", rollback(await helper), [true, true]);
      const keyed = exec(env, "const n = figma.getNodeById('1:1'); const k = 'layoutPositioning'; " + wait60 + "n[k] = 'ABSOLUTE'; return 1;", { readOnly: true });
      await sleep(20);
      env.figmaEdit("~1:1 Card height");
      env.undo.pending.push(parse("~1:1 Card height", "LOCAL"));
      check("…and with a property named by a variable", rollback(await keyed), [true, true]);

      // not in auto layout, or more than layout changed: today's behaviour
      frameIn(env, "NONE");
      const flat = exec(env, code, { readOnly: true });
      await sleep(20);
      env.figmaEdit("~1:1 Card height");
      env.undo.pending.push(parse("~1:1 Card height", "LOCAL"));
      check("a frame that is not in auto layout: rolled back", rollback(await flat), [true, true]);
      frameIn(env, "VERTICAL");
      const more = exec(env, code, { readOnly: true });
      await sleep(20);
      env.figmaEdit("~1:1 Card height", "~1:1 Card fills");
      env.undo.pending.push(parse("~1:1 Card height", "LOCAL"));
      check("…or a change that is not layout", rollback(await more), [true, true]);
    }

    // The designer worked in the file while a -R script that may write ran.
    {
      const env = load();
      const code = "figma.edit('~1:1 Card fills'); " + wait60 + "return 1;";
      const quiet = await exec(env, "figma.edit('~1:1 Card fills'); return 1;", { readOnly: true });
      check("no sign of the designer: rolled back as before", rollback(quiet), [true, true]);
      check("…and no listener is left but the plugin's own", [env.others.selectionchange.length, env.others.currentpagechange.length], [1, 1]);

      const run = exec(env, code, { readOnly: true });
      await sleep(20);
      env.figma.currentPage.selection = [{ id: "9:9" }];
      env.fire("selectionchange");
      const r = await run;
      env.figma.currentPage.selection = [];
      check("the selection changed during the run: nothing is rolled back",
        [r.type, r.rolledBack, env.undo.reverted.length, env.undo.steps.length], ["error", undefined, 1, 1]);
      check("…and the reply says so, with the layers",
        r.text, "read-only: 1 changed in the file while the script ran and the designer was working in it " +
          "(the selection changed), so nothing was rolled back; what the script itself changed may be among them — " +
          "check these layers (Card) in the changes above and use `figaro undo` only if they are the script's");
      check("…the changes are in the reply and `figaro undo` can take them back",
        [r.changes.changed, env.api.HISTORY.length], [1, 1]);
      const page = exec(env, code, { readOnly: true });
      await sleep(20);
      env.fire("currentpagechange");
      const rp = await page;
      check("the page changed during the run: the same", [rp.type, rp.rolledBack, /the page was switched/.test(rp.text)], ["error", undefined, true]);
      const sel = exec(env, code, { readOnly: true });
      await sleep(20);
      env.figma.currentPage.selection = [{ id: "1:1" }];
      const rs = await sel;
      env.figma.currentPage.selection = [];
      check("a changed layer is selected at the end: the same", [rs.rolledBack, /a layer it changed is selected/.test(rs.text)], [undefined, true]);
      check("…and no listener is left but the plugin's own", [env.others.selectionchange.length, env.others.currentpagechange.length], [1, 1]);

      // the script's own doing is no sign
      const own = exec(env, "figma.edit('~1:1 Card fills'); figma.currentPage.selection = [{ id: '1:1' }]; " + wait60 + "return 1;", { readOnly: true });
      await sleep(20);
      env.figma.currentPage.selection = [{ id: "9:9" }];
      env.fire("selectionchange");
      const ro = await own;
      env.figma.currentPage.selection = [];
      check("a script that sets the selection itself: rolled back", rollback(ro), [true, true]);

      // two runs at once: each has its own listeners, and they are gone after
      const a = exec(env, "await new Promise((r) => setTimeout(r, 80)); return 1;", { readOnly: true });
      const b = exec(env, code, { readOnly: true });
      await sleep(10);
      check("each -R run that may write has a listener of each kind", [env.others.selectionchange.length, env.others.currentpagechange.length], [2, 2]);
      await Promise.all([a, b]);
      check("…and none stays", [env.others.selectionchange.length, env.others.currentpagechange.length], [1, 1]);
    }

    // Review fixes: the selection, the layout scan, a hanging variable list, paint, variable properties.
    {
      const env = load();
      const edit = "figma.edit('~1:1 Card fills'); ";
      // a script that works on the selection owns the selected layers' changes
      env.figma.currentPage.selection = [{ id: "1:1" }];
      const works = await exec(env, "const n = figma.currentPage.selection[0]; " + edit + "return n.id;", { readOnly: true });
      check("a -R script that works on the selection: its changes to selected layers are rolled back", rollback(works), [true, true]);
      const helper = await exec(env, "const n = h.sel()[0]; " + edit + "return n.id;", { readOnly: true });
      check("…also through a helper that takes the selection", rollback(helper), [true, true]);
      const lib = { name: "pick.js", hash: "p1", code: "function pick() { return figma.currentPage.selection; }" };
      const viaLib = await exec(env, "lib.pick(); " + edit + "return 1;", { readOnly: true, libs: [lib] });
      check("…and through a lib", rollback(viaLib), [true, true]);
      const blind = await exec(env, edit + "return 1;", { readOnly: true });
      check("a script that never looks at the selection, with a changed layer selected: kept",
        [blind.rolledBack, /a layer it changed is selected/.test(blind.text)], [undefined, true]);
      env.figma.currentPage.selection = [];

      // a selection that only shrinks is no activity; one that gains a layer is
      env.figma.currentPage.selection = [{ id: "1:1" }, { id: "2:2" }];
      const shrink = exec(env, edit + wait60 + "return 1;", { readOnly: true });
      await sleep(20);
      env.figma.currentPage.selection = [{ id: "2:2" }];
      env.fire("selectionchange");
      const rs = await shrink;
      check("a selection that only shrank during the run: rolled back", rollback(rs), [true, true]);
      env.figma.currentPage.selection = [];

      // the wait for a version before the code runs is no activity
      env.slowSaves(80);
      const saving = exec(env, edit + "return 1;", { readOnly: true, checkpoint: "before" });
      await sleep(20);
      env.figma.currentPage.selection = [{ id: "9:9" }];
      env.fire("selectionchange");
      env.fire("currentpagechange");
      const rv = await saving;
      env.slowSaves(0);
      env.figma.currentPage.selection = [];
      check("a selection or page change while the version is saved: rolled back", rollback(rv), [true, true]);
    }
    {
      // writes that the layout scan has to understand: a real resize is not Figma's relayout
      const env = load();
      env.nodes.get("1:1").layoutMode = "VERTICAL";
      const forms = [
        "const n = figma.getNodeById('1:1'); ({ a: n.width } = { a: 5 });",
        "const n = figma.getNodeById('1:1'); for (n.width of [5]) {}",
        "const n = figma.getNodeById('1:1'); const o = { a: 1 }; for (n.x in o) {}",
        "const n = figma.getNodeById('1:1'); ++n.width;",
        "const n = figma.getNodeById('1:1'); [n.width, n.height] = [5, 5];",
      ];
      const results = [];
      for (const form of forms) {
        const run = exec(env, form + " await new Promise((r) => setTimeout(r, 60)); return 1;", { readOnly: true });
        await sleep(20);
        env.figmaEdit("~1:1 Card height");
        env.undo.pending.push(parse("~1:1 Card height", "LOCAL"));
        results.push(rollback(await run)[0]);
      }
      check("a layout write as a destructuring, a for head or ++n.width keeps the rollback", results, forms.map(() => true));
    }
    {
      // a variable list that never comes must not hold the reply
      const env = load();
      env.hangVariableList();
      const t0 = Date.now();
      const r = await exec(env, "const v = (await figma.variables.getLocalVariablesAsync()); return 1;".replace("(await figma.variables.getLocalVariablesAsync())", "1") + " /* setValueForMode */ figma.variables.setValueForMode;", { timeout: 20 });
      check("a hanging variable list: the script still answers, saying the variables are not named",
        [r.type, Date.now() - t0 < 5000, /not named/.test(r.notice)], ["result", true, true]);
    }
    {
      // the end snapshot stays within the script's deadline and a little more; the first within a quarter of it
      const env = load();
      env.hangListAfter(1);
      const t0 = Date.now();
      const late = await exec(env, 'figma.variables.setValueForMode; await new Promise((r) => setTimeout(r, 900)); return 1;', { timeout: 1 });
      check("a script that ends near --timeout with a hanging end snapshot replies in time",
        [late.type, Date.now() - t0 < 1800, /not named/.test(late.notice)], ["result", true, true]);
      const env2 = load();
      env2.hangVariableList();
      const t1 = Date.now();
      const short = await exec(env2, 'figma.variables.setValueForMode; const n = await figma.getNodeByIdAsync("1:1"); return n ? 1 : 0;', { timeout: 1 });
      check("a hung list does not use the script's time before it starts",
        [short.type, Date.now() - t1 < 1700], ["result", true]);
    }
    {
      // variable writes the scanner can't pin to a layer: noticed under -R, the variable named
      const forms = [
        "v['scopes'] = ['ALL_FILLS'];",
        "Object.assign(v, { scopes: ['ALL_FILLS'] });",
        "v.name = 'Renamed';",
      ];
      for (const form of forms) {
        const env = load();
        const r = await exec(env, "const v = (await figma.variables.getLocalVariablesAsync())[0]; " + form + " return 1;", { readOnly: true });
        check("variable write " + form, [r.type, /-R cannot roll it back/.test(r.notice || ""), r.changes && r.changes.variables && r.changes.variables.count],
          ["result", true, 1]);
      }
    }
    {
      // h.annotations(undefined) reads the selection: its changed layers are the script's own
      const env = load();
      env.figma.currentPage.selection = [{ id: "1:1" }];
      for (const call of ["h.annotations(undefined)", "h.annotations(null)"]) {
        const r = await exec(env, "try { await " + call + "; } catch (e) {} figma.edit('~1:1 Card fills'); return 1;", { readOnly: true });
        check("a script that reads the selection through " + call + ": rolled back", rollback(r), [true, true]);
      }
      env.figma.currentPage.selection = [];
    }

    {
      const env = load();
      // paint the script itself wrote stays its own change
      const code = 'const v = (await figma.variables.getLocalVariablesAsync())[0]; v.setValueForMode("m1", { r: 1, g: 0, b: 0 });' +
        ' figma.getNodeById("1:1").fills = []; figma.edit("~1:1 Card fills", "~1:2 Box strokes"); return 1;';
      const r = await exec(env, code);
      check("a layer whose paint the code wrote is not counted as repainted",
        [r.changes.repainted, r.changes.ownChanged, r.changes.ownProps], [1, 1, { fills: 1 }]);
      const helper = await exec(env, 'const v = (await figma.variables.getLocalVariablesAsync())[0]; v.setValueForMode("m1", { r: 2, g: 0, b: 0 });' +
        ' const H = h; figma.edit("~1:2 Box strokes"); return 1;');
      check("…and none is when a helper may paint", [helper.changes.repainted, helper.changes.changed], [undefined, 1]);

      // variable properties are variable writes: -R says it cannot roll them back, and the variable is named
      const ro = await exec(env, 'const v = (await figma.variables.getLocalVariablesAsync())[0]; v.scopes = ["ALL_FILLS"]; return 1;', { readOnly: true });
      check("a variable property written under -R is noticed", [ro.type, /cannot roll it back|-R cannot/.test(ro.notice || ""), ro.changes && ro.changes.variables && ro.changes.variables.names],
        ["result", true, ["Brand"]]);
      for (const code of ["v.description = 'x';", "v.hiddenFromPublishing = true;", "v.scopes ||= [];"]) {
        const may = env.api.codeMayWrite("const v = figma.root; " + code);
        check("variable property " + code, may, true);
      }
    }
    {
      // purging the layers of a made instance happens once: many creates stay quick
      const env = load();
      const creates = Array.from({ length: 3000 }, (_, i) => `"+30:${i} N${i}"`).join(", ");
      const changes = Array.from({ length: 3000 }, (_, i) => `"~40:${i} M${i} fills"`).join(", ");
      const t0 = Date.now();
      const r = await exec(env, `figma.edit(${changes}); figma.edit(${creates}); return 1;`);
      check("thousands of creates and changes: the report is right and quick", [r.changes.created, r.changes.changed, Date.now() - t0 < 4000], [3000, 3000, true]);
    }

    // What a removed instance leaves is no change of the script's.
    {
      const env = load();
      const r = await exec(env, 'figma.edit("+9:1 Tmp"); figma.edit("~I9:1;4:4 Label effects fills", "~I9:1;4:5 Icon strokes effectStyleId");' +
        'figma.edit("~1:2 Box strokesIncludedInLayout"); figma.edit("-9:1"); return 1;');
      check("the layers of a made and removed instance are dropped from the report",
        [r.changes.created, r.changes.changed, r.changes.props, r.changes.items.map((i) => i.id)],
        [0, 1, { strokesIncludedInLayout: 1 }, ["1:2"]]);
      const w = await exec(env, 'figma.edit("+9:3 Tmp", "+9:4 Inst ^9:3", "~I9:4;1:1 Label effects");' +
        'figma.removeWith("9:3", "9:4"); return 1;');
      check("…also when it went with its parent", w.changes, undefined);
      const kept = await exec(env, 'figma.edit("+9:5 Inst", "~I9:5;1:1 Label effects", "~I9:5;1:2;3:3 Icon fills"); return 1;');
      check("…and the layers of an instance that stays are part of making it",
        [kept.changes.created, kept.changes.changed, kept.changes.props], [1, 0, {}]);
    }

    // A variable edit: the variables are named, the layers repainted are told apart.
    {
      const env = load();
      const r = await exec(env, 'const v = (await figma.variables.getLocalVariablesAsync())[0];' +
        ' v.setValueForMode("m1", { r: 1, g: 0, b: 0 }); figma.edit("~1:1 Card fills", "~1:2 Box strokes", "~1:3 Tag styledTextSegments"); return 1;');
      const c = r.changes;
      check("a variable edit names the variable", c.variables, { count: 1, names: ["Brand"] });
      check("…and the layers that only repainted", [c.repainted, c.ownChanged, c.ownProps, c.changed], [3, 0, {}, 3]);
      const both = await exec(env, 'const all = await figma.variables.getLocalVariablesAsync();' +
        ' all[1].setValueForMode("m1", { r: 0, g: 1, b: 0 }); all[2].setValueForMode("m1", { r: 0, g: 1, b: 1 });' +
        ' figma.edit("~1:1 Card fills", "~1:2 Box height"); return 1;');
      check("variables are counted, and a layer that changed more than paint stays its own",
        [both.changes.variables, both.changes.repainted, both.changes.ownChanged, both.changes.ownProps],
        [{ count: 2, names: ["Accent", "Gap"] }, 1, 1, { height: 1 }]);
      const only = await exec(env, 'const v = (await figma.variables.getLocalVariablesAsync())[0]; v.setValueForMode("m1", { r: 0, g: 0, b: 1 }); return 1;');
      check("a variable edit with no layer reported still has its report",
        [only.changes.variables.names, only.changes.changed, only.changes.repainted], [["Brand"], 0, undefined]);
      const none = await exec(env, 'const v = (await figma.variables.getLocalVariablesAsync())[0]; if (v.name === "none") v.setValueForMode("m1", {}); figma.edit("~1:1 Card fills"); return 1;');
      check("a variable the code names but doesn't edit is not reported", [none.changes.variables, none.changes.repainted], [undefined, undefined]);
    }
  }

  // ─── a helper's long walk ───────────────────────────────────────────────
  {
    const env = load();
    const r = await exec(env, "return await h.annotations();");
    check("h.annotations reads the page by default", [r.type, r.value], ["result", []]);
    // Every clock reading jumps 100 ms: the walk stops to breathe at once, and
    // the script's own h.ck() finds the deadline gone.
    const now = Date.now;
    let clock = now();
    Date.now = () => (clock += 100);
    let late;
    try {
      late = await exec(env, "return await h.annotations();", { timeout: 0.15 });
    } finally {
      Date.now = now;
    }
    check("…and stops when the script's time is up", [late.type, /^aborted:/.test(late.text)], ["error", true]);
  }

  // ─── an opacity of its own on a colour token ────────────────────────────
  // A paint bound to a colour variable has the colour's alpha as its opacity. One a script gave
  // another opacity is drawn so until Figma takes the alpha again — in an instance, at a copy
  // and paste — so the reply's notice tells it.
  {
    const env = load();
    const vars = {
      "VariableID:9:1": { name: "Color/Green/500", a: 1 },
      "VariableID:9:2": { name: "Color/Scrim", a: 0.12 },
    };
    env.figma.variables.getVariableByIdAsync = async (id) => {
      if (id === "VariableID:9:9") return new Promise(() => {});  // Figma never answers
      const v = vars[id];
      return v ? { name: v.name, resolveForConsumer: () => ({ value: { r: 0, g: 0, b: 0, a: v.a } }) } : null;
    };
    let styles = 0;
    env.figma.getStyleByIdAsync = async () => { styles++; return { name: "Blue 500", paints: [{ type: "SOLID" }] }; };
    const paint = (opacity, varId, extra) => Object.assign({ type: "SOLID", color: { r: 0, g: 0, b: 0 }, opacity },
      varId ? { boundVariables: { color: { type: "VARIABLE_ALIAS", id: varId } } } : {}, extra);
    const layer = (id, name, fills, more) => env.nodes.set(id, Object.assign({ id, name, type: "FRAME", fills,
      strokes: [], fillStyleId: "", strokeStyleId: "" }, more));

    layer("1:1", "Tile", [paint(0.12, "VariableID:9:1")]);
    const r = await exec(env, 'figma.edit("~1:1 Tile fills"); return 1;');
    check("a token's paint at an opacity of its own is told",
      [r.type, (r.notice || "").split(":")[0] + ":" + (r.notice || "").split(":")[1].split(",")[0]],
      ["result", "the fill of \"Tile\" (1:1) is at 12% on Color/Green/500"]);
    check("…with its alpha, and why it won't last", [/whose alpha is 100%: Figma's UI can't give a colour token/.test(
      r.notice), /An instance of it has the token's alpha at once/.test(r.notice)], [true, true]);

    layer("1:1", "Tile", [paint(1, "VariableID:9:1"), paint(0.12, "VariableID:9:2")]);
    const fine = await exec(env, 'figma.edit("~1:1 Tile fills"); return 1;');
    check("a token's paint at the token's own alpha is fine", fine.notice, undefined);

    layer("1:1", "Tile", [paint(0.3, null), paint(0.5, "VariableID:9:1", { visible: false })]);
    const raw = await exec(env, 'figma.edit("~1:1 Tile fills"); return 1;');
    check("…and so are a colour with no token and a hidden paint", raw.notice, undefined);

    // A style's paint: written over, the style is detached and the bound paint reads 100% again, so
    // the opacity never took; a style still on the layer gives its paint as it is.
    layer("1:1", "Card", [paint(1, "VariableID:9:1")]);
    const detached = await exec(env, 'figma.edit("~1:1 Card fills fillStyleId"); return 1;');
    layer("1:1", "Card", [paint(0.5, null)], { fillStyleId: "S:1" });
    const styled = await exec(env, 'figma.edit("~1:1 Card fills fillStyleId"); return 1;');
    check("a paint style needs no look of its own", [detached.notice, styled.notice, styles], [undefined, undefined, 0]);

    const dot = JSON.stringify(paint(0.4, "VariableID:9:1"));
    const made = await exec(env, 'figma.edit("+5:1 Dot"); const n = figma.getNodeById("5:1");\n' +
      `n.fills = []; n.strokes = [${dot}]; return 1;`);
    check("a new layer is looked at too, its strokes as well",
      /^the stroke of "Dot" \(5:1\) is at 40%/.test(made.notice || ""), true);

    for (let i = 0; i < 5; i++) layer("6:" + i, "Sq" + i, [paint(0.05, "VariableID:9:1")]);
    const many = await exec(env, 'figma.edit("~6:0 Sq0 fills", "~6:1 Sq1 fills", "~6:2 Sq2 fills", ' +
      '"~6:3 Sq3 fills", "~6:4 Sq4 fills"); return 1;');
    check("three are named, the rest counted", [(many.notice.match(/the fill of/g) || []).length,
      / and 2 more: /.test(many.notice)], [3, true]);

    layer("1:1", "Tile", [paint(0.12, "VariableID:9:1")]);
    const moved = await exec(env, 'figma.edit("~1:1 Tile x"); return 1;');
    check("a layer the script moved, not repainted, is not looked at", moved.notice, undefined);
    const read = await exec(env, "return figma.root.name;");
    check("…nor anything after a script that only reads", read.notice, undefined);

    layer("1:1", "Tile", [paint(0.12, "VariableID:9:9")]);
    const t0 = Date.now();
    const slow = await exec(env, 'figma.edit("~1:1 Tile fills"); return 1;');
    check("a variable Figma never gives holds the answer half a second at most, and tells nothing",
      [slow.type, slow.notice, Date.now() - t0 < 1500], ["result", undefined, true]);
  }

  // …when the look runs, what it looks at, and what it lets be
  {
    const env = load();
    let asked = 0;
    const alias = { type: "VARIABLE_ALIAS", id: "VariableID:9:1" };
    // What each variable resolves to. 9:4 is a composed colour (a colour and an opacity of 60%) that
    // comes back as it was written, 9:5 the same one resolved to a colour.
    const values = {
      "VariableID:9:1": { r: 0, g: 0, b: 0 },
      "VariableID:9:2": { r: 0, g: 0, b: 0, a: Math.fround(0.12) },
      "VariableID:9:4": { color: alias, opacity: 60 },
      "VariableID:9:5": { r: 0, g: 0, b: 0, a: Math.fround(0.6) },
    };
    env.figma.variables.getVariableByIdAsync = async (id) => {
      asked++;
      if (id === "VariableID:9:9") return new Promise(() => {});  // Figma never answers
      return values[id] ? { name: "Tok/" + id.slice(-1), resolveForConsumer: () => ({ value: values[id] }) } : null;
    };
    const paint = (opacity, varId) => ({ type: "SOLID", color: { r: 0, g: 0, b: 0 }, opacity,
      boundVariables: { color: { type: "VARIABLE_ALIAS", id: varId } } });
    const layer = (id, name, fills, more) => env.nodes.set(id, Object.assign({ id, name, type: "FRAME", fills,
      strokes: [], fillStyleId: "", strokeStyleId: "" }, more));
    const odd = () => layer("1:1", "Tile", [paint(0.12, "VariableID:9:1")]);
    const paintIt = 'figma.edit("~1:1 Tile fills"); ';

    layer("1:1", "Tile", [paint(0.12, "VariableID:9:2")]);
    const float = await exec(env, paintIt + "return 1;");
    check("a variable's own alpha, as Figma's floats have it, is fine", [float.notice, asked], [undefined, 1]);
    layer("1:1", "Tile", [paint(0.6, "VariableID:9:4"), paint(0.6, "VariableID:9:5")]);
    const composed = await exec(env, paintIt + "return 1;");
    check("a composed colour variable is not warned of, resolved or not", composed.notice, undefined);
    layer("1:1", "Tile", [paint(0.12, "VariableID:9:5")]);
    const over = await exec(env, paintIt + "return 1;");
    check("…but an opacity that is not its own is", /is at 12% on Tok\/5, whose alpha is 60%/.test(over.notice || ""), true);
    check("…with a variable of this colour at that opacity named first",
      / Instead, a colour variable that is this colour at 12% \(composed: .*, or the opacity of a layer/.test(over.notice), true);

    asked = 0;
    odd();
    const rolled = await exec(env, paintIt + "return 1;", { readOnly: true });
    check("-R: nothing is looked at, the change is rolled back", [rolled.rolledBack, rolled.notice, asked], [true, undefined, 0]);
    odd();
    const quick = await exec(env, paintIt + "return 1;", { quick: true });
    check("…nor after a quick read", [quick.notice, asked], [undefined, 0]);
    odd();
    const late = await exec(env, paintIt + "while (true) {}", { timeout: 0.05 });
    check("…nor after a script stopped at --timeout", [late.type, /^aborted/.test(late.text), late.notice, asked],
      ["error", true, undefined, 0]);
    odd();
    const running = env.figma.ui.onmessage({ type: "exec", id: "o-stop", timeout: 10,
      code: paintIt + 'await figma.importComponentByKeyAsync("k"); return 1;' });
    await sleep(40);
    await env.figma.ui.onmessage({ type: "abort", id: "o-stop" });
    await running;
    check("…nor after the bridge's abort", [env.posted.find((m) => m.id === "o-stop").notice, asked,
      env.api.ABORTED.has("o-stop")], [undefined, 0, false]);
    odd();
    const ending = env.figma.ui.onmessage({ type: "exec", id: "o-late", timeout: 10, code: paintIt + "return 1;" });
    env.figma.ui.onmessage({ type: "abort", id: "o-late" });  // as the script ends
    await ending;
    check("…or one that comes as the script ends", [env.posted.find((m) => m.id === "o-late").notice, asked],
      [undefined, 0]);

    odd();
    const threw = await exec(env, paintIt + 'throw new Error("boom");');
    check("a script that failed for another reason is still told", [threw.type, /is at 12%/.test(threw.notice || "")],
      ["error", true]);

    // the layers of an instance, of a new one too
    layer("I8:1;2:2", "Dot", [paint(0.3, "VariableID:9:1")]);
    layer("8:1", "Inst", []);
    const inNew = await exec(env, 'figma.edit("+8:1 Inst", "~I8:1;2:2 Dot fills"); return 1;');
    check("a layer painted inside a new instance is looked at",
      /the fill of "Dot" \(I8:1;2:2\) is at 30%/.test(inNew.notice || ""), true);
    check("…and stays out of the report's changes", [inNew.changes.created, inNew.changes.changed], [1, 0]);
    const inOld = await exec(env, 'figma.edit("~I8:1;2:2 Dot fills"); return 1;');
    check("…and one inside an instance that was there", /\(I8:1;2:2\) is at 30%/.test(inOld.notice || ""), true);

    // what must not break it
    layer("1:1", "Text", Symbol("figma.mixed"), { strokes: [paint(0.12, "VariableID:9:1")], fillStyleId: Symbol("mixed") });
    const mixed = await exec(env, 'figma.edit("~1:1 Text fills strokes"); return 1;');
    check("mixed fills are passed over, the strokes still looked at",
      [mixed.type, /^the stroke of "Text" \(1:1\) is at 12%/.test(mixed.notice || "")], ["result", true]);
    layer("1:1", "Sky", [{ type: "GRADIENT_LINEAR", opacity: 0.5, gradientStops: [] }, { type: "IMAGE", opacity: 0.5 }],
      { fillStyleId: "S:1" });
    const gradient = await exec(env, 'figma.edit("~1:1 Sky fills"); return 1;');
    check("…and gradient and image paints", [gradient.type, gradient.notice], ["result", undefined]);
    layer("3:1", "Gone", [paint(0.12, "VariableID:9:1")], { removed: true });
    const gone = await exec(env, 'figma.edit("~3:1 Gone fills", "~2:2 Old fills", "-2:2"); return 1;');
    check("…and layers the script removed", [gone.type, gone.notice], ["result", undefined]);

    // 500 layers at most: the new ones first, then those it repainted
    const past = (fresh) => {
      odd();
      const specs = Array.from({ length: fresh }, (_, i) => `"+9${fresh}:${i} Sq"`).join(", ");
      return exec(env, `figma.edit(${specs}, "~1:1 Tile fills"); return 1;`);
    };
    check("the 500th layer is looked at, the 501st is not",
      [/\(1:1\) is at 12%/.test((await past(499)).notice || ""), (await past(500)).notice], [true, undefined]);

    // one notice, with the others: here, variables Figma did not list in time
    odd();
    env.hangVariableList();
    const both = await exec(env, paintIt + "figma.variables.setValueForMode; return 1;", { timeout: 1 });
    check("the notice joins another, once",
      [/so the variables it changed are not named; the fill of "Tile" \(1:1\) is at 12% on Tok\/1/.test(both.notice || ""),
       (both.notice.match(/is at 12%/g) || []).length], [true, 1]);
  }
  {
    const env = load();
    env.figma.variables.getVariableByIdAsync = () => new Promise(() => {});
    env.nodes.set("1:1", { id: "1:1", name: "Tile", type: "FRAME", strokes: [], fillStyleId: "", fills: [
      { type: "SOLID", opacity: 0.12, boundVariables: { color: { id: "VariableID:9:9" } } }] });
    const running = exec(env, 'figma.edit("~1:1 Tile fills"); return 1;');
    await sleep(200);  // Figma has reported the script, the look waits for the variable
    const open = env.api.RUNS.size;
    env.userEdit("~2:1 Other x");
    await running;
    await sleep(50);
    check("the run is closed before the look: the designer's edit meanwhile is not the script's",
      [open, env.api.OUTSIDE.local, env.api.HISTORY[0].own], [0, 1, 1]);
    const t0 = Date.now();
    const near = await exec(env, 'await new Promise((r) => setTimeout(r, 1700)); figma.edit("~1:1 Tile fills"); return 1;',
      { timeout: 2 });
    check("the look never goes past the script's time", [near.type, Date.now() - t0 < 2200], ["result", true]);
  }

  await sleep(50);
  console.log(failed ? `\n${failed} FAILED` : "\nall exec checks passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
