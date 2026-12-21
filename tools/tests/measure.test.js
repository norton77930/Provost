// Tests for tools/audit/measure.js and for the price tables of the cost tools. Run: node --test tools/tests/
// Fixtures are a temp CLAUDE_CONFIG_DIR with projects/<proj>/<session>.jsonl; real transcripts are never read.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs"), path = require("path"), os = require("os");
const { spawnSync } = require("child_process");

const TOOLS = path.join(__dirname, "..");
const AUDIT = path.join(TOOLS, "audit");

// One main request and one subagent request of the given models, 1M output tokens each.
function measure(mainModel, subModel) {
  const cfg = fs.mkdtempSync(path.join(os.tmpdir(), "provost-measure-"));
  try {
    const proj = path.join(cfg, "projects", "proj"), subs = path.join(proj, "sessA", "subagents");
    fs.mkdirSync(subs, { recursive: true });
    const line = (id, model) => JSON.stringify({
      type: "assistant", timestamp: "2026-12-22T00:01:00Z",
      message: { id, model, usage: { input_tokens: 0, output_tokens: 1000000 }, content: [] },
    }) + "\n";
    fs.writeFileSync(path.join(proj, "sessA.jsonl"), line("m1", mainModel));
    fs.writeFileSync(path.join(subs, "agent-x.jsonl"), line("s1", subModel));
    const outFile = path.join(cfg, "out.json");
    const r = spawnSync(process.execPath, [path.join(AUDIT, "measure.js"), "2026-12-01T00:00:00Z", outFile],
      { encoding: "utf8", env: { ...process.env, CLAUDE_CONFIG_DIR: cfg } });
    assert.strictEqual(r.status, 0, r.stderr);
    return { json: JSON.parse(fs.readFileSync(outFile, "utf8")), stderr: r.stderr };
  } finally { fs.rmSync(cfg, { recursive: true, force: true }); }
}

test("5.6 models are priced and give no warning", () => {
  const { json, stderr } = measure("claude-opus-5-6", "claude-sonnet-5-6");
  assert.strictEqual(json.projects.proj.cost, 20);
  assert.strictEqual(stderr, "");
});

test("an unpriced main or subagent model is named on stderr", () => {
  const { stderr } = measure("claude-opus-99", "claude-sonnet-99");
  assert.match(stderr, /WARNING: no price for opus-99 \(1 requests\), sonnet-99 \(1 requests\)/);
});

test("every cost tool has the same price table", () => {
  const table = (file) => {
    const m = fs.readFileSync(file, "utf8").match(/const PRICES = (\{[\s\S]*?\n\});/);
    assert.ok(m, "no PRICES table in " + file);
    return new Function("return " + m[1])();
  };
  const expected = table(path.join(TOOLS, "dispatch-report.js"));
  for (const f of ["measure.js", "measure2.js", "summarize.js"]) assert.deepStrictEqual(table(path.join(AUDIT, f)), expected, f);
});
