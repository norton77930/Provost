#!/usr/bin/env node
// Lists implementer-family subagent dispatches from Claude Code transcripts.
// Usage: node dispatch-report.js [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--project substr] [--roles a,b] [--tsv] [--reviews] [--reports <dir>]
// Reads <config dir>/projects/*/<session>.jsonl and <session>/subagents/*, where <config dir> is $CLAUDE_CONFIG_DIR when set, else ~/.claude.
// Read-only, except that --reports <dir> writes report files there.
// --reviews lists code-reviewer dispatches instead: Important findings (the number after "Important" in the report's
// counts line, else the distinct I<n> ids) and the "Dispositions: I1 fixed; I2 rejected — why" line main writes after
// it (outcomes: fixed, rejected, intentional, moot, unproven); per-model precision on stderr. Every line of a text block
// that starts "Dispositions" counts: optionally a list item or bold ("- Dispositions:", "**Dispositions:**"), optionally
// a "(label)" or "（label）" after the word, then ":" or "：". Entries are split on ";" or "；", may carry a prefix ("#88 I1
// fixed", "cr I1 fixed"), a role prefix glued to the id ("CR-I1", "AR-I1") and a label after the id ("I1(ChatGPT 登入)fixed"),
// and may be blanket ("all fixed", "all Important fixed", "全部 fixed") or a range ("I1-I3 fixed"); a blanket covers every
// Important id of the review the line goes to, explicit entries win. A line is an answer only with at least one such
// entry, range or blanket ("- **Dispositions**: you were right" is prose). A line that answers several reviews repeats
// ids ("CR-I1 fixed; AR-I1 fixed"; "I1 fixed; I2 fixed; 複審 I1 fixed"): its entries are split into groups, group j
// holding the j-th occurrence of each id (a blanket joins the first group), and each group goes to a review of its own.
// A group goes to the finished review of the same session that has Important findings and no line yet and for which the
// group records the most findings (the latest on a tie), so a line written after a fix and re-review counts for the first
// review; with no such review, to the latest one. tagged=no marks a report with neither (its important=0 means unknown), and
// precision covers tagged reviews only.
// A code-reviewer that ran in the background returns only "Async agent launched"; its report is then the message of
// the subagent's last SubagentHandback call (else its last assistant text). --reviews --reports <dir> saves each report (redacted) as
// <YYYYMMDD-HHMM>-<session8>-<agentId or toolUseId8>.md, skipping files that exist, and names it in the report column.
// Quality columns (review findings, takeovers) are not derivable here; fill them in the trial log.
const fs = require("fs"), path = require("path"), os = require("os"), readline = require("readline");

const args = process.argv.slice(2);
const opt = (k, d) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };
const since = new Date(opt("--since", "2026-09-23") + "T00:00:00Z");
const untilArg = opt("--until", ""); // inclusive UTC date; omitted = no upper bound
const until = untilArg ? new Date(Date.parse(untilArg + "T00:00:00Z") + 86400000) : null;
const projectFilter = opt("--project", "");
const roles = new Set(opt("--roles", "implementer,implementer-sonnet").split(","));
const tsv = args.includes("--tsv");
const reviews = args.includes("--reviews");
const reportsDir = reviews ? opt("--reports", "") : "";
const root = path.join(process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), ".claude"), "projects");

// USD per million tokens from the official pricing page (checked 2026-10-11):
// [input, 5m cache write, 1h cache write, cache read, output]. Unknown models get no estCost.
// Sonnet 5.5 cache reads dropped from 0.2 to 0.1 on 2026-10-07; earlier rows are priced at 0.1 too.
// Haiku 5.5 uses its <=100K-prompt tier; requests over 100K cost 5x, so its estCost is a lower bound.
const PRICES = {
  // 5.6 costs the same as 5.5 (claude-api model docs, checked 2026-12-22).
  "opus-5-6": [4, 5, 8, 0.2, 20],
  "sonnet-5-6": [2, 2.5, 4, 0.1, 10],
  "opus-5-5": [4, 5, 8, 0.2, 20],
  "sonnet-5-5": [2, 2.5, 4, 0.1, 10],
  "haiku-5-5": [0.1, 0.125, 0.2, 0.01, 0.5],
  "sonnet-5": [2, 2.5, 4, 0.2, 10],
  "fable-5-1": [10, 12.5, 20, 0.25, 50],
  // Fable 5.2 from "What's new in Claude Fable 5.2" (checked 2026-11-10).
  "fable-5-2": [8, 10, 16, 0.2, 40],
  // Safety fallbacks: a flagged Fable 5.2 / Opus 5.5 request re-runs on Opus 4.8 (cyber) or
  // Opus 5 (bio). Both $5 / $25 with cache reads at 0.1x (claude-api model docs, checked 2026-11-11).
  "opus-5": [5, 6.25, 10, 0.5, 25],
  "opus-4-8": [5, 6.25, 10, 0.5, 25],
};
// Prices each model's tokens at its own rates. Models with no tokens (Claude Code's
// "<synthetic>" API-error messages) are ignored; any other unpriced model blanks the cost.
const estCost = s => {
  let usd = 0;
  for (const [model, u] of Object.entries(s.byModel)) {
    const p = PRICES[model];
    if (!p) return "";
    usd += u.input * p[0] + u.write5m * p[1] + u.write1h * p[2] + u.cacheRead * p[3] + u.out * p[4];
  }
  return (usd / 1e6).toFixed(2);
};
// More than one model produced tokens, e.g. a reviewer finished by a safety fallback.
const mixedModel = s => !!s && Object.keys(s.byModel).length > 1;

const redact = s => String(s ?? "").replace(/(gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_-]{16,})/g, "[REDACTED]");
const clip = (s, n) => redact(String(s ?? "").replace(/\s+/g, " ").slice(0, n));

async function eachLine(file, cb) {
  const rl = readline.createInterface({ input: fs.createReadStream(file), crlfDelay: Infinity });
  for await (const line of rl) {
    if (!line.trim()) continue;
    try { cb(JSON.parse(line)); } catch { /* skip partial lines */ }
  }
}

async function subagentStats(file) {
  const s = { first: null, last: null, turns: 0, out: 0, cacheRead: 0, input: 0, write5m: 0, write1h: 0, models: new Set(), byModel: {}, apiErrors: 0 };
  if (!fs.existsSync(file)) return null;
  // Claude Code writes one line per content block and every line repeats the
  // response's usage, so count each response once (by message.id), keeping the
  // line with the largest output. Summing lines overcounted tokens ~2x.
  const byId = new Map();
  await eachLine(file, o => {
    if (o.timestamp) { s.first = s.first || o.timestamp; s.last = o.timestamp; }
    if (o.type !== "assistant") return;
    const m = o.message || {}, u = m.usage || {};
    if (m.model) s.models.add(m.model);
    if (o.isApiErrorMessage) s.apiErrors++;
    const id = m.id || o.uuid, prev = byId.get(id);
    if (!prev || (u.output_tokens || 0) >= (prev.u.output_tokens || 0)) byId.set(id, { u, model: m.model || "" });
  });
  for (const { u, model } of byId.values()) {
    s.turns++;
    // Split cache writes by TTL when the breakdown exists; otherwise count them as 5-minute writes.
    const cc = u.cache_creation;
    const t = {
      out: u.output_tokens || 0, cacheRead: u.cache_read_input_tokens || 0, input: u.input_tokens || 0,
      write5m: cc ? cc.ephemeral_5m_input_tokens || 0 : u.cache_creation_input_tokens || 0,
      write1h: cc ? cc.ephemeral_1h_input_tokens || 0 : 0,
    };
    for (const k of Object.keys(t)) s[k] += t[k];
    if (!Object.values(t).some(v => v > 0)) continue;
    const key = model.replace(/^claude-/, "");
    const b = s.byModel[key] = s.byModel[key] || { out: 0, cacheRead: 0, input: 0, write5m: 0, write1h: 0 };
    for (const k of Object.keys(t)) b[k] += t[k];
  }
  return s;
}

async function scanSession(projectDir, file) {
  const rows = [], byToolUse = {};
  await eachLine(file, o => {
    if (o.type === "assistant") {
      for (const c of (o.message && o.message.content) || []) {
        if (c.type !== "tool_use" || (c.name !== "Agent" && c.name !== "Task")) continue;
        if (!roles.has(c.input.subagent_type)) continue;
        // A per-dispatch effort shows in the role ("implementer@high"); rows from
        // before implementer-high was folded into implementer keep their old name.
        const role = c.input.subagent_type + (c.input.effort ? "@" + c.input.effort : "");
        const row = { ts: o.timestamp, role, override: c.input.model || "", desc: clip(c.input.description, 60), status: "?", agentId: null };
        byToolUse[c.id] = row; rows.push(row);
      }
    }
    if (o.type === "user" && Array.isArray(o.message && o.message.content)) {
      for (const c of o.message.content) {
        const row = c.type === "tool_result" && byToolUse[c.tool_use_id];
        if (!row) continue;
        const r = o.toolUseResult || {};
        row.agentId = r.agentId || row.agentId;
        row.status = c.is_error ? "error" : (r.status || "ok");
      }
    }
  });
  const session = path.basename(file, ".jsonl");
  for (const row of rows) {
    if (!row.ts || new Date(row.ts) < since || (until && new Date(row.ts) >= until)) { row.skip = true; continue; }
    const sub = row.agentId && await subagentStats(path.join(projectDir, session, "subagents", `agent-${row.agentId}.jsonl`));
    Object.assign(row, {
      project: path.basename(projectDir).replace(/^[A-Za-z]--/, ""),
      session: session.slice(0, 8),
      model: sub ? [...sub.models].join("+").replace(/claude-/g, "") : "",
      wallMin: sub && sub.first ? ((new Date(sub.last) - new Date(sub.first)) / 60000).toFixed(1) : "",
      turns: sub ? sub.turns : "", out: sub ? sub.out : "", cacheReadM: sub ? (sub.cacheRead / 1e6).toFixed(1) : "",
      input: sub ? sub.input : "",
      write5mM: sub ? (sub.write5m / 1e6).toFixed(2) : "", write1hM: sub ? (sub.write1h / 1e6).toFixed(2) : "",
      apiErrors: sub ? sub.apiErrors : "",
    });
    row.estCost = sub ? estCost(sub) : "";
    row.mixed = mixedModel(sub);
  }
  return rows.filter(r => !r.skip);
}

const OUTCOMES = ["fixed", "rejected", "intentional", "moot", "unproven"];
// A Dispositions line: a list item or a plain line, optionally bold, an optional "(label)" or "（label）" (one nested
// level of parentheses, either width), then ":" or "：": "- Dispositions:", "**Dispositions:**", "**Dispositions**:",
// "Dispositions（T1177 code (x)）：". Two more forms: a list item may name its review before the word, "- Re-review run
// fix — Dispositions: …" (the name has no backtick, ";" or "；", ends at an en or em dash with whitespace on both sides
// and the word after it, is tried only when the item does not start with a head, and starts at a non-space so the
// whitespace after the marker has one way to match), and a line or its head
// may be in backticks, "`Dispositions: …`" or "`Dispositions:` …", unless it is a list item (a quotation there).
const HEAD_LABEL = "(?:[(（](?:[^()（）\\n]|[(（][^()（）\\n]*[)）])*[)）])?";
const HEAD_END = "(?:\\*\\*)?Dispositions(?:\\*\\*)?" + HEAD_LABEL + "[:：](?:\\*\\*)?";
const DISP_RE = new RegExp("^\\s*(?:(?:[-*]\\s+(?:[^`;；\\s][^`;；]*?\\s[–—]\\s+)??)?" + HEAD_END + "|`" + HEAD_END + "`?)");
// Entries: "I1 fixed", with up to two prefix words ("#88 I1 fixed", "cr I1 fixed") and/or a role prefix glued to the id
// ("CR-I1 fixed", "R2-I1 fixed": a letter, then letters or digits, then "-"; never one that is an id itself, so
// "I1-I2fixed" is no entry for I2), and a "(label)" or "（label）" after the id ("I1(ChatGPT 登入)fixed"); "I1-I3 fixed";
// "all [Important] fixed". Entries are split on ";", "；" and a middle dot with whitespace on both sides.
const ENTRY_RE = /^\s*(?:\S+\s+){0,2}?(?:(?!I\d+-)[A-Za-z][A-Za-z0-9]*-)?I(\d+)(?:\s*[(（][^)）]*[)）])?\s*(fixed|rejected|intentional|moot|unproven)\b/i;
const RANGE_RE = /^\s*(?:\S+\s+){0,2}?I(\d+)\s*[-–—]\s*I?(\d+)\s+(fixed|rejected|intentional|moot|unproven)\b/i;
const BLANKET_RE = /^\s*(?:\S+\s+){0,2}?(?:all|全部|全)\s*(?:Important\s+)?(fixed|rejected|intentional|moot|unproven)\b/i;
// The answers of one Dispositions line, as groups: group j holds the j-th occurrence of each id, so "CR-I1 fixed; AR-I1
// fixed" is two groups, each answering one review. A blanket joins the first group; alone it is a group. A line with no
// entry, range or blanket is not an answer ("- **Dispositions**: you were right") and gives no group.
function dispGroups(line) {
  const items = []; // {ids: [[id, outcome]...]} per entry, in order
  let blanket = null;
  for (const e of line.replace(DISP_RE, "").split(/[;；]|\s·\s/)) {
    let m;
    if ((m = BLANKET_RE.exec(e))) blanket = m[1].toLowerCase();
    else if ((m = RANGE_RE.exec(e))) { const ids = []; for (let i = Number(m[1]); i <= Number(m[2]) && i - Number(m[1]) < 1000; i++) ids.push(["I" + i, m[3].toLowerCase()]); items.push(...ids); }
    else if ((m = ENTRY_RE.exec(e))) items.push(["I" + m[1], m[2].toLowerCase()]);
  }
  const seen = {}, groups = [];
  for (const [id, outcome] of items) {
    const j = seen[id] = (seen[id] || 0) + 1;
    (groups[j - 1] = groups[j - 1] || { out: {}, blanket: null }).out[id] = outcome;
  }
  if (blanket) { if (groups.length) groups[0].blanket = blanket; else groups.push({ out: {}, blanket }); }
  return groups;
}
const resultText = c => typeof c.content === "string" ? c.content
  : (Array.isArray(c.content) ? c.content.filter(b => b && b.type === "text").map(b => b.text).join("\n") : "");

const isAsyncLaunch = (r, text) => !!(r && r.isAsync) || /^\s*Async agent launched/.test(text);

// Final report of a background subagent: the message of its latest SubagentHandback tool call, else the text of
// its latest-timestamped assistant line that has any (interim chatter, used only when there is no handback).
async function lastAssistantText(file) {
  if (!fs.existsSync(file)) return "";
  let text = "", textTs = "", hand = "", handTs = "";
  await eachLine(file, o => {
    if (o.type !== "assistant") return;
    const content = (o.message && o.message.content) || [], ts = o.timestamp || "";
    const t = resultText({ content });
    if (t.trim() && ts >= textTs) { text = t; textTs = ts; }
    for (const c of content) {
      const m = c && c.type === "tool_use" && c.name === "SubagentHandback" && c.input && c.input.message;
      if (typeof m === "string" && m.trim() && ts >= handTs) { hand = m; handTs = ts; }
    }
  });
  return hand || text;
}

// Writes one redacted report file; returns its name, or "" when there is nothing to write or the file exists.
function saveReport(row, session, text) {
  if (!text.trim()) return "";
  const stamp = row.ts.slice(0, 16).replace(/[-:]/g, "").replace("T", "-");
  const name = `${stamp}-${session.slice(0, 8)}-${row.agentId || String(row.toolUseId).slice(0, 8)}.md`;
  fs.mkdirSync(reportsDir, { recursive: true });
  try { fs.writeFileSync(path.join(reportsDir, name), redact(text) + "\n", { flag: "wx" }); }
  catch (e) {
    if (e.code !== "EEXIST") throw e;
    console.error(`skipped existing report ${name}`);
    return "";
  }
  return name;
}

// Report text and finding counts of one review. Real reports open with a counts line ("Counts: Important 2 · Nit 1",
// "Important: 0, ...", full-width colon too); older ones number findings I1, I2. A report with neither is untagged:
// its zero is "unknown", not "no findings". Cached on the row.
async function reviewInfo(projectDir, session, row) {
  if (row.info) return row.info;
  const subFile = row.agentId && path.join(projectDir, session, "subagents", `agent-${row.agentId}.jsonl`);
  const reportText = row.text !== null ? row.text : (subFile ? await lastAssistantText(subFile) : "");
  const ids = new Set([...reportText.matchAll(/\bI(\d+)\b/g)].map(m => "I" + m[1]));
  const counts = /Important\s*[:：]?\s*(\d+)/.exec(reportText);
  return row.info = { subFile, reportText, ids, counts, important: counts ? Number(counts[1]) : ids.size };
}
// An id the review has: up to the counts line's number, else an id in the report.
const hasId = (info, id) => info.counts ? Number(id.slice(1)) <= info.important : info.ids.has(id);
// A blanket entry ("all fixed") covers every Important id of this review; explicit entries of the line win over it.
// With Important findings, ids the review does not have are dropped (a line for another review may name more ids).
const dispOut = (info, l) => {
  let out = l.out;
  if (l.blanket) {
    const ids = info.counts ? Array.from({ length: info.important }, (_, i) => "I" + (i + 1)) : [...info.ids];
    out = { ...Object.fromEntries(ids.map(id => [id, l.blanket])), ...l.out };
  }
  return info.important > 0 ? Object.fromEntries(Object.entries(out).filter(([id]) => hasId(info, id))) : out;
};
// How many of a Dispositions line's findings the report has.
const recordedIn = (info, out) => Object.keys(out).filter(id => hasId(info, id)).length;

async function scanReviews(projectDir, file) {
  const rows = [], byToolUse = {}, lines = [];
  let last = null; // the latest review dispatched so far
  await eachLine(file, o => {
    const content = (o.message && o.message.content) || [];
    if (o.type === "assistant") {
      for (const c of content) {
        if ((c.type === "tool_use" && (c.name === "Agent" || c.name === "Task")) && c.input.subagent_type === "code-reviewer") {
          last = { ts: o.timestamp, override: c.input.model || "", desc: clip(c.input.description, 60), agentId: null, toolUseId: c.id, text: null, out: {}, done: false };
          byToolUse[c.id] = last; rows.push(last);
        } else if (c.type === "text" && (c.text || "").split(/\r?\n/).some(l => DISP_RE.test(l))) {
          // Assigned after the scan: which review a line answers depends on the reports, and on later lines.
          for (const line of c.text.split(/\r?\n/).filter(l => DISP_RE.test(l)))
            for (const g of dispGroups(line)) lines.push({ ...g, last, lastDone: !!last && last.done, finished: rows.filter(r => r.done) });
        }
      }
    }
    if (o.type === "user" && Array.isArray(content)) {
      for (const c of content) {
        const row = c.type === "tool_result" && byToolUse[c.tool_use_id];
        if (!row) continue;
        row.agentId = (o.toolUseResult || {}).agentId || row.agentId;
        row.done = true;
        const text = resultText(c);
        row.text = isAsyncLaunch(o.toolUseResult, text) ? null : text;
      }
    }
  });
  const session = path.basename(file, ".jsonl");
  // A line goes to the finished review with Important findings and no line yet for which it records the most
  // (the latest on a tie); with none, to the latest review dispatched before it, if finished and without a line.
  for (const l of lines) {
    let best = null, most = 0;
    for (const r of l.finished) {
      if (r.disp) continue;
      const info = await reviewInfo(projectDir, session, r);
      const n = info.important > 0 ? recordedIn(info, dispOut(info, l)) : 0;
      if (n > 0 && n >= most) { best = r; most = n; }
    }
    if (!best && l.lastDone && !l.last.disp) best = l.last;
    if (best) { best.disp = true; best.out = dispOut(await reviewInfo(projectDir, session, best), l); }
  }
  const out = [];
  for (const row of rows) {
    if (!row.ts || new Date(row.ts) < since || (until && new Date(row.ts) >= until)) continue;
    const info = await reviewInfo(projectDir, session, row);
    const sub = info.subFile && await subagentStats(info.subFile);
    const { reportText, ids, counts, important } = info;
    const n = Object.fromEntries(OUTCOMES.map(k => [k, Object.values(row.out).filter(v => v === k).length]));
    out.push({
      ts: row.ts, project: path.basename(projectDir).replace(/^[A-Za-z]--/, ""), session: session.slice(0, 8),
      model: (sub && sub.models.size ? [...sub.models].join("+").replace(/claude-/g, "") : row.override) || "?",
      important, ...n, unrecorded: Math.max(0, important - recordedIn(info, row.out)), desc: row.desc,
      tagged: counts || ids.size ? "yes" : "no",
      report: reportsDir ? saveReport(row, session, reportText) : "",
    });
  }
  return out;
}

(async () => {
  const all = [];
  for (const dir of fs.readdirSync(root)) {
    if (/-tests-acceptance-probe-/.test(dir)) continue; // automated probe runs
    if (projectFilter && !dir.toLowerCase().includes(projectFilter.toLowerCase())) continue;
    const projectDir = path.join(root, dir);
    if (!fs.statSync(projectDir).isDirectory()) continue;
    for (const fn of fs.readdirSync(projectDir).filter(f => f.endsWith(".jsonl"))) {
      const file = path.join(projectDir, fn);
      if (fs.statSync(file).mtime < since) continue;
      all.push(...await (reviews ? scanReviews : scanSession)(projectDir, file));
    }
  }
  all.sort((a, b) => a.ts.localeCompare(b.ts));
  const cols = reviews ? ["ts", "project", "session", "model", "important", ...OUTCOMES, "unrecorded", "desc", "tagged", "report"]
    : ["ts", "project", "session", "role", "override", "model", "status", "wallMin", "turns", "out", "cacheReadM", "input", "write5mM", "write1hM", "estCost", "apiErrors", "desc"];
  const fmt = r => cols.map(c => c === "ts" ? r.ts.slice(0, 16).replace("T", " ") : r[c]);
  if (tsv) { console.log(cols.join("\t")); all.forEach(r => console.log(fmt(r).join("\t"))); }
  else {
    console.log("| " + cols.join(" | ") + " |"); console.log("|" + cols.map(() => "---").join("|") + "|");
    all.forEach(r => console.log("| " + fmt(r).join(" | ") + " |"));
  }
  if (reviews) {
    const byModel = {}, prec = {}; // precision counts only tagged reviews
    for (const r of all) {
      const m = byModel[r.model] = byModel[r.model] || { reviews: 0, important: 0, fixed: 0, rejected: 0, intentional: 0, moot: 0, unproven: 0, unrecorded: 0, tagged: 0 };
      const p = prec[r.model] = prec[r.model] || { fixed: 0, dec: 0 };
      m.reviews++;
      for (const k of Object.keys(m)) if (k !== "reviews" && k !== "tagged") m[k] += r[k];
      if (r.tagged === "yes") { m.tagged++; p.fixed += r.fixed; p.dec += r.fixed + r.rejected + r.intentional + r.moot + r.unproven; }
    }
    console.error(`
${all.length} reviews since ${since.toISOString().slice(0, 10)}` + (untilArg ? ` through ${untilArg}` : ""));
    for (const [k, m] of Object.entries(byModel)) {
      const p = prec[k];
      console.error(`${k}: ` + Object.entries(m).map(([a, v]) => `${a}=${v}`).join(" ") + ` precision=${p.dec ? Math.round(100 * p.fixed / p.dec) + "%" : "n/a"}`);
    }
    return;
  }
  const byRole = {}, mixed = all.filter(r => r.mixed).length;
  for (const r of all) (byRole[r.role] = byRole[r.role] || []).push(r);
  console.error(`\n${all.length} dispatches since ${since.toISOString().slice(0, 10)}` + (untilArg ? ` through ${untilArg}` : "") + Object.entries(byRole).map(([k, v]) => `; ${k}=${v.length}`).join("") + (mixed ? `; mixed-model=${mixed}` : ""));
})();
