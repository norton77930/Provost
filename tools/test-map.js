#!/usr/bin/env node
// Maps changed files to the test modules that name them, for a focused local run; the full suite stays on PR CI.
// Usage: node tools/test-map.js [--repo <dir>] [--times <csv>] [--json] (--base <ref> | <path>...)
//   <path>...     changed files, relative to the repo root (or absolute)
//   --base <ref>  git diff --name-only <ref>...HEAD, plus uncommitted and untracked files
//   --times <csv> per-module times (columns module,seconds) for an estimate against the full run
//   --repo <dir>  the repo to scan (default: the checkout this file lives in)
// A test module in tests/adaptive is selected when it names a changed file directly:
//   - it is the changed file, or imports a changed test module or _support.py (followed through test modules);
//   - it imports the runtime module (from provost_runtime import store, from provost_runtime.store import x)
//     or names it in a string (-m provost_runtime.cli, mock.patch("provost_runtime.store.x"));
//   - it spells the file's path (REPO / "hooks" / "runtime", "docs/native-handoff.md"), a hook by its name
//     ("native-event"), or the file's directory as a path (REPO / "hooks", "agents/"): copying or listing a
//     directory reads the files directly in it.
// Imports between runtime modules and the hook wrappers are not followed: nearly every test reaches store.py
// through hooks/runtime, so following them selects the whole suite. Those paths are what PR CI covers.
// tools/tests/*.test.js files are selected the same way for node --test. A changed file nothing names is listed:
// as outside tests/adaptive when a CI job of its own covers it (Markdown, mods, docs media), else as unmapped.
// Read-only. Exit 0 on success (unmapped files are not errors), 2 on bad arguments or a failed git call.
const fs = require("fs"), path = require("path");
const { spawnSync } = require("child_process");

const USAGE = "usage: test-map.js [--repo <dir>] [--times <csv>] [--json] (--base <ref> | <path>...)";
const fail = msg => { process.stderr.write(`test-map: ${msg}\n${USAGE}\n`); process.exit(2); };
const TESTS = "tests/adaptive", NODE_TESTS = "tools/tests", PACKAGES = "scripts";
// What no scan can see: files a CI job other than the unittest suite covers.
const OTHER = [
  [f => f.startsWith("mods/"), "the Mods CI job validates and tests it"],
  [f => f.startsWith("tests/docs/"), "the Docs links CI job runs it"],
  [f => f.startsWith("docs/demo/"), "demo media and sources; no test reads them"],
  [f => f.endsWith(".md"), "Markdown no test module reads; the Docs links CI job checks its links"],
];

function parseArgs(argv) {
  const o = { repo: path.resolve(__dirname, ".."), times: "", base: "", json: false, paths: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--json") { o.json = true; continue; }
    if (["--repo", "--times", "--base"].includes(a)) {
      const v = argv[++i];
      if (v === undefined || v.startsWith("--")) fail(`${a} needs a value`);
      o[a.slice(2)] = v;
      continue;
    }
    if (a.startsWith("--")) fail(`unknown argument ${a}`);
    o.paths.push(a);
  }
  if (!o.base && !o.paths.length) fail("give changed paths or --base <ref>");
  if (o.base && o.paths.length) fail("give changed paths or --base <ref>, not both");
  return o;
}

const posix = p => p.replace(/\\/g, "/").replace(/^\.\//, "").replace(/\/+$/, "");
const isDir = p => { try { return fs.statSync(p).isDirectory(); } catch { return false; } };
const isFile = p => { try { return fs.statSync(p).isFile(); } catch { return false; } };
const list = dir => { try { return fs.readdirSync(dir).sort(); } catch { return []; } };
const PATHLIKE = /^[\w.\-\/]+$/;

function git(root, args) {
  const r = spawnSync("git", args, { cwd: root, encoding: "utf8" });
  if (r.status !== 0) fail(`git ${args.join(" ")} failed: ${(r.stderr || r.error || "").toString().trim()}`);
  return r.stdout.split(/\r?\n/).filter(Boolean);
}
function changedSince(root, base) {
  return [...git(root, ["diff", "--name-only", "--no-renames", `${base}...HEAD`]),
    ...git(root, ["diff", "--name-only", "--no-renames", "HEAD"]),
    ...git(root, ["ls-files", "--others", "--exclude-standard"])];
}

// Literal strings and `a / "b" / "c"` path chains in a source file, as [text, fromRepoChain].
function literals(src) {
  const out = [];
  const chain = /\b(\w+)\s*\/\s*((?:"[^"\n]*"|'[^'\n]*')(?:\s*\/\s*(?:"[^"\n]*"|'[^'\n]*'))*)/g;
  for (let m; (m = chain.exec(src));) {
    const parts = m[2].split(/\s*\/\s*/).map(s => s.slice(1, -1));
    out.push([parts.join("/"), m[1] === "REPO"]);
  }
  for (const m of src.matchAll(/(?<![\w])(?:"([^"\n]*)"|'([^'\n]*)')/g)) out.push([m[1] ?? m[2], false]);
  return out;
}

// refs: Map<repo-relative file, reason>; dirs: Map<repo-relative dir, reason>; deps: Set of test module names.
function scanPython(root, src, packages) {
  const refs = new Map(), dirs = new Map(), deps = new Set();
  for (const m of src.matchAll(/^\s*(?:from\s+(test_\w+|_support)\s+import|import\s+(test_\w+|_support)\b)/gm)) deps.add(m[1] || m[2]);
  for (const pkg of packages) {
    // The first reason found for a file is kept: imports are read before names in strings.
    const add = (mod, how) => {
      if (!refs.has(`${PACKAGES}/${pkg}/${mod}.py`)) refs.set(`${PACKAGES}/${pkg}/${mod}.py`, `${how} ${pkg}.${mod}`);
      if (!refs.has(`${PACKAGES}/${pkg}/__init__.py`)) refs.set(`${PACKAGES}/${pkg}/__init__.py`, `imports ${pkg}`);
    };
    const from = new RegExp(`\\bfrom\\s+${pkg}\\s+import\\s+(\\([^)]*\\)|[^\\n]*)`, "g");
    for (const m of src.matchAll(from)) {
      for (const name of m[1].replace(/[()]/g, "").split(",")) {
        const mod = name.trim().split(/\s+/)[0];
        if (/^\w+$/.test(mod)) add(mod, "imports");
      }
    }
    const dotted = new RegExp(`^\\s*(?:from\\s+${pkg}\\.(\\w+)\\s+import|import\\s+${pkg}\\.(\\w+))`, "gm");
    for (const m of src.matchAll(dotted)) add(m[1] || m[2], "imports");
    for (const m of src.matchAll(new RegExp(`\\b${pkg}\\.(\\w+)`, "g"))) add(m[1], "names");
  }
  const ref = (file, reason) => { if (!refs.has(file)) refs.set(file, reason); };
  for (const [raw, fromRepo] of literals(src)) {
    const text = posix(raw);
    if (!text || !PATHLIKE.test(text) || text.startsWith("/")) continue;
    if (text.includes("/") || raw.endsWith("/") || fromRepo) {
      if (isDir(path.join(root, text))) { if (raw.endsWith("/") || fromRepo) dirs.set(text, `reads ${text}/`); }
      else if (text.includes("/") || isFile(path.join(root, text))) ref(text, `names ${text}`);
    } else {
      if (isFile(path.join(root, text))) ref(text, `names ${text}`);
      if (isFile(path.join(root, "hooks", text))) ref(`hooks/${text}`, `names hook ${text}`);
    }
  }
  return { refs, dirs, deps };
}

function scanNode(file, src) {
  const refs = new Map(), here = path.posix.dirname(file);
  for (const m of src.matchAll(/path\.join\(\s*__dirname\s*,([^)]*)\)/g)) {
    const parts = [...m[1].matchAll(/"([^"]*)"|'([^']*)'/g)].map(x => x[1] ?? x[2]);
    if (parts.length) { const p = path.posix.join(here, ...parts); refs.set(p, `names ${p}`); }
  }
  for (const m of src.matchAll(/require\(\s*["'](\.{1,2}\/[^"']+)["']\s*\)/g)) {
    let p = path.posix.join(here, m[1]);
    if (!p.endsWith(".js")) p += ".js";
    refs.set(p, `requires ${p}`);
  }
  return refs;
}

function readTimes(file) {
  let text;
  try { text = fs.readFileSync(file, "utf8"); } catch (e) { fail(`cannot read --times ${file}: ${e.message}`); }
  const [head, ...rows] = text.split(/\r?\n/).filter(Boolean);
  const cols = head.split(",");
  const mi = cols.indexOf("module"), si = cols.indexOf("seconds");
  if (mi < 0 || si < 0) fail(`--times ${file} needs module and seconds columns`);
  const times = new Map();
  for (const row of rows) {
    const cells = row.split(","), s = Number(cells[si]);
    if (cells[mi] && Number.isFinite(s)) times.set(cells[mi], s);
  }
  return times;
}

function map(opts) {
  const root = path.resolve(opts.repo);
  if (!isDir(path.join(root, TESTS))) fail(`no ${TESTS} under ${root}`);
  const raw = opts.base ? changedSince(root, opts.base) : opts.paths;
  const changed = [...new Set(raw.map(p => posix(path.isAbsolute(p) ? path.relative(root, p) : p)))].sort();
  const packages = list(path.join(root, PACKAGES)).filter(d => isFile(path.join(root, PACKAGES, d, "__init__.py")));
  const modules = new Map();
  for (const name of list(path.join(root, TESTS)).filter(n => /^test_\w+\.py$/.test(n))) {
    const src = fs.readFileSync(path.join(root, TESTS, name), "utf8");
    modules.set(name.slice(0, -3), scanPython(root, src, packages));
  }
  const nodeTests = new Map();
  for (const name of list(path.join(root, NODE_TESTS)).filter(n => n.endsWith(".test.js"))) {
    const file = `${NODE_TESTS}/${name}`;
    nodeTests.set(file, scanNode(file, fs.readFileSync(path.join(root, file), "utf8")));
  }

  const selected = new Map(), node = new Set(), mapped = new Set();
  const pick = (mod, reason, file) => {
    if (!selected.has(mod)) selected.set(mod, []);
    if (!selected.get(mod).includes(reason)) selected.get(mod).push(reason);
    mapped.add(file);
  };
  const helpers = new Map(); // changed test-side module name -> the changed file it stands for
  for (const file of changed) {
    const own = new RegExp(`^${TESTS}/((?:test_\\w+)|_support)\\.py$`).exec(file);
    if (own && isFile(path.join(root, file))) {
      helpers.set(own[1], file);
      if (modules.has(own[1])) pick(own[1], "changed", file);
    }
    for (const [mod, scan] of modules) {
      if (scan.refs.has(file)) pick(mod, scan.refs.get(file), file);
      const dir = path.posix.dirname(file);
      if (scan.dirs.has(dir)) pick(mod, scan.dirs.get(dir), file);
    }
    if (file.startsWith(`${NODE_TESTS}/`) && nodeTests.has(file)) { node.add(file); mapped.add(file); }
    for (const [test, refs] of nodeTests) if (refs.has(file)) { node.add(test); mapped.add(file); }
  }
  // Test modules that import a changed test module or the shared helper, followed until nothing new is added.
  for (let grew = true; grew;) {
    grew = false;
    for (const [mod, scan] of modules) {
      for (const dep of scan.deps) {
        if (!helpers.has(dep)) continue;
        const reason = `imports ${dep}`;
        if (selected.has(mod) && selected.get(mod).includes(reason)) continue;
        pick(mod, reason, helpers.get(dep));
        if (!helpers.has(mod)) helpers.set(mod, helpers.get(dep));
        grew = true;
      }
    }
  }

  const other = [], unmapped = [];
  for (const file of changed) {
    if (mapped.has(file)) continue;
    const rule = OTHER.find(([match]) => match(file));
    if (rule) other.push({ file, note: rule[1] });
    else if (/^tests\/adaptive\/test_\w+\.py$/.test(file)) other.push({ file, note: "deleted test module; nothing to run" });
    else unmapped.push(file);
  }
  const names = [...selected.keys()].sort();
  const out = {
    changed, selected: names.map(module => ({ module, reasons: selected.get(module) })),
    unittest: names.length ? `python -m unittest ${names.join(" ")}` : "",
    node: [...node].sort(), other, unmapped, modules: modules.size,
  };
  if (opts.times) {
    const times = readTimes(opts.times);
    const sum = xs => xs.reduce((a, b) => a + b, 0);
    out.time = { selected: sum(names.filter(n => times.has(n)).map(n => times.get(n))),
      full: sum([...times.values()]), missing: names.filter(n => !times.has(n)) };
  }
  return out;
}

function text(out) {
  const lines = [], min = s => (s / 60).toFixed(1);
  if (!out.selected.length) lines.push(`no test module selected (of ${out.modules} in ${TESTS})`);
  else {
    const est = out.time ? `, est. ${min(out.time.selected)} min of ${min(out.time.full)} min` : "";
    lines.push(`selected ${out.selected.length} of ${out.modules} test modules${est}:`);
    const width = Math.max(...out.selected.map(s => s.module.length));
    for (const s of out.selected) lines.push(`  ${s.module.padEnd(width)}  ${s.reasons.join("; ")}`);
    if (out.time && out.time.missing.length) lines.push(`  no time for: ${out.time.missing.join(" ")}`);
    lines.push(`run from ${TESTS}:`, `  ${out.unittest}`);
  }
  if (out.node.length) lines.push("node tests:", `  node --test ${out.node.join(" ")}`);
  if (out.other.length) {
    lines.push(`outside ${TESTS}:`);
    for (const o of out.other) lines.push(`  ${o.file} — ${o.note}`);
  }
  if (out.unmapped.length) {
    lines.push("unmapped (no test names these; run the full suite on CI):");
    for (const f of out.unmapped) lines.push(`  ${f}`);
  }
  return lines.join("\n") + "\n";
}

const opts = parseArgs(process.argv.slice(2));
const out = map(opts);
process.stdout.write(opts.json ? JSON.stringify(out, null, 2) + "\n" : text(out));
