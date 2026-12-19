// Tests for tools/test-map.js. Run: node --test tools/tests/
// Every fixture is a fresh temp repo copy of the layout the tool scans; the real repo is never read.
require("./_git-env.js");
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs"), path = require("path"), os = require("os");
const { spawnSync } = require("child_process");

const TOOL = path.join(__dirname, "..", "test-map.js");

function repo(files) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "provost-testmap-"));
  for (const [rel, content] of Object.entries(files)) {
    const file = path.join(root, rel);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, content);
  }
  return root;
}
// A small Provost-shaped tree: a runtime package, hooks, shared helper and test modules.
const BASE = {
  "scripts/provost_runtime/__init__.py": "",
  "scripts/provost_runtime/store.py": "",
  "scripts/provost_runtime/hooks.py": "from .store import record\n",
  "scripts/provost_runtime/cli.py": "from . import hooks\n",
  "hooks/runtime": "exec python -m provost_runtime.cli\n",
  "hooks/_python.sh": "",
  "tests/adaptive/_support.py": "REPO = None\n",
  "tests/adaptive/test_store.py": "from _support import FixtureCase\nfrom provost_runtime.store import (record,\n    snapshot)\n",
  "tests/adaptive/test_hooks.py": "from _support import FixtureCase\nfrom provost_runtime import hooks, cli\n",
  "tests/adaptive/test_work.py": "from _support import REPO\nRUNTIME = REPO / \"hooks\" / \"runtime\"\n",
  "tests/adaptive/test_pack.py": "from _support import REPO\nfor p in (REPO / \"hooks\").iterdir(): pass\n" +
    "DOCS = ('docs/guide.md',)\n",
  "tests/adaptive/test_base.py": "import unittest\nclass BaseCase(unittest.TestCase): pass\n",
  "tests/adaptive/test_child.py": "from test_base import BaseCase\n",
  "tests/adaptive/test_lone.py": "import unittest\n",
  "tools/x.js": "",
  "tools/tests/x.test.js": "const TOOL = path.join(__dirname, \"..\", \"x.js\");\n",
  "docs/guide.md": "",
};

function run(root, ...args) {
  const r = spawnSync(process.execPath, [TOOL, "--repo", root, ...args], { encoding: "utf8" });
  return { status: r.status, stdout: r.stdout, stderr: r.stderr };
}
function json(root, ...args) {
  const r = run(root, "--json", ...args);
  assert.strictEqual(r.status, 0, r.stderr);
  return JSON.parse(r.stdout);
}
const names = out => out.selected.map(s => s.module);

test("a changed test module selects itself and the test modules that import it", () => {
  const out = json(repo(BASE), "tests/adaptive/test_base.py");
  assert.deepStrictEqual(names(out), ["test_base", "test_child"]);
  assert.deepStrictEqual(json(repo(BASE), "tests/adaptive/test_lone.py").selected.map(s => s.module), ["test_lone"]);
});

test("a changed runtime module selects the test modules that import it, not those that reach it through another module", () => {
  const root = repo(BASE);
  const store = json(root, "scripts/provost_runtime/store.py");
  assert.deepStrictEqual(names(store), ["test_store"]);
  assert.deepStrictEqual(store.selected[0].reasons, ["imports provost_runtime.store"]);
  assert.deepStrictEqual(names(json(root, "scripts/provost_runtime/cli.py")), ["test_hooks"]);
  const hooks = json(root, "scripts/provost_runtime/hooks.py");
  assert.deepStrictEqual(names(hooks), ["test_hooks"]);
  assert.match(hooks.selected[0].reasons.join(" "), /provost_runtime\.hooks/);
});

test("a changed hook selects the tests that run it by path and the tests that read the hooks directory", () => {
  const root = repo(BASE);
  assert.deepStrictEqual(names(json(root, "hooks/runtime")), ["test_pack", "test_work"]);
  assert.deepStrictEqual(names(json(root, "hooks/_python.sh")), ["test_pack"]);
});

test("the shared helper selects every module that imports it", () => {
  assert.deepStrictEqual(names(json(repo(BASE), "tests/adaptive/_support.py")),
    ["test_hooks", "test_pack", "test_store", "test_work"]);
});

test("an unmapped file is listed as unmapped with the advice to run the full suite on CI", () => {
  const root = repo(BASE);
  const out = json(root, "install.py", "scripts/provost_runtime/store.py");
  assert.deepStrictEqual(out.unmapped, ["install.py"]);
  assert.deepStrictEqual(names(out), ["test_store"]);
  const text = run(root, "install.py");
  assert.strictEqual(text.status, 0, text.stderr);
  assert.match(text.stdout, /unmapped[^\n]*full suite on CI[^\n]*\n\s+install\.py/);
  assert.match(text.stdout, /no test module selected/);
});

test("an unnamed Markdown file is listed as outside tests/adaptive; a named one is mapped", () => {
  const root = repo({ ...BASE, "CHANGELOG.md": "" });
  const out = json(root, "CHANGELOG.md", "docs/guide.md");
  assert.deepStrictEqual(out.other.map(o => o.file), ["CHANGELOG.md"]);
  assert.match(out.other[0].note, /Docs links/);
  assert.deepStrictEqual(names(out), ["test_pack"]);
  assert.deepStrictEqual(out.unmapped, []);
});

test("node tool tests: a tool and its test select the node test file", () => {
  const out = json(repo(BASE), "tools/x.js");
  assert.deepStrictEqual(out.node, ["tools/tests/x.test.js"]);
  assert.deepStrictEqual(out.unmapped, []);
  assert.deepStrictEqual(json(repo(BASE), "tools/tests/x.test.js").node, ["tools/tests/x.test.js"]);
});

test("text output gives a ready unittest line and the estimated time from --times", () => {
  const root = repo(BASE);
  const csv = path.join(root, "times.csv");
  fs.writeFileSync(csv, "module,seconds,tests,result,exit\ntest_store,90,1,OK,0\ntest_hooks,30,1,OK,0\ntest_work,480,1,OK,0\n");
  const r = run(root, "--times", csv, "scripts/provost_runtime/store.py", "scripts/provost_runtime/hooks.py");
  assert.strictEqual(r.status, 0, r.stderr);
  assert.match(r.stdout, /python -m unittest test_hooks test_store\n/);
  assert.match(r.stdout, /2\.0 min of 10\.0 min/);
});

test("--base takes committed, uncommitted and untracked changes", () => {
  const root = repo(BASE);
  const git = (...a) => {
    const r = spawnSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...a], { cwd: root, encoding: "utf8" });
    assert.strictEqual(r.status, 0, r.stderr);
  };
  git("init", "-q"); git("add", "-A"); git("commit", "-q", "-m", "init");
  git("tag", "base");
  fs.appendFileSync(path.join(root, "tests/adaptive/test_lone.py"), "# c\n");
  git("commit", "-q", "-am", "c");
  fs.appendFileSync(path.join(root, "scripts/provost_runtime/store.py"), "# u\n");
  fs.writeFileSync(path.join(root, "notes.txt"), "");
  const out = json(root, "--base", "base");
  assert.deepStrictEqual(out.changed, ["notes.txt", "scripts/provost_runtime/store.py", "tests/adaptive/test_lone.py"]);
  assert.deepStrictEqual(names(out), ["test_lone", "test_store"]);
  assert.deepStrictEqual(out.unmapped, ["notes.txt"]);
});

test("bad arguments exit 2", () => {
  const root = repo(BASE);
  assert.strictEqual(run(root).status, 2);
  assert.strictEqual(run(root, "--times").status, 2);
  assert.strictEqual(run(root, "--bogus").status, 2);
});
