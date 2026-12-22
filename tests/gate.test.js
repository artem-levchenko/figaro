// A layer's method that never answers (plugin/code.js, markCalls, methodCalls
// and makeGate's hold): a call of one of METHODS ends at the script's deadline
// or on the bridge's abort, wherever the script makes it — directly, through ?.,
// over a line break, in a loop, in Promise.all, in a --lib file, in a helper —
// and the next script runs at once. From that moment what waits for the call
// stops there: no catch or finally round it runs. In a quick run, a built-in
// reader, the call fails instead, as figma's do. A script's own …Async
// functions work as they did. What the rewriting can't see keeps the file.
//
//     node tests/gate.test.js
const fs = require("fs");
const path = require("path");
const v8 = require("v8");
const vm = require("vm");
const src = fs.readFileSync(path.join(__dirname, "..", "plugin", "code.js"), "utf8");

v8.setFlagsFromString("--expose-gc");
const gc = vm.runInNewContext("gc");

// As in Figma: a layer is frozen, its methods sit on a prototype per type, can't
// be replaced, and that prototype's own prototype is Object.prototype.
function typeOf(methods) {
  const proto = {};
  for (const name of Object.keys(methods)) {
    Object.defineProperty(proto, name, { value: methods[name], writable: false, configurable: false });
  }
  return proto;
}
const never = () => new Promise(() => {});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const wake = [];  // answers to a call Figma gives late
let asked = 0;    // calls of getRelatedLinksAsync that reached Figma
const FRAME = typeOf({
  getDevResourcesAsync: never,
  getCSSAsync: never,
  getMainComponentAsync: never,
  exportAsync: never,
  setFillStyleIdAsync: never,
  getInstancesAsync() { return Promise.resolve({ self: this.id, args: Array.from(arguments) }); },
  getStyleConsumersAsync() { return sleep(30).then(() => "slow"); },
  setTextStyleIdAsync() { return Promise.reject(new Error("Figma says no")); },
  setVectorNetworkAsync(x) { return "plain " + x; },
  setStrokesAsync() { throw new Error("thrown at once"); },
  getAuthorAsync() { return new Promise((r) => wake.push(r)); },
  getRelatedLinksAsync() { asked++; return Promise.resolve([]); },
});
const STYLE = typeOf({ getPublishStatusAsync: never });
const VARIABLE = typeOf({ valuesByModeForCollectionAsync: never });
const frame = (id, type) => Object.freeze(Object.assign(Object.create(FRAME),
  { id, name: "Layer " + id, type: type || "FRAME", parent: { type: "PAGE" }, width: 10, height: 10, visible: true }));

function load() {
  const posted = [];
  const nodes = new Map([["1:1", frame("1:1")], ["1:2", frame("1:2", "INSTANCE")]]);
  const style = Object.freeze(Object.assign(Object.create(STYLE), { id: "S:1", name: "Red" }));
  const variable = Object.freeze(Object.assign(Object.create(VARIABLE), { id: "V:1", name: "gap" }));
  const figma = {
    root: { name: "Draft", children: [] },
    fileKey: "KEY",
    showUI() {},
    ui: { onmessage: null, postMessage(m) { posted.push(m); } },
    currentPage: { selection: [] },
    skipInvisibleInstanceChildren: false,
    on() {},
    off() {},
    commitUndo() {},
    getNodeById(id) { return nodes.get(String(id)) || null; },
    getNodeByIdAsync(id) { return Promise.resolve(nodes.get(String(id)) || null); },
    getStyleByIdAsync() { return Promise.resolve(style); },
    importComponentByKeyAsync: never,
    importStyleByKeyAsync() { return sleep(20).then(() => style); },
    variables: {
      getVariableByIdAsync(id) { return id === "V:1" ? Promise.resolve(variable) : never(); },
      getLocalVariablesAsync() { return Promise.resolve([]); },
    },
    seen: [],  // what a script's code got to after a call
    see(x) { figma.seen.push(x); },
    spin(ms) { const end = Date.now() + ms; while (Date.now() < end); },  // keeps every timer waiting
  };
  const api = new Function("figma", "__html__", src +
    "\nreturn { guardLoops, codeMask, MARK };")(figma, "");
  return { figma, posted, api, nodes };
}

let seq = 0;
function start(env, code, opts) {
  const id = "g" + (++seq);
  const done = env.figma.ui.onmessage(Object.assign({ type: "exec", id, code, timeout: 10, quick: false }, opts))
    .then(() => {
      const reply = env.posted.find((m) => m.id === id && (m.type === "result" || m.type === "error"));
      const value = typeof reply.valueJson === "string" ? JSON.parse(reply.valueJson) : reply.value;
      return Object.assign({}, reply, { value });
    });
  return { id, done };
}
const exec = (env, code, opts) => start(env, code, opts).done;
// The reply within `ms`, or "still running".
const within = (promise, ms) => Promise.race([promise, sleep(ms).then(() => "still running")]);

let failed = 0;
function check(label, actual, expected) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected);
  const ok = a === e;
  if (!ok) failed++;
  console.log(`${ok ? "  ok  " : " FAIL "} ${label}${ok ? "" : `\n         got ${a}\n         want ${e}`}`);
}

const hung = (name) => "aborted: " + name + "() did not answer before --timeout ran out — the script was stopped";
const N = "const n = await figma.getNodeByIdAsync('1:1');\n";

process.exitCode = 1;  // a check that hangs must not pass: only the end sets 0
(async () => {
  const env = load();
  const { guardLoops, MARK } = env.api;
  const clean = (r) => !JSON.stringify(r).includes(MARK);
  const seen = env.figma.seen;

  // ─── a method that never answers ────────────────────────────────────────
  {
    const t0 = Date.now();
    const r = await within(exec(env, N + "const list = await n.getDevResourcesAsync();\nreturn list;", { timeout: 0.2 }), 1500);
    const ms = Date.now() - t0;
    check("a layer's method that never answers fails at the deadline, naming it and the script's line",
      [r.type, r.text, r.line, r.source],
      ["error", hung("getDevResourcesAsync"), 2, "const list = await n.getDevResourcesAsync();"]);
    check("…at the deadline, not after", ms >= 199 && ms < 450, true);
    check("…with the script's frame alone in its stack, and no mark in the reply",
      [r.stack.split("\n").filter((l) => /^\s*at\s/.test(l)).map((l) => /script:2:\d+/.test(l)), clean(r)], [[true], true]);
    const next = await within(exec(env, "return 1 + 1;"), 500);
    check("…and the next script runs at once", [next.type, next.value], ["result", 2]);
  }
  for (const [label, code, line, name] of [
    ["?. before the name", N + "await n?.getDevResourcesAsync();", 2],
    ["?.( after it", N + "await n.getDevResourcesAsync?.();", 2],
    ["?. with a break", N + "await n\n  ?.getDevResourcesAsync();", 3],
    ["a line break before the dot", N + "await n\n  .getDevResourcesAsync();", 3],
    ["a line break before the bracket", N + "await n.getDevResourcesAsync\n();", 2],
    ["a comment between", N + "await n. /* why */ getDevResourcesAsync /* now */ ();", 2],
    ["a then() chain", N + "await n.getDevResourcesAsync().then((x) => x);", 2],
    ["a loop", N + "for (const x of [n, n]) {\n  await x.getDevResourcesAsync();\n}", 3],
    ["a while loop around it", N + "let i = 0;\nwhile (i < 3) {\n  await n.getDevResourcesAsync();\n  i++;\n}", 4],
    ["Promise.all", N + "await Promise.all([n, n].map((x) => x.getDevResourcesAsync()));", 2],
    ["a ${} in a template", N + "return `css: ${await n.getCSSAsync()}`;", 2, "getCSSAsync"],
    ["a call as a while's test", N + "while (await n.getDevResourcesAsync()) {}", 2],
    ["a style's method", "const s = await figma.getStyleByIdAsync('S:1');\nawait s.getPublishStatusAsync();", 2, "getPublishStatusAsync"],
    ["a variable's method", "const v = await figma.variables.getVariableByIdAsync('V:1');\nawait v.valuesByModeForCollectionAsync();",
      2, "valuesByModeForCollectionAsync"],
    ["a setter method", N + "await n.setFillStyleIdAsync('S:1');", 2, "setFillStyleIdAsync"],
  ]) {
    const r = await within(exec(env, code, { timeout: 0.15 }), 1200);
    check(label + ": ends at the deadline, on its line",
      [r.type, r.text, r.line], ["error", hung(name || "getDevResourcesAsync"), line]);
  }
  {
    const r = await within(exec(env, "return lib.links(await figma.getNodeByIdAsync('1:1'));", {
      timeout: 0.15,
      libs: [{ hash: "g1", name: "links.js", code: "async function links(n) {\n  return await n.getDevResourcesAsync();\n}" }],
    }), 1200);
    check("in a --lib function: the file and its line",
      [r.text, r.lib && r.lib.name, r.lib && r.lib.line, r.lib && r.lib.source],
      [hung("getDevResourcesAsync"), "links.js", 2, "return await n.getDevResourcesAsync();"]);
    const again = await within(exec(env, "return lib.links(await figma.getNodeByIdAsync('1:1'));",
      { timeout: 0.15, libs: [{ hash: "g1", name: "links.js" }] }), 1200);
    check("…in the next script too: the gate is that script's", again.text, hung("getDevResourcesAsync"));
  }
  for (const [label, code, name] of [
    ["h.variantsOf", "await h.variantsOf(await figma.getNodeByIdAsync('1:2'));", "getMainComponentAsync"],
    ["h.shot", "await h.shot(await figma.getNodeByIdAsync('1:1'));", "exportAsync"],
    ["h.inspect", "await h.inspect(await figma.getNodeByIdAsync('1:2'));", "getMainComponentAsync"],
  ]) {
    const r = await within(exec(env, code, { timeout: 0.2, quick: false }), 1200);
    check("in a helper (" + label + "): the call ends at the deadline", [r.type, r.text], ["error", hung(name)]);
  }

  // ─── from the deadline on the script stands still ───────────────────────
  // 20 instances that all have a main component: only an orphan is to be removed.
  let removed = 0;
  const INSTANCE = typeOf({ getMainComponentAsync: () => sleep(20).then(() => ({ name: "Main" })) });
  for (let i = 0; i < 20; i++) {
    env.nodes.set("3:" + i, Object.freeze(Object.assign(Object.create(INSTANCE),
      { id: "3:" + i, name: "Card", type: "INSTANCE", parent: { type: "PAGE" }, remove() { removed++; } })));
  }
  const cleanup = "const list = [];\nfor (let i = 0; i < 20; i++) list.push(await figma.getNodeByIdAsync('3:' + i));\n" +
    "for (const n of list) {\n  let main = null;\n  try { main = await n.getMainComponentAsync(); } catch (e) {}\n" +
    "  if (!main) n.remove();\n}";
  for (const how of ["--timeout", "Stop"]) {
    removed = 0;
    const run = start(env, cleanup, { quick: false, timeout: how === "Stop" ? 10 : 0.1 });
    if (how === "Stop") {
      await sleep(70);
      await env.figma.ui.onmessage({ type: "abort", id: run.id });
    }
    const r = await within(run.done, 800);
    await sleep(60);
    check("after " + how + " a catch round a layer's method runs no write after it",
      [r.type, r.line, removed], ["error", 5, 0]);
  }
  for (const [label, code] of [
    ["catch and finally", "try {\n  await n.getDevResourcesAsync();\n} catch (e) { figma.see('catch'); } finally { figma.see('finally'); }\n" +
      "figma.see('after');"],
    ["then, catch and finally of the promise", "n.getDevResourcesAsync().then(() => figma.see('then'), () => figma.see('rejected'))\n" +
      "  .catch(() => figma.see('catch')).finally(() => figma.see('finally'));\nawait new Promise(() => {});"],
  ]) {
    seen.length = 0;
    // (long enough for the run to get to the call on a busy machine)
    const r = await within(exec(env, N + code, { timeout: 0.3, quick: false }), 1200);
    await sleep(40);
    check("…no " + label + " runs", [r.type, r.text, seen], ["error", hung("getDevResourcesAsync"), []]);
  }
  {
    wake.length = 0;
    seen.length = 0;
    const r = await within(exec(env, N + "try {\n  await n.getAuthorAsync();\n  figma.see('answered');\n" +
      "} catch (e) { figma.see('catch'); }", { timeout: 0.3, quick: false }), 1200);
    wake[0]({ name: "late" });
    await sleep(30);
    check("a late answer is dropped", [r.text, seen], [hung("getAuthorAsync"), []]);
  }
  {
    seen.length = 0;
    const r = await within(exec(env, N + "const p = n.getStyleConsumersAsync();\nfigma.spin(200);\n" +
      "try { await p; figma.see('answered'); } catch (e) { figma.see('catch'); }", { timeout: 0.1 }), 800);
    check("…one that comes after the deadline but before its timer, too",
      [r.type, /^aborted: .*getStyleConsumersAsync\(\)/.test(r.text), seen], ["error", true, []]);
    asked = 0;
    seen.length = 0;
    const called = await within(exec(env, N + "figma.spin(200);\ntry {\n  await n.getRelatedLinksAsync();\n" +
      "} catch (e) {}\nfigma.see('after');", { timeout: 0.1 }), 800);
    check("a method called once the time is up is not called, and the script stands at it",
      [called.type, called.line, asked, seen], ["error", 4, 0, []]);
    check("…and the reply says so", String(called.text).split(";")[0],
      "aborted: --timeout ran out before getRelatedLinksAsync() could be called — the script was stopped");
  }
  {
    const r = await within(exec(env, N + "figma.skipInvisibleInstanceChildren = true;\ntry {\n" +
      "  await n.getDevResourcesAsync();\n} finally { figma.skipInvisibleInstanceChildren = false; }", { timeout: 0.1 }), 800);
    check("a script stopped like that leaves skipInvisibleInstanceChildren as it found it",
      [r.type, env.figma.skipInvisibleInstanceChildren], ["error", false]);
  }
  {
    // a call it didn't await ended its run: what of the script still runs is refused
    seen.length = 0;
    asked = 0;
    const r = await within(exec(env, N + "n.getDevResourcesAsync();\nawait new Promise((r) => setTimeout(r, 250));\n" +
      "try { h.ck(); figma.see('ck passed'); } catch (e) { figma.see('ck'); }\n" +
      "try { await figma.getNodeByIdAsync('1:1'); figma.see('called'); } catch (e) { figma.see('call'); }\n" +
      "await n.getRelatedLinksAsync();\nfigma.see('method');", { timeout: 0.1 }), 800);
    await sleep(300);
    check("…and what of it wakes later is refused: h.ck, figma's calls, layers'",
      [r.type, seen, asked], ["error", ["ck", "call"], 0]);
  }
  {
    const r = await within(exec(env, "try {\n  await figma.importComponentByKeyAsync('k');\n} catch (e) { return 'went on'; }",
      { timeout: 0.1 }), 800);
    check("figma's own calls still fail where a script can catch them", [r.type, r.value], ["result", "went on"]);
  }

  // ─── a quick run: the CLI's built-in readers ────────────────────────────
  {
    // Its call fails at the deadline as figma's do, and its catch runs: the shape of the script
    // that reads for `snap`, `diff` and `done`, which keeps what it has read.
    const reader = N + "const got = [];\nfor (const x of [1, 2, 3]) {\n  try {\n" +
      "    got.push(x < 3 ? await n.getInstancesAsync().then(() => x + ' read') : await n.getMainComponentAsync());\n" +
      "  } catch (e) { got.push(x + ' late'); }\n}\nreturn got;";
    const r = await within(exec(env, reader, { timeout: 0.15, quick: true }), 1200);
    check("in a quick run the call fails where the reader's catch gets it, and what it read stays",
      [r.type, r.value], ["result", ["1 read", "2 read", "3 late"]]);
    // h.ck() in that catch must find the time up, however early the gate's timer fires
    let went = 0;
    for (let k = 0; k < 20; k++) {
      const each = await within(exec(env, N + "try {\n  await n.getDevResourcesAsync();\n} catch (e) { h.ck(); return 'went on'; }",
        { timeout: 0.03, quick: true }), 1200);
      if (each.type !== "error") went++;
    }
    check("…and h.ck() in the catch finds the time up, every time", went, 0);
    const inspected = await within(exec(env, "return await h.inspect(await figma.getNodeByIdAsync('1:2'));",
      { timeout: 0.15, quick: true }), 1200);
    check("h.inspect doesn't pass off a component it couldn't read as none",
      [inspected.type, inspected.text], ["error", hung("getMainComponentAsync")]);
    const audited = await within(exec(env, "return await h.audit(await figma.getNodeByIdAsync('1:2'));",
      { timeout: 0.15, quick: true }), 1200);
    check("…nor does h.audit (the Reviewer's check) answer as if it had looked", [audited.type, /^aborted: /.test(audited.text)],
      ["error", true]);
  }

  // ─── the bridge gives up ────────────────────────────────────────────────
  {
    const run = start(env, N + "await n.getDevResourcesAsync();");
    await sleep(60);
    await env.figma.ui.onmessage({ type: "abort", id: run.id });
    const r = await within(run.done, 200);
    check("abort from the bridge (Stop) ends the call at once", [r.type, r.text, r.line],
      ["error", hung("getDevResourcesAsync"), 2]);
  }

  // ─── where the time went ────────────────────────────────────────────────
  {
    const r = await within(exec(env, N + "for (let i = 0; ; i++) await n.getStyleConsumersAsync();", { timeout: 1.3 }), 3000);
    check("the time the calls took counts under the method's name",
      /; of the 1\.\d s it ran, its calls to Figma took 1\.\d s: getStyleConsumersAsync\(\) ×\d+, 1\.\d s$/.test(r.text), true);
    const mixed = await within(exec(env, "for (let i = 0; i < 40; i++) await figma.importStyleByKeyAsync('k');\n" +
      N + "await n.getDevResourcesAsync();", { timeout: 1.5 }), 3000);
    check("…figma's own calls keep their names, counted once each",
      /figma\.importStyleByKeyAsync\(\) ×40, \d(\.\d)? s; getDevResourcesAsync\(\) ×1, /.test(mixed.text), true);
    const vars = await within(exec(env, "const v = figma.variables;\nawait v.getVariableByIdAsync('VariableID:1');",
      { timeout: 0.15 }), 1200);
    check("figma.variables kept in a variable is gated once, under its name", [vars.text, vars.line],
      [hung("figma.variables.getVariableByIdAsync"), 2]);
    const imp = await within(exec(env, "await figma.importComponentByKeyAsync('k');", { importTimeout: 0.1 }), 1200);
    check("…and an import by key keeps its library limit",
      /^figma\.importComponentByKeyAsync\(\) did not answer in 0\.1 s/.test(imp.text), true);
  }

  // ─── nothing is kept for a call that answered ───────────────────────────
  {
    env.figma.heap = () => { gc(); return process.memoryUsage().heapUsed; };
    const r = await within(exec(env, N + "const before = figma.heap();\n" +
      "for (let i = 0; i < 20000; i++) await n.getInstancesAsync();\nreturn figma.heap() - before;", { timeout: 60 }), 30000);
    check("20000 answered calls of a layer's method hold under 5 MB", r.value < 5 * 1048576, true);
  }

  // ─── a method that answers ──────────────────────────────────────────────
  {
    const r = await exec(env, N + "const a = await n.getInstancesAsync('x', 2);\nconst b = await n?.getInstancesAsync?.();\n" +
      "const c = n.setVectorNetworkAsync(3);\nconst d = await n.getStyleConsumersAsync();\nlet e;\n" +
      "try { await n.setTextStyleIdAsync(); } catch (x) { e = x.message; }\n" +
      "let f;\ntry { n.setStrokesAsync(); } catch (x) { f = x.message; }\nconst g = await n.getInstancesAsync(...[1, , 3]);\n" +
      "return [a, b, c, d, e, f, g.args.length, n.nope?.getInstancesAsync(), n.getPublishStatusAsync?.()];");
    check("its value, a sync value, a sync throw and a rejection come through, with `this` and the arguments",
      r.value, [{ self: "1:1", args: ["x", 2] }, { self: "1:1", args: [] }, "plain 3", "slow", "Figma says no",
        "thrown at once", 3, null, null]);
  }
  {
    // a Figma method put into an object of the script's own passes there, and stays gated on its layer
    const own = await within(exec(env, N + "const api = { getCSSAsync: n.getCSSAsync };\napi.getCSSAsync();\nreturn 1;",
      { timeout: 0.2 }), 800);
    const then = await within(exec(env, N + "await n.getCSSAsync();", { timeout: 0.15 }), 800);
    check("a method once called through the script's own object is still gated on its layer",
      [own.value, then.text], [1, hung("getCSSAsync")]);
  }

  // ─── a script's own …Async ──────────────────────────────────────────────
  {
    const code = "const o = { k: 7, exportAsync(a, b) { return [this.k + a, b, arguments.length]; },\n" +
      "  setFillsAsync() { throw new Error('own'); }, async getCSSAsync() { return this.k; } };\n" +
      "let reads = 0;\nconst g = { get loadAsync() { reads++; return () => 'one'; } };\n" +
      "class A { getAuthorAsync() { return 'A ' + this.n; } }\n" +
      "class B extends A { constructor() { super(); this.n = 'b'; } getAuthorAsync() { return 'B > ' + super.getAuthorAsync(); } }\n" +
      "let fail;\ntry { o.setFillsAsync(); } catch (e) { fail = e.message; }\n" +
      "const all = [...[1].concat(o.exportAsync(1, 2))];\nfunction moreAsync() { return [4]; }\n" +
      "return [o.exportAsync(1, 2), await o.getCSSAsync(), fail, g.loadAsync(), reads, new B().getAuthorAsync(),\n" +
      "  [...moreAsync()], all.length, o.exportAsync.name, Object.keys(o), o.exportAsync === o['exportAsync']];";
    const r = await exec(env, code);
    check("a script's own functions with a method's name work as before", r.value,
      [[8, 2, 2], 7, "own", "one", 1, "B > A b", [4], 4, "exportAsync",
        ["k", "exportAsync", "setFillsAsync", "getCSSAsync"], true]);
  }
  {
    // any other …Async name is the script's own, whatever the object: no prototype, a Proxy by name
    const lib = await exec(env, "return lib.registry.runAsync();", {
      libs: [{ hash: "g2", name: "r.js", code: "const registry = Object.create(null);\nregistry.runAsync = () => 'loaded';" }],
    });
    const groups = await exec(env, "const m = /(?<k>a)/.exec('a').groups;\nm.runAsync = () => 'ran';\nreturn m.runAsync();");
    const proxy = await exec(env, "const api = new Proxy({}, { get: (t, name) => () => 'called ' + name });\n" +
      "return api.fetchAsync();");
    check("an object without a prototype and a Proxy that goes by name work as before",
      [lib.value, groups.value, proxy.value], ["loaded", "ran", "called fetchAsync"]);
  }
  for (const [label, code] of [
    ["a name that is no function", "const o = { loadAsync: 1 };\no.loadAsync();"],
    ["a name that isn't there", "const o = {};\no.loadAsync();"],
    ["no object", "let o;\no.loadAsync();"],
    ["no object, further up", "const o = {};\no.a.loadAsync();"],
    ["arguments first, then the error", "const o = {};\no.loadAsync(o.a.b);"],
  ]) {
    const r = await exec(env, code);
    let plain = null;
    try { new Function('"use strict";\n' + code)(); } catch (e) { plain = e.message; }
    check("the error of " + label + " reads as it did", [r.type, r.text, r.line, clean(r)], ["error", plain, 2, true]);
  }
  {
    // the engine's error names the property it read: none of the ways to the author may show the mark
    env.posted.length = 0;
    const r = await exec(env, "let o;\nconst out = [];\ntry { o.loadAsync(); } catch (e) {\n" +
      "  out.push(e.message, e.message.length, String(e));\n  print({ error: e.message }, [e.message], e, e.message);\n}\nreturn out;");
    let plain = null;
    try { let o; o.loadAsync(); } catch (e) { plain = e; }
    check("a caught error reads as it did: its value, its length, as text",
      r.value, [plain.message, plain.message.length, String(plain)]);
    check("…and returned or printed, in an object too, it has no mark",
      [clean(r.value), clean(env.posted.filter((m) => m.type === "log"))], [true, true]);
    const text = await exec(env, "let o;\ntry { o.loadAsync(); } catch (e) { return e.message; }");
    check("…nor returned as it is", text.value, plain.message);
    const inLib = await exec(env, "return lib.read();", {
      libs: [{ hash: "g3", name: "e.js", code: "function read() { let o; try { o.loadAsync(); } catch (e) { return e.message.length; } }" }],
    });
    check("…nor inside a --lib file", inLib.value, plain.message.length);
  }

  // ─── what isn't a call, and columns ─────────────────────────────────────
  {
    const code = 'const a = "n.getCSSAsync()";\n' + "// n.getCSSAsync()\n" + "/* n.getCSSAsync() */\n" +
      "const r = /n.getCSSAsync()/;\nconst t = `n.getCSSAsync() ${a}`;\nconst o = { getCSSAsync: 1 };\n" +
      "return [a, r.source, t, o.getCSSAsync];";
    check("names in strings, comments, regular expressions and template text are left alone",
      guardLoops(code).shifts, null);
    const r = await exec(env, code);
    check("…and the script gives what it did", r.value,
      ["n.getCSSAsync()", "n.getCSSAsync()", "n.getCSSAsync() n.getCSSAsync()", 1]);
    check("a script with no marked call keeps its catches as they are",
      guardLoops("try { a.fooAsync(); } catch (e) {}").shifts, null);
  }
  for (const [label, code] of [
    ["after a marked call on the line", "const o = { exportAsync: (x) => x };\no.exportAsync(1); o.exportAsync(2); null.boom;"],
    ["in its arguments", "const o = { exportAsync: (x) => x };\no.exportAsync(1, null.boom);"],
    ["with loops as well", "const o = { exportAsync: (x) => x };\nfor (let i = 0; i < 1; i++) while (o.exportAsync(i < 1)) { i++; null.boom; }"],
    ["in a catch on the line", "const o = { exportAsync: (x) => x };\ntry { o.exportAsync(1); throw 1; } catch (e) { null.boom; }"],
  ]) {
    const r = await exec(env, code);
    let col = null;
    try {
      await new Function('"use strict"; return (async () => {\n' + code + "\n})();")();
    } catch (e) {
      const m = /<anonymous>:(\d+):(\d+)/.exec(e.stack);
      col = m && Number(m[2]);
    }
    check("a column " + label + " is the code's own", [r.line, r.col], [2, col]);
  }
  {
    const r = await exec(env, "const o = { while(x) { return x; }, exportAsync: () => 1 };\nreturn o.while(o.exportAsync());");
    check("a script the loop guards would break still has its calls marked, and runs", [r.type, r.value], ["result", 1]);
    const held = await within(exec(env, "const o = { while(x) { return x; } };\n" + N + "await n.getDevResourcesAsync();",
      { timeout: 0.15 }), 1200);
    check("…and gated", held.text, hung("getDevResourcesAsync"));
  }

  // ─── what the rewriting can't see keeps the file ────────────────────────
  // Such a script can't be stopped where it stands: given up on, it could wake and write.
  for (const [label, code] of [
    ["a method taken into a variable", N + "const del = n.remove;\nconst f = n.getCSSAsync;\nawait f.call(n);\ndel.call(n);"],
    ["a method destructured", N + "const { getCSSAsync } = n;\nawait getCSSAsync.apply(n);"],
    ["a call by a computed name", N + "await n['getCSSAsync']();"],
  ]) {
    const r = await within(exec(env, code, { timeout: 0.1, quick: false }), 700);
    check(label + " is not given up on", r, "still running");
  }

  // ─── what it costs ──────────────────────────────────────────────────────
  {
    // (both may write, so both wait alike for Figma's report)
    const marked = N + "let s = 0;\nfor (let i = 0; i < 5000; i++) s += (await n.getInstancesAsync()).args.length;\n" +
      "if (s >= 0) return s + 5000;\nn.remove();";
    const unmarked = marked.replace("n.getInstancesAsync()", "n['getInstancesAsync']()");
    const time = async (code) => {
      let best = Infinity, value = null;
      for (let k = 0; k < 5; k++) {
        const t0 = process.hrtime.bigint();
        value = (await exec(env, code, { timeout: 60 })).value;
        best = Math.min(best, Number(process.hrtime.bigint() - t0) / 1e6);
      }
      return { best, value };
    };
    const plain = await time(unmarked), gated = await time(marked);
    console.log(`       5000 awaited calls: ${plain.best.toFixed(1)} ms past the gate, ${gated.best.toFixed(1)} ms through it (Node)`);
    check("5000 calls through the gate give the same answer", [plain.value, gated.value], [5000, 5000]);
    check("…and each costs under 100 µs more", gated.best - plain.best < 500, true);
  }

  console.log(failed ? `\n${failed} FAILED` : "\nall gate checks passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
