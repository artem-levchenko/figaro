// A layer's method that never answers (plugin/code.js, markCalls, methodCalls
// and makeGate's outlast): a call of a member named …Async ends at the script's
// deadline or on the bridge's abort, as figma.* does, wherever the script makes
// it — directly, through ?., over a line break, in a loop, in Promise.all, in a
// --lib file, in a helper — and the next script runs at once. A script's own
// …Async functions work as they did. What the rewriting can't see ends with the
// run when the script's code only reads.
//
//     node tests/gate.test.js
const fs = require("fs");
const path = require("path");
const src = fs.readFileSync(path.join(__dirname, "..", "plugin", "code.js"), "utf8");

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
const FRAME = typeOf({
  getDevResourcesAsync: never,
  getCSSAsync: never,
  getMainComponentAsync: never,
  exportAsync: never,
  setFillStyleIdAsync: never,
  getSharedAsync() { return Promise.resolve({ self: this.id, args: Array.from(arguments) }); },
  slowAsync() { return sleep(30).then(() => "slow"); },
  rejectAsync() { return Promise.reject(new Error("Figma says no")); },
  plainAsync(x) { return "plain " + x; },
  throwAsync() { throw new Error("thrown at once"); },
  lateAsync() { return new Promise((r) => wake.push(r)); },
});
const STYLE = typeOf({ getPublishStatusAsync: never });
const frame = (id, type) => Object.freeze(Object.assign(Object.create(FRAME),
  { id, name: "Layer " + id, type: type || "FRAME", parent: { type: "PAGE" }, width: 10, height: 10, visible: true }));

function load() {
  const posted = [];
  const nodes = new Map([["1:1", frame("1:1")], ["1:2", frame("1:2", "INSTANCE")]]);
  const style = Object.freeze(Object.assign(Object.create(STYLE), { id: "S:1", name: "Red" }));
  const figma = {
    root: { name: "Draft", children: [] },
    fileKey: "KEY",
    showUI() {},
    ui: { onmessage: null, postMessage(m) { posted.push(m); } },
    currentPage: { selection: [] },
    on() {},
    off() {},
    commitUndo() {},
    getNodeById(id) { return nodes.get(String(id)) || null; },
    getNodeByIdAsync(id) { return Promise.resolve(nodes.get(String(id)) || null); },
    getStyleByIdAsync() { return Promise.resolve(style); },
    importComponentByKeyAsync: never,
    importStyleByKeyAsync() { return sleep(20).then(() => style); },
    variables: {
      getVariableByIdAsync: never,
      getLocalVariablesAsync() { return Promise.resolve([]); },
    },
    clientStorage: typeOf({ getAsync: never }),
  };
  const api = new Function("figma", "__html__", src +
    "\nreturn { guardLoops, codeMask, MARK };")(figma, "");
  return { figma, posted, api, nodes };
}

let seq = 0;
function start(env, code, opts) {
  const id = "g" + (++seq);
  const done = env.figma.ui.onmessage(Object.assign({ type: "exec", id, code, timeout: 10, quick: true }, opts))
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
const GIVEN_UP = /^aborted: --timeout ran out while the script still waited for something that never answered — the script was stopped \(its code only reads, so it changes nothing if that answers later\)/;
const N = "const n = await figma.getNodeByIdAsync('1:1');\n";

process.exitCode = 1;  // a check that hangs must not pass: only the end sets 0
(async () => {
  const env = load();
  const { guardLoops, MARK } = env.api;
  const clean = (r) => !JSON.stringify(r).includes(MARK);

  // ─── a method that never answers ────────────────────────────────────────
  {
    const t0 = Date.now();
    const r = await within(exec(env, N + "const list = await n.getDevResourcesAsync();\nreturn list;", { timeout: 0.2 }), 1500);
    const ms = Date.now() - t0;
    check("a layer's method that never answers fails at the deadline, naming it and the script's line",
      [r.type, r.text, r.line, r.source],
      ["error", hung("getDevResourcesAsync"), 2, "const list = await n.getDevResourcesAsync();"]);
    check("…at the deadline, not after", ms >= 200 && ms < 450, true);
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
    ["figma.clientStorage's", "await figma.clientStorage.getAsync('k');", 1, "getAsync"],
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
    // may write by the code's reading (h.shot() and h.inspect() don't), so only the call's gate can end it
    const r = await within(exec(env, code + "\nif (false) figma.currentPage.appendChild(null);", { timeout: 0.2, quick: false }), 1200);
    check("in a helper (" + label + "): the call ends at the deadline", [r.type, r.text], ["error", hung(name)]);
  }
  {
    const r = await within(exec(env, N + "try {\n  await n.getDevResourcesAsync();\n} catch (e) { return e.message; }",
      { timeout: 0.15 }), 1200);
    check("a script that catches it goes on", [r.type, r.value], ["result", hung("getDevResourcesAsync")]);
    const two = await within(exec(env, N + "await n.slowAsync();\nawait n.slowAsync();\nawait n.getDevResourcesAsync();",
      { timeout: 0.15 }), 1200);
    check("…and after it no further method is called", two.type, "error");
    const after = await within(exec(env, N + "try {\n  await n.getDevResourcesAsync();\n} catch (e) {}\nawait n.slowAsync();",
      { timeout: 0.15 }), 1200);
    check("…once the time is up", [after.type, /^aborted: /.test(after.text), after.line],
      ["error", true, 5]);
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
    const r = await within(exec(env, N + "for (let i = 0; ; i++) await n.slowAsync();", { timeout: 1.3 }), 3000);
    check("the time the calls took counts under the method's name",
      /; of the 1\.\d s it ran, its calls to Figma took 1\.\d s: slowAsync\(\) ×\d+, 1\.\d s$/.test(r.text), true);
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

  // ─── a method that answers ──────────────────────────────────────────────
  {
    const r = await exec(env, N + "const a = await n.getSharedAsync('x', 2);\nconst b = await n?.getSharedAsync?.();\n" +
      "const c = n.plainAsync(3);\nconst d = await n.slowAsync();\nlet e;\ntry { await n.rejectAsync(); } catch (x) { e = x.message; }\n" +
      "let f;\ntry { n.throwAsync(); } catch (x) { f = x.message; }\nconst g = await n.getSharedAsync(...[1, , 3]);\n" +
      "return [a, b, c, d, e, f, g.args.length, n.nope?.getSharedAsync(), n.goneAsync?.()];");
    check("its value, a sync value, a sync throw and a rejection come through, with `this` and the arguments",
      r.value, [{ self: "1:1", args: ["x", 2] }, { self: "1:1", args: [] }, "plain 3", "slow", "Figma says no",
        "thrown at once", 3, null, null]);
  }

  // ─── a script's own …Async ──────────────────────────────────────────────
  {
    const code = "const o = { k: 7, addAsync(a, b) { return [this.k + a, b, arguments.length]; },\n" +
      "  failAsync() { throw new Error('own'); }, async laterAsync() { return this.k; } };\n" +
      "let reads = 0;\nconst g = { get oneAsync() { reads++; return () => 'one'; } };\n" +
      "class A { whoAsync() { return 'A ' + this.n; } }\n" +
      "class B extends A { constructor() { super(); this.n = 'b'; } whoAsync() { return 'B > ' + super.whoAsync(); } }\n" +
      "const bare = Object.create(null); bare.doAsync = () => 'bare';\n" +
      "let fail;\ntry { o.failAsync(); } catch (e) { fail = e.message; }\n" +
      "const all = [...[1].concat(o.addAsync(1, 2))];\nconst sp = (x) => x;\nfunction moreAsync() { return [4]; }\n" +
      "return [o.addAsync(1, 2), await o.laterAsync(), fail, g.oneAsync(), reads, new B().whoAsync(), bare.doAsync(),\n" +
      "  [...moreAsync()], all.length, o.addAsync.name, Object.keys(o), o.addAsync === o['addAsync']];";
    const r = await exec(env, code);
    check("a script's own …Async functions work as before", r.value,
      [[8, 2, 2], 7, "own", "one", 1, "B > A b", "bare", [4], 4, "addAsync",
        ["k", "addAsync", "failAsync", "laterAsync"], true]);
  }
  {
    const r = await exec(env, "const ns = { TaskAsync: function (x) { this.x = x; } };\nreturn new ns.TaskAsync(5).x;");
    check("…and `new` of one", [r.type, r.value], ["result", 5]);
  }
  for (const [label, code] of [
    ["a name that is no function", "const o = { fooAsync: 1 };\no.fooAsync();"],
    ["a name that isn't there", "const o = {};\no.fooAsync();"],
    ["no object", "let o;\no.fooAsync();"],
    ["no object, further up", "const o = {};\no.a.fooAsync();"],
    ["arguments first, then the error", "const o = {};\no.fooAsync(o.a.b);"],
  ]) {
    const r = await exec(env, code);
    let plain = null;
    try { new Function('"use strict";\n' + code)(); } catch (e) { plain = e.message; }
    check("the error of " + label + " reads as it did", [r.type, r.text, r.line, clean(r)], ["error", plain, 2, true]);
  }
  {
    const r = await exec(env, "const o = {};\ntry { o.fooAsync(); } catch (e) { print(e); print(e.message); }");
    check("…and print() of it shows no mark", [r.type, clean(env.posted.filter((m) => m.type === "log"))], ["result", true]);
  }
  {
    const r = await within(exec(env, "const o = { waitAsync() { return new Promise(() => {}); } };\nawait o.waitAsync();",
      { timeout: 0.15 }), 1200);
    check("a script's own promise that never settles ends with the run", [r.type, GIVEN_UP.test(r.text)], ["error", true]);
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
  }
  for (const [label, code] of [
    ["after a marked call on the line", "const o = { aAsync: (x) => x };\no.aAsync(1); o.aAsync(2); null.boom;"],
    ["in its arguments", "const o = { aAsync: (x) => x };\no.aAsync(1, null.boom);"],
    ["with loops as well", "const o = { aAsync: (x) => x };\nfor (let i = 0; i < 1; i++) while (o.aAsync(i < 1)) { i++; null.boom; }"],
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
    const r = await exec(env, "const o = { while(x) { return x; }, aAsync: () => 1 };\nreturn o.while(o.aAsync());");
    check("a script the loop guards would break still has its calls marked, and runs", [r.type, r.value], ["result", 1]);
    const held = await within(exec(env, "const o = { while(x) { return x; } };\n" + N + "await n.getDevResourcesAsync();",
      { timeout: 0.15 }), 1200);
    check("…and gated", held.text, hung("getDevResourcesAsync"));
  }

  // ─── what the rewriting can't see ───────────────────────────────────────
  for (const [label, code] of [
    ["a method taken into a variable", N + "const f = n.getCSSAsync;\nawait f.call(n);"],
    ["a method destructured", N + "const { getCSSAsync } = n;\nawait getCSSAsync.apply(n);"],
    ["a promise of the script's own", "await new Promise(() => {});"],
  ]) {
    for (const quick of [true, false]) {
      const t0 = Date.now();
      const r = await within(exec(env, code, { timeout: 0.15, quick }), 1500);
      check(label + " in code that only reads" + (quick ? " (quick)" : "") + ": the run ends itself",
        [r.type, GIVEN_UP.test(r.text), Date.now() - t0 < 900], ["error", true, true]);
    }
  }
  {
    const run = start(env, "await new Promise(() => {});", { quick: false });
    await sleep(60);
    await env.figma.ui.onmessage({ type: "abort", id: run.id });
    const r = await within(run.done, 800);
    check("…on Stop too", /^aborted: the bridge stopped the script while the script still waited/.test(r.text), true);
  }
  for (const [label, code] of [
    ["code that writes", N + "const f = n.getCSSAsync;\nawait f.call(n);\nn.name = 'x';"],
    ["a call by a computed name", N + "await n['getCSSAsync']();"],
  ]) {
    const r = await within(exec(env, code, { timeout: 0.1, quick: false }), 800);
    check(label + " keeps the file: it could write once Figma answers", r, "still running");
  }
  {
    // given up on, then answered: h.ck(), loops and figma's calls go on refusing
    wake.length = 0;
    const seen = [];
    env.figma.seen = (x) => seen.push(x);
    const code = N + "const f = n.lateAsync;\nawait f.call(n);\ntry { h.ck(); figma.seen('ck passed'); } catch (e) { figma.seen('ck'); }\n" +
      "try { await figma.getNodeByIdAsync('1:1'); figma.seen('called'); } catch (e) { figma.seen('call'); }\n" +
      "try { await n.slowAsync(); figma.seen('ran'); } catch (e) { figma.seen('method'); }";
    const run = start(env, code, { timeout: 30, quick: true });
    await sleep(30);
    await env.figma.ui.onmessage({ type: "abort", id: run.id });
    const r = await within(run.done, 800);
    wake[0]();
    await sleep(30);
    check("a script given up on that wakes up is refused: h.ck, figma's calls, layers'",
      [r.type, seen], ["error", ["ck", "call", "method"]]);
  }

  // ─── what it costs ──────────────────────────────────────────────────────
  {
    const fast = typeOf({ quickAsync: () => Promise.resolve(1) });
    env.nodes.set("2:1", Object.freeze(Object.assign(Object.create(fast), { id: "2:1", type: "FRAME", parent: { type: "PAGE" } })));
    const marked = "const n = await figma.getNodeByIdAsync('2:1');\nlet s = 0;\n" +
      "for (let i = 0; i < 5000; i++) s += await n.quickAsync();\nreturn s;";
    const unmarked = marked.replace("n.quickAsync()", "n['quickAsync']()");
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
