// An import by key that Figma never answers: the short limit for the next one of
// its kind, and the helpers that fall back to what the open page already uses.
// plugin/code.js on a stub of Figma, with its limits made small.
//
//     node tests/imports.test.js
const fs = require("fs");
const path = require("path");
const root = path.join(__dirname, "..", "plugin");
const src = fs.readFileSync(path.join(root, "code.js"), "utf8");
const html = fs.readFileSync(path.join(root, "ui.html"), "utf8");

const LIMIT = 400, SHORT = 60;  // ms, for the plugin's 20 s and 3 s

function withLimits(more) {
  let out = src;
  const limits = Object.assign({ IMPORT_LIMIT_MS: LIMIT, IMPORT_SHORT_MS: SHORT }, more);
  for (const [name, value] of Object.entries(limits)) {
    const re = new RegExp("const " + name + " = \\d+;");
    if (!re.test(out)) throw new Error("no const " + name + " in code.js");
    out = out.replace(re, "const " + name + " = " + value + ";");
  }
  return out;
}

const never = () => new Promise(() => {});
const component = (key, name, parent) => ({ type: "COMPONENT", key, name, remote: true, parent: parent || null,
  createInstance: () => ({ type: "INSTANCE", name }) });
const instance = (main, children, counter) => ({ type: "INSTANCE", name: "inst", children: children || [],
  getMainComponentAsync: async () => { if (counter) counter.looks++; return main; } });

// `how[kind]` says how the next imports of a kind answer: "hang" (the default), "ok", "late" (after
// the limit, as a hung one does once Figma wakes), "no" (refused, with a plain string, as Figma does).
function load(page, more) {
  const posted = [];
  const how = {};
  const calls = {};
  const counter = { looks: 0 };
  const answer = (kind, value) => () => {
    if (Array.isArray(how[kind]) && how[kind][0] === "held") { how[kind].shift(); return figma.held(value); }
    calls[kind] = (calls[kind] || 0) + 1;
    const next = Array.isArray(how[kind]) ? how[kind].shift() || "hang" : how[kind] || "hang";
    if (next === "ok") return Promise.resolve(value);
    if (next === "no") return Promise.reject("Could not find a published component with the key k");
    if (next === "late") return new Promise((r) => setTimeout(() => r(value), LIMIT + 100));
    return never();
  };
  const variables = new Map();
  const figma = {
    root: { name: "Draft", children: [{ id: "0:1" }] }, fileKey: "KEY",
    showUI() {}, on() {}, off() {}, commitUndo() {},
    ui: { onmessage: null, postMessage(m) { posted.push(m); } },
    currentPage: { id: "0:1", selection: [], children: page || [] },
    importComponentByKeyAsync: answer("component", component("x", "Lib")),
    importComponentSetByKeyAsync: answer("set", { name: "Set" }),
    importStyleByKeyAsync: answer("style", { name: "Style" }),
    teamLibrary: { getAvailableLibraryVariableCollectionsAsync: never },
    variables: {
      getVariableByIdAsync: async (id) => variables.get(id) || null,
      importVariableByKeyAsync: answer("variable", { name: "Imported" }),
      setBoundVariableForPaint: (paint, field, v) => Object.assign({}, paint, { bound: v.id }),
    },
  };
  // "held": answers only when the script calls figma.wake(), for the oldest such call.
  const held = [];
  figma.wake = () => held.shift()();
  figma.held = (value) => new Promise((r) => held.push(() => r(value)));
  new Function("figma", "__html__", withLimits(more))(figma, html);
  let seq = 0;
  async function exec(code, opts) {
    const id = "e" + (++seq);
    await figma.ui.onmessage(Object.assign({ id, type: "exec", quick: true, timeout: 10, code }, opts));
    const reply = posted.find((m) => m.id === id && (m.type === "result" || m.type === "error"));
    const logs = [].concat(...posted.filter((m) => m.id === id && m.type === "log").map((m) => m.lines));
    const value = typeof reply.valueJson === "string" ? JSON.parse(reply.valueJson) : reply.value;
    return Object.assign({}, reply, { value, logs });
  }
  return { exec, how, calls, variables, counter };
}

let failed = 0;
function check(label, actual, expected) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected);
  const ok = a === e;
  if (!ok) failed++;
  console.log(`${ok ? "  ok  " : " FAIL "} ${label}${ok ? "" : `\n         got ${a}\n         want ${e}`}`);
}

// Runs the calls one after another and tells how long each waited, by its error's text.
const IN_TURN = (calls) => `const out = [];
for (const call of [${calls.join(", ")}]) {
  try { await call(); out.push("answered"); }
  catch (e) { const text = String((e && e.message) || e); const m = /did not answer in ([\\d.]+ s)/.exec(text);
    out.push(m ? m[1] + (text.indexOf("cut short") > 0 ? " short" : "") : text); }
}
return out;`;
const comp = '() => figma.importComponentByKeyAsync("k")';
const set = '() => figma.importComponentSetByKeyAsync("k")';
const style = '() => figma.importStyleByKeyAsync("k")';
const vari = '() => figma.variables.importVariableByKeyAsync("k")';
const lib = "() => figma.teamLibrary.getAvailableLibraryVariableCollectionsAsync()";

process.exitCode = 1;  // a check that hangs must not pass: only the end sets 0
(async () => {
  // ─── the short limit after a hang ────────────────────────────────────────
  {
    const env = load();
    const each = await env.exec(IN_TURN([comp, set, comp, style, style, vari, vari, lib, lib]));
    check("the first hang of a kind waits the whole limit, the next ones of it the short one " +
      "(a component and a component set are one kind)", each.value,
      ["0.4 s", "0.1 s short", "0.1 s short", "0.4 s", "0.1 s short", "0.4 s", "0.1 s short", "0.4 s", "0.1 s short"]);
    const next = await env.exec(IN_TURN([comp]));
    check("the next script starts with the whole limit again", next.value, ["0.4 s"]);

    env.how.component = ["hang", "ok", "hang", "no", "hang"];
    const reset = await env.exec(IN_TURN([comp, comp, comp, comp, comp]));
    check("an answer of the kind, a refusal too, brings the whole limit back", reset.value,
      ["0.4 s", "answered", "0.4 s", "Could not find a published component with the key k", "0.4 s"]);
    env.how.component = ["late"];
    const woke = await env.exec(`const waits = [];
for (let i = 0; i < 2; i++) {
  try { await figma.importComponentByKeyAsync("k"); } catch (e) { waits.push(/in ([\\d.]+ s)/.exec(e.message)[1]); }
  if (!i) await new Promise((r) => setTimeout(r, 300));
}
return waits;`);
    check("an import that comes through after its limit counts as an answer too", woke.value, ["0.4 s", "0.4 s"]);
    env.how.component = [];
    env.how.style = ["ok"];
    const other = await env.exec(IN_TURN([comp, style, comp]));
    check("…and an answer of another kind doesn't", other.value, ["0.4 s", "answered", "0.1 s short"]);

    const given = await env.exec(IN_TURN([comp, comp, style]), { importTimeout: 0.2 });
    check("a limit the caller gave holds for every call", given.value, ["0.2 s", "0.2 s", "0.2 s"]);

    const together = await env.exec(`const waits = await Promise.all([1, 2, 3].map(async () => {
  try { await figma.importComponentByKeyAsync("k"); } catch (e) { return /in ([\\d.]+ s)/.exec(e.message)[1]; }
}));
try { await figma.importComponentByKeyAsync("k"); } catch (e) { waits.push(/in ([\\d.]+ s)/.exec(e.message)[1]); }
return waits;`);
    check("imports started together keep the limit they started with; the one after them is short",
      together.value, ["0.4 s", "0.4 s", "0.4 s", "0.1 s"]);
  }

  // ─── a call that answers after all: slow, not hung ───────────────────────
  {
    const env = load();
    const WOKE = "figma.wake(); await new Promise((r) => setTimeout(r, 10));";
    const turns = (after) => `const out = [];
const one = async (kind) => {
  try { await figma["import" + kind + "ByKeyAsync"]("k"); out.push("answered"); }
  catch (e) { out.push(/in ([\\d.]+ s)/.exec(e.message)[1]); }
};
${after}
return out;`;
    env.how.component = ["hang", "held"];
    env.how.style = ["hang"];
    const short = await env.exec(turns(`await one("Component"); await one("Component");  // the second is cut short
${WOKE}                                                     // and answers after all
await one("Component"); await one("Component"); await one("Component");
await one("Style"); await one("Style");`));
    check("a call cut short that answers after all: nothing of its kind is cut short again, other kinds still are",
      short.value, ["0.4 s", "0.1 s", "0.4 s", "0.4 s", "0.4 s", "0.4 s", "0.1 s"]);

    env.how.component = ["held"];
    const long = await env.exec(turns(`await one("Component");  // hits the whole limit
${WOKE}
await one("Component"); await one("Component");`));
    check("…and so after one that hit the whole limit", long.value, ["0.4 s", "0.4 s", "0.4 s"]);
    const next = await env.exec(IN_TURN([comp, comp]));
    check("…in that script only", next.value, ["0.4 s", "0.1 s short"]);
    const [limit, after] = ["IMPORT_LIMIT_MS", "IMPORT_SHORT_MS"]
      .map((name) => Number(new RegExp("const " + name + " = (\\d+);").exec(src)[1]));
    check("the short limit is 4 s: nine hung imports fit the default --timeout of 60 s",
      [after, limit + 8 * after < 60000], [4000, true]);
  }

  // ─── h.importComp and figaro icomp: the component the page uses ──────────
  {
    const icon = component("ICON", "Size=M", { type: "COMPONENT_SET", name: "Icon" });
    const own = component("OWN", "Local");
    own.remote = false;
    const card = component("CARD", "Card");
    const page = [{ type: "FRAME", children: [instance(card, [instance(icon)])] }, own];
    const env = load(page);
    const got = await env.exec('const c = await h.importComp("ICON"); return [c.name, c.createInstance().type];');
    check("a hung import gives the component an instance on the page has, nested ones too", got.value,
      ["Size=M", "INSTANCE"]);
    check("…with one warning that says what it is", got.logs,
      ["⚠ Figma did not answer the import of component \"Icon / Size=M\" by key: this is the copy the file " +
        "already has (used on the open page), which may be older than the library's"]);
    const local = await env.exec('return (await h.importComp("OWN")).name;');
    check("a component that is on the page itself serves too", local.value, "Local");
    const plain = await env.exec('return await figma.importComponentByKeyAsync("CARD");');
    check("a plain figma.import keeps throwing", [plain.type, /did not answer in 0\.4 s/.test(plain.text)],
      ["error", true]);
    const none = await env.exec('return await h.importComp("NOPE");');
    check("none on the page: the import's own error", [none.type, none.text],
      ["error", "figma.importComponentByKeyAsync() did not answer in 0.4 s, the limit for library requests (--import-timeout)"]);

    env.calls.component = 0;
    const again = await env.exec('const a = await h.importComp("CARD"); const b = await h.importComp("CARD"); return a === b;');
    check("a key that got a copy gets it again without another import, and one warning",
      [again.value, env.calls.component, again.logs.length], [true, 1, 1]);
    const together = await env.exec('const [a, b] = await Promise.all([h.importComp("CARD"), h.importComp("CARD")]); return a === b;');
    check("…and so do two asked for together", [together.value, together.logs.length], [true, 1]);

    env.counter.looks = 0;
    env.how.component = ["no"];
    const refused = await env.exec('return await h.importComp("CARD");');
    check("a key Figma refuses is not looked for on the page", [refused.type, refused.text],
      ["error", "Could not find a published component with the key k"]);
    env.how.component = ["ok"];
    const fine = await env.exec('return (await h.importComp("CARD")).name;');
    check("an import that answers is used as it is", [fine.value, fine.logs], ["Lib", []]);
  }

  // ─── variables: h.var_, h.importVar, h.bF, h.bS, h.bN ────────────────────
  {
    const bound = [];
    const box = { type: "RECTANGLE", boundVariables: { fills: [{ type: "VARIABLE_ALIAS", id: "VariableID:K/1:2" }] } };
    const env = load([{ type: "FRAME", children: [box] }]);
    env.variables.set("VariableID:K/1:2", { id: "VariableID:K/1:2", key: "K", name: "color/brand" });
    env.counter.bound = bound;
    for (const call of ['h.var_("K")', 'h.importVar("K")']) {
      const got = await env.exec("return (await " + call + ").name;");
      check(call + " gives the variable a layer on the page is bound to", [got.value, got.logs.length],
        ["color/brand", 1]);
    }
    const binds = await env.exec(`const node = { name: "Box", fills: [{ type: "SOLID" }], strokes: [{ type: "SOLID" }],
  setBoundVariable(prop, v) { this[prop] = v.id; } };
await h.bF(node, 0, "K"); await h.bS(node, 0, "K"); await h.bN(node, "itemSpacing", "K");
return [node.fills[0].bound, node.strokes[0].bound, node.itemSpacing];`);
    check("h.bF, h.bS and h.bN bind it", [binds.value, binds.logs.length],
      [["VariableID:K/1:2", "VariableID:K/1:2", "VariableID:K/1:2"], 1]);
    const none = await env.exec('return await h.var_("OTHER");');
    check("a key no layer uses: the import's error, as before",
      [none.type, /^figma\.variables\.importVariableByKeyAsync\(\) did not answer in 0\.4 s/.test(none.text)],
      ["error", true]);
  }

  // ─── one look a script ──────────────────────────────────────────────────
  {
    const card = component("CARD", "Card");
    const counter = { looks: 0 };
    const env = load([instance(card, [], counter), instance(component("ICON", "Icon"), [], counter)]);
    const each = `let failed = 0;
for (const key of ["A", "B", "C"]) { try { await h.importComp(key); } catch (e) { failed++; } }
return [failed, (await h.importComp("ICON")).name, (await h.importComp("CARD")).name];`;
    const got = await env.exec(each, { importTimeout: 0.05 });
    check("the page is walked once a script: keys that aren't there don't walk it again, and it keeps " +
      "what it found by key", [got.value, counter.looks], [[3, "Icon", "Card"], 2]);
    await env.exec('return (await h.importComp("CARD")).name;', { importTimeout: 0.05 });
    check("…and the next script looks anew", counter.looks, 4);

    let asked = 0;
    const stuck = { type: "INSTANCE", children: [], getMainComponentAsync: () => { asked++; return never(); } };
    const slow = load([instance(card), stuck], { COPY_MS: 100 });
    const cut = await slow.exec(`const out = [];
for (const key of ["A", "B", "CARD"]) {
  try { out.push((await h.importComp(key)).name); } catch (e) { out.push("none"); }
}
return out;`, { importTimeout: 0.05 });
    check("a look that ran out of time isn't repeated, and what it found by then serves",
      [cut.value, asked], [["none", "none", "Card"], 1]);
  }

  // ─── the look is bounded ─────────────────────────────────────────────────
  {
    const card = component("CARD", "Card");
    const counter = { looks: 0 };
    const env = load([instance(card, [], counter)]);
    const late = await env.exec('return await h.importComp("CARD");', { timeout: 0.2 });
    check("the script's deadline comes first: its own error, and no look",
      [/did not answer before --timeout ran out/.test(late.text), counter.looks], [true, 0]);
    const tight = await env.exec('return await h.importComp("CARD");', { timeout: 0.7 });  // 0.3 s left, under the margin
    check("too little time left after the import: the import's error, and no look",
      [/did not answer in 0\.4 s/.test(tight.text), counter.looks], [true, 0]);

    const stuck = { type: "INSTANCE", children: [], getMainComponentAsync: never };
    const short = load([stuck, instance(card)], { COPY_MS: 100 });
    const t0 = Date.now();
    const out = await short.exec('return await h.importComp("CARD");');
    check("a look that takes too long ends, with the import's error, well before the deadline",
      [/did not answer in 0\.4 s/.test(out.text), out.logs, Date.now() - t0 < 5000], [true, [], true]);

    const many = [{ type: "FRAME", children: [] }, { type: "FRAME", children: [] }, { type: "FRAME", children: [instance(card)] }];
    const deep = load(many, { COPY_LAYERS: 3 });
    const cut = await deep.exec('return await h.importComp("CARD");');
    check("a page past the layer limit isn't walked to its end", cut.type, "error");
    const whole = load(many, { COPY_LAYERS: 4 });
    const found = await whole.exec('return (await h.importComp("CARD")).name;');
    check("…and within it is", found.value, "Card");

    const bad = { type: "INSTANCE", children: [], getMainComponentAsync: () => Promise.reject(new Error("gone")) };
    const past = load([bad, instance(card)]);
    const on = await past.exec('return (await h.importComp("CARD")).name;');
    check("a layer that can't be read is passed over", on.value, "Card");
  }

  console.log(failed ? `\n${failed} FAILED` : "\nall passed");
  process.exitCode = failed ? 1 : 0;
})();
