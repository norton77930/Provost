import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from _support import REPO

SCRIPT = REPO / "tools" / "dispatch-report.js"
SESSION = "abcdef12-0000-0000-0000-000000000000"
PROJECT = "D--proj-x"


def jl(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")


def dispatch(tid, ts, subagent_type, desc, **extra):
    block = {"type": "tool_use", "id": tid, "name": "Agent",
             "input": {"subagent_type": subagent_type, "description": desc, **extra}}
    return {"type": "assistant", "timestamp": ts, "message": {"content": [block]}}


def result(tid, ts, agent_id, text="done"):
    return {"type": "user", "timestamp": ts, "toolUseResult": {"agentId": agent_id, "status": "completed"},
            "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                     "content": [{"type": "text", "text": text}]}]}}


def async_result(tid, ts, agent_id):
    text = f"Async agent launched successfully.\nagentId: {agent_id} (internal ID)\nThe agent is working in the background."
    return {"type": "user", "timestamp": ts, "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": agent_id},
            "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": text}]}]}}


def say(ts, text):
    return {"type": "assistant", "timestamp": ts, "message": {"content": [{"type": "text", "text": text}]}}


def sub_lines(model, t0, t1):
    usage = {"input_tokens": 100, "output_tokens": 2000, "cache_read_input_tokens": 1000000,
             "cache_creation": {"ephemeral_5m_input_tokens": 200000, "ephemeral_1h_input_tokens": 0}}
    return [{"type": "assistant", "timestamp": t, "message": {"id": mid, "model": model, "usage": usage, "content": []}}
            for t, mid in ((t0, "m1"), (t1, "m2"))]


@unittest.skipUnless(shutil.which("node"), "node is required for tools/dispatch-report.js")
class DispatchReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.proj = self.home / ".claude" / "projects" / PROJECT

    def agent(self, agent_id, model, t0, t1):
        jl(self.proj / SESSION / "subagents" / f"agent-{agent_id}.jsonl", sub_lines(model, t0, t1))

    def run_report(self, *args, config_dir=None):
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        env.pop("CLAUDE_CONFIG_DIR", None)
        if config_dir is not None:
            env["CLAUDE_CONFIG_DIR"] = str(config_dir)
        p = subprocess.run(["node", str(SCRIPT), *args], env=env, capture_output=True, text=True,
                           encoding="utf-8", check=True)
        return p.stdout.splitlines(), p.stderr

    def test_default_mode_lists_implementer_dispatches(self):
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("t1", "2026-10-20T10:00:00Z", "implementer-sonnet", "Add widget"),
            result("t1", "2026-10-20T10:07:00Z", "a1"),
        ])
        self.agent("a1", "claude-sonnet-5-5", "2026-10-20T10:00:05Z", "2026-10-20T10:06:05Z")
        out, err = self.run_report()
        header = ("| ts | project | session | role | override | model | status | wallMin | turns | out | cacheReadM"
                  " | input | write5mM | write1hM | estCost | apiErrors | desc |")
        self.assertEqual(out[0], header)
        self.assertEqual(out[1], "|" + "|".join(["---"] * 17) + "|")
        self.assertEqual(out[2], "| 2026-10-20 10:00 | proj-x | abcdef12 | implementer-sonnet |  | sonnet-5-5 | completed"
                                 " | 6.0 | 2 | 4000 | 2.0 | 200 | 0.40 | 0.00 | 1.24 | 0 | Add widget |")
        self.assertEqual(len(out), 3)
        self.assertEqual(err.strip(), "1 dispatches since 2026-09-23; implementer-sonnet=1")

    def test_safety_fallback_prices_each_model_and_counts_mixed_runs(self):
        # A Fable 5.2 reviewer whose second response came from the Opus 4.8 safety fallback.
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("r1", "2026-11-10T10:00:00Z", "code-reviewer", "Review auth"),
            result("r1", "2026-11-10T10:05:00Z", "a1"),
        ])
        lines = sub_lines("claude-fable-5-2", "2026-11-10T10:00:05Z", "2026-11-10T10:04:05Z")
        lines[1]["message"]["model"] = "claude-opus-4-8"
        jl(self.proj / SESSION / "subagents" / "agent-a1.jsonl", lines)
        out, err = self.run_report("--since", "2026-11-01", "--roles", "code-reviewer", "--tsv")
        row = dict(zip(out[0].split("\t"), out[1].split("\t")))
        self.assertEqual(row["model"], "fable-5-2+opus-4-8")
        # fable-5-2: 2.2808 + opus-4-8: 1.8005, each response priced at its own model's rates
        self.assertEqual(row["estCost"], "4.08")
        self.assertIn("; mixed-model=1", err)

    def test_zero_usage_synthetic_message_does_not_blank_cost(self):
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("t1", "2026-11-10T10:00:00Z", "implementer-sonnet", "Add widget"),
            result("t1", "2026-11-10T10:05:00Z", "a1"),
        ])
        lines = sub_lines("claude-sonnet-5-5", "2026-11-10T10:00:05Z", "2026-11-10T10:04:05Z")[:1]
        lines.append({"type": "assistant", "timestamp": "2026-11-10T10:04:10Z", "isApiErrorMessage": True,
                      "message": {"id": "m9", "model": "<synthetic>", "content": [],
                                  "usage": {"input_tokens": 0, "output_tokens": 0}}})
        jl(self.proj / SESSION / "subagents" / "agent-a1.jsonl", lines)
        out, err = self.run_report("--since", "2026-11-01", "--tsv")
        row = dict(zip(out[0].split("\t"), out[1].split("\t")))
        self.assertEqual(row["estCost"], "0.62")
        self.assertNotIn("mixed-model", err)

    def test_5_6_models_are_priced(self):
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("t1", "2026-12-22T10:00:00Z", "implementer-sonnet", "Add widget"),
            result("t1", "2026-12-22T10:05:00Z", "a1"),
            dispatch("t2", "2026-12-22T11:00:00Z", "implementer", "Add gadget"),
            result("t2", "2026-12-22T11:05:00Z", "a2"),
        ])
        self.agent("a1", "claude-sonnet-5-6", "2026-12-22T10:00:05Z", "2026-12-22T10:04:05Z")
        self.agent("a2", "claude-opus-5-6", "2026-12-22T11:00:05Z", "2026-12-22T11:04:05Z")
        out, _ = self.run_report("--since", "2026-12-01", "--tsv")
        head = out[0].split("\t")
        rows = [dict(zip(head, r.split("\t"))) for r in out[1:]]
        self.assertEqual([(r["model"], r["estCost"]) for r in rows], [("sonnet-5-6", "1.24"), ("opus-5-6", "2.48")])

    def reviews_fixture(self):
        important = "Report: 4 Important\nI1 a.py:1 bug\nI2 b.py:2 bug\nI3 c.py:3 bug\nI4 d.py:4 bug"
        disp = "Reading the report.\nDispositions: I1 fixed; I2 rejected — wrong file; I3 intentional — by design; I4 moot — superseded"
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("i1", "2026-10-20T09:00:00Z", "implementer-sonnet", "Build thing"),
            result("i1", "2026-10-20T09:05:00Z", "a0"),
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review one"),
            result("r1", "2026-10-20T10:05:00Z", "a1", important),
            say("2026-10-20T10:06:00Z", disp),
            dispatch("r2", "2026-10-20T11:00:00Z", "code-reviewer", "Review two", model="opus"),
            result("r2", "2026-10-20T11:05:00Z", "a2", "Two Important\nI1 x.py:1\nI2 y.py:2\nI1 again"),
            say("2026-10-20T11:06:00Z", "Fixing both now."),
        ])
        self.agent("a0", "claude-sonnet-5-5", "2026-10-20T09:00:05Z", "2026-10-20T09:04:05Z")
        self.agent("a1", "claude-fable-5-1", "2026-10-20T10:00:05Z", "2026-10-20T10:04:05Z")
        self.agent("a2", "claude-opus-5-5", "2026-10-20T11:00:05Z", "2026-10-20T11:04:05Z")

    def test_reviews_mode_counts_findings_and_dispositions(self):
        self.reviews_fixture()
        out, err = self.run_report("--reviews", "--tsv")
        self.assertEqual(out[0], "ts\tproject\tsession\tmodel\timportant\tfixed\trejected\tintentional\tmoot\tunproven\tunrecorded\tdesc\ttagged\treport")
        self.assertEqual(out[1:], [
            "2026-10-20 10:00\tproj-x\tabcdef12\tfable-5-1\t4\t1\t1\t1\t1\t0\t0\tReview one\tyes\t",
            "2026-10-20 11:00\tproj-x\tabcdef12\topus-5-5\t2\t0\t0\t0\t0\t0\t2\tReview two\tyes\t",
        ])
        self.assertIn("fable-5-1: reviews=1 important=4 fixed=1 rejected=1 intentional=1 moot=1 unproven=0 unrecorded=0 tagged=1 precision=25%", err)
        self.assertIn("opus-5-5: reviews=1 important=2 fixed=0 rejected=0 intentional=0 moot=0 unproven=0 unrecorded=2 tagged=1 precision=n/a", err)

    def test_reviews_mode_counts_unproven_and_lowers_precision(self):
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review unproven"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Report: 2 Important\nI1 a.py:1 bug\nI2 b.py:2 bug"),
            say("2026-10-20T10:06:00Z", "Dispositions: I1 fixed; I2 unproven — test passed at head"),
        ])
        self.agent("a1", "claude-fable-5-1", "2026-10-20T10:00:05Z", "2026-10-20T10:04:05Z")
        out, err = self.run_report("--reviews", "--tsv")
        self.assertEqual(out[1:], ["2026-10-20 10:00\tproj-x\tabcdef12\tfable-5-1\t2\t1\t0\t0\t0\t1\t0\tReview unproven\tyes\t"])
        self.assertIn("fable-5-1: reviews=1 important=2 fixed=1 rejected=0 intentional=0 moot=0 unproven=1 unrecorded=0 tagged=1 precision=50%", err)

    def test_reviews_mode_markdown_table(self):
        self.reviews_fixture()
        out, _ = self.run_report("--reviews")
        self.assertTrue(out[0].startswith("| ts | project | session | model | important |"))
        self.assertEqual(out[1], "|" + "|".join(["---"] * 14) + "|")
        self.assertEqual(len(out), 4)

    def async_fixture(self):
        report = "Review done\nI1 a.py:1 bug\nI2 b.py:2 bug"
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review async"),
            async_result("r1", "2026-10-20T10:00:02Z", "a1"),
            say("2026-10-20T10:06:00Z", "Dispositions: I1 fixed; I2 rejected - nope"),
        ])
        lines = sub_lines("claude-fable-5-1", "2026-10-20T10:00:05Z", "2026-10-20T10:04:05Z")
        draft = say("2026-10-20T10:03:00Z", "Draft: I7 and I8 and I9 maybe")
        final = say("2026-10-20T10:04:05Z", report)
        thinking = {"type": "assistant", "timestamp": "2026-10-20T10:04:06Z",
                    "message": {"content": [{"type": "thinking", "thinking": "I5"}]}}
        # The report is the text-bearing line with the latest timestamp, wherever it sits in the file.
        jl(self.proj / SESSION / "subagents" / "agent-a1.jsonl", [lines[0], final, draft, thinking, lines[1]])

    def test_reviews_mode_reads_report_of_background_dispatch(self):
        self.async_fixture()
        out, err = self.run_report("--reviews", "--tsv")
        self.assertEqual(out[1:], ["2026-10-20 10:00\tproj-x\tabcdef12\tfable-5-1\t2\t1\t1\t0\t0\t0\t0\tReview async\tyes\t"])
        self.assertIn("fable-5-1: reviews=1 important=2 fixed=1 rejected=1 intentional=0 moot=0 unproven=0 unrecorded=0 tagged=1 precision=50%", err)

    def test_reviews_mode_async_without_subagent_transcript_counts_zero(self):
        self.async_fixture()
        (self.proj / SESSION / "subagents" / "agent-a1.jsonl").unlink()
        out, _ = self.run_report("--reviews", "--tsv")
        self.assertEqual(out[1].split("\t")[4], "0")

    def test_reviews_mode_prefers_subagent_handback_over_interim_text(self):
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review handback"),
            async_result("r1", "2026-10-20T10:00:02Z", "a1"),
        ])
        lines = sub_lines("claude-fable-5-1", "2026-10-20T10:00:05Z", "2026-10-20T10:04:05Z")
        handback = {"type": "assistant", "timestamp": "2026-10-20T10:04:00Z", "message": {"content": [
            {"type": "tool_use", "id": "h1", "name": "SubagentHandback",
             "input": {"message": "Final report\nI1 a.py:1 bug\nI2 b.py:2 bug"}}]}}
        delivered = {"type": "user", "timestamp": "2026-10-20T10:04:01Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "h1", "content": '{"success":true,"message":"Report delivered to your caller."}'}]}}
        # Interim text before the handback, and a closing line after it: the handback message is the report.
        jl(self.proj / SESSION / "subagents" / "agent-a1.jsonl",
           [lines[0], say("2026-10-20T10:03:00Z", "One more check before I write up: I9"), handback, delivered,
            say("2026-10-20T10:04:05Z", "Done.")])
        dest = self.home / "reports"
        out, _ = self.run_report("--reviews", "--tsv", "--reports", str(dest))
        self.assertEqual(out[1].split("\t")[4], "2")
        saved = (dest / out[1].split("\t")[-1]).read_text(encoding="utf-8")
        self.assertIn("Final report", saved)
        self.assertNotIn("One more check", saved)

    def handback_review(self, report):
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review counts"),
            async_result("r1", "2026-10-20T10:00:02Z", "a1"),
            say("2026-10-20T10:06:00Z", "Dispositions: I1 fixed; I2 rejected - nope"),
        ])
        lines = sub_lines("claude-fable-5-1", "2026-10-20T10:00:05Z", "2026-10-20T10:04:05Z")
        handback = {"type": "assistant", "timestamp": "2026-10-20T10:04:00Z", "message": {"content": [
            {"type": "tool_use", "id": "h1", "name": "SubagentHandback", "input": {"message": report}}]}}
        jl(self.proj / SESSION / "subagents" / "agent-a1.jsonl", [lines[0], handback, lines[1]])

    def test_reviews_mode_reads_important_from_counts_line(self):
        findings = "\n\n**Important 1 — a.py:1 bug**\n**Important 2 — b.py:2 bug**\nNit 1 — c"
        cases = [
            ("**Counts: Important 2 · Nit 3 · Pre-existing 0.**" + findings, "2"),
            ("Counts: Important 0 / Nit 3 / Pre-existing 0", "0"),
            ("— Important: 0, Nit: 3, Pre-existing: 0.", "0"),
            ("**統計：Important 1 · Nit 3 · Pre-existing 0**", "1"),
            ("**計數:Important 0 · Nit 3 · Pre-existing 2**", "0"),
            ("Counts: Important 2 · Nit 0\nsee also I7 in the notes", "2"),  # the counts line wins over I<n> ids
        ]
        for report, expected in cases:
            with self.subTest(report=report):
                self.handback_review(report)
                out, _ = self.run_report("--reviews", "--tsv")
                cells = out[1].split("\t")
                self.assertEqual((cells[4], cells[12]), (expected, "yes"))

    def test_reviews_mode_counts_line_dispositions_are_recorded(self):
        self.handback_review("Counts: Important 2 · Nit 0 · Pre-existing 0")
        out, err = self.run_report("--reviews", "--tsv")
        self.assertEqual(out[1].split("\t")[4:11], ["2", "1", "1", "0", "0", "0", "0"])
        self.assertIn("tagged=1 precision=50%", err)

    def test_reviews_mode_untagged_report_is_not_zero_findings(self):
        self.handback_review("Verdict: PASS. Nothing blocking.")
        out, err = self.run_report("--reviews", "--tsv")
        cells = out[1].split("\t")
        self.assertEqual((cells[4], cells[12]), ("0", "no"))
        self.assertIn("reviews=1 important=0", err)
        self.assertIn("tagged=0 precision=n/a", err)

    def test_reports_option_writes_redacted_reports(self):
        # r1: synchronous, planted token in the tool_result; r2: background, report only in the subagent transcript.
        important = "Report: 1 Important\nI1 a.py:1 bug\ntoken ghp_abcdefghijklmnop1234"
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review one"),
            result("r1", "2026-10-20T10:05:00Z", "a1", important),
            dispatch("r2", "2026-10-20T11:00:00Z", "code-reviewer", "Review two"),
            async_result("r2", "2026-10-20T11:00:02Z", "a2"),
        ])
        self.agent("a1", "claude-fable-5-1", "2026-10-20T10:00:05Z", "2026-10-20T10:04:05Z")
        a2 = sub_lines("claude-opus-5-5", "2026-10-20T11:00:05Z", "2026-10-20T11:04:05Z")
        jl(self.proj / SESSION / "subagents" / "agent-a2.jsonl", [a2[0], say("2026-10-20T11:04:05Z", "Async report\nI1 x\nI2 y"), a2[1]])
        dest = self.home / "out" / "reports"
        out, err = self.run_report("--reviews", "--tsv", "--reports", str(dest))
        names = sorted(f.name for f in dest.iterdir())
        self.assertEqual(names, ["20261020-1000-abcdef12-a1.md", "20261020-1100-abcdef12-a2.md"])
        self.assertEqual([l.split("\t")[-1] for l in out[1:]], names)
        self.assertEqual([l.split("\t")[4] for l in out[1:]], ["1", "2"])
        first = (dest / names[0]).read_text(encoding="utf-8")
        self.assertIn("I1 a.py:1 bug", first)
        self.assertIn("token [REDACTED]", first)
        self.assertNotIn("ghp_", first)
        self.assertIn("Async report", (dest / names[1]).read_text(encoding="utf-8"))
        # A second run does not overwrite existing files: it warns and leaves the column empty.
        (dest / names[0]).write_text("mine", encoding="utf-8")
        out, err = self.run_report("--reviews", "--tsv", "--reports", str(dest))
        self.assertEqual((dest / names[0]).read_text(encoding="utf-8"), "mine")
        self.assertIn(names[0], err)
        self.assertEqual([l.split("\t")[-1] for l in out[1:]], ["", ""])

    def late_lines(self, lines):
        jl(self.proj / f"{SESSION}.jsonl", lines)
        out, _ = self.run_report("--reviews", "--tsv")
        return [l.split("\t")[4:11] for l in out[1:]]  # important, five outcomes, unrecorded

    def test_dispositions_after_a_re_review_go_to_the_review_they_answer(self):
        rows = self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Counts: Important 2 · Nit 0"),
            say("2026-10-20T10:10:00Z", "Fixing both."),
            dispatch("r2", "2026-10-20T11:00:00Z", "code-reviewer", "Re-review"),
            result("r2", "2026-10-20T11:05:00Z", "a2", "Counts: Important 0 · Nit 0"),
            say("2026-10-20T11:06:00Z", "Dispositions: I1 fixed; I2 fixed"),
        ])
        self.assertEqual(rows, [["2", "2", "0", "0", "0", "0", "0"], ["0", "0", "0", "0", "0", "0", "0"]])

    def test_each_dispositions_line_goes_to_the_review_it_records_most_for(self):
        rows = self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review A"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Counts: Important 2 · Nit 0"),
            dispatch("r2", "2026-10-20T11:00:00Z", "code-reviewer", "Review B"),
            result("r2", "2026-10-20T11:05:00Z", "a2", "Counts: Important 1 · Nit 0"),
            say("2026-10-20T11:06:00Z", "Dispositions: I1 fixed; I2 fixed"),
            say("2026-10-20T11:07:00Z", "Dispositions: I1 rejected — wrong file"),
        ])
        self.assertEqual(rows, [["2", "2", "0", "0", "0", "0", "0"], ["1", "0", "1", "0", "0", "0", "0"]])

    def test_a_tie_goes_to_the_latest_review_and_leaves_the_earlier_unrecorded(self):
        rows = self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review A"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Counts: Important 1 · Nit 0"),
            dispatch("r2", "2026-10-21T10:00:00Z", "code-reviewer", "Review B"),
            result("r2", "2026-10-21T10:05:00Z", "a2", "Counts: Important 1 · Nit 0"),
            say("2026-10-21T10:06:00Z", "Dispositions: I1 fixed"),
        ])
        self.assertEqual(rows, [["1", "0", "0", "0", "0", "0", "1"], ["1", "1", "0", "0", "0", "0", "0"]])

    def test_a_line_directly_after_its_review_is_unchanged(self):
        rows = self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review A"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Counts: Important 2 · Nit 0"),
            say("2026-10-20T10:06:00Z", "Dispositions: I1 fixed; I2 rejected — no"),
            dispatch("r2", "2026-10-20T11:00:00Z", "code-reviewer", "Review B"),
            result("r2", "2026-10-20T11:05:00Z", "a2", "Counts: Important 1 · Nit 0"),
            say("2026-10-20T11:06:00Z", "Dispositions: I1 fixed"),
        ])
        self.assertEqual(rows, [["2", "1", "1", "0", "0", "0", "0"], ["1", "1", "0", "0", "0", "0", "0"]])

    def test_a_line_with_no_candidate_review_falls_back_to_the_latest_review(self):
        rows = self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Counts: Important 0 · Nit 0"),
            say("2026-10-20T10:06:00Z", "Dispositions: I1 fixed"),
        ])
        self.assertEqual(rows, [["0", "1", "0", "0", "0", "0", "0"]])

    def test_a_late_line_reaches_a_review_before_the_since_window(self):
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Counts: Important 2 · Nit 0"),
            dispatch("r2", "2026-10-22T11:00:00Z", "code-reviewer", "Re-review"),
            result("r2", "2026-10-22T11:05:00Z", "a2", "Counts: Important 0 · Nit 0"),
            say("2026-10-22T11:06:00Z", "Dispositions: I1 fixed; I2 fixed"),
        ])
        out, _ = self.run_report("--reviews", "--tsv", "--until", "2026-10-20")
        self.assertEqual([l.split("\t")[4:11] for l in out[1:]], [["2", "2", "0", "0", "0", "0", "0"]])
        out, _ = self.run_report("--reviews", "--tsv", "--since", "2026-10-21")
        self.assertEqual([l.split("\t")[4:11] for l in out[1:]], [["0", "0", "0", "0", "0", "0", "0"]])

    def one_review(self, line, report="Counts: Important 3 · Nit 0"):
        return self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review"),
            result("r1", "2026-10-20T10:05:00Z", "a1", report),
            say("2026-10-20T10:06:00Z", line),
        ])

    def test_a_strict_line_parses_as_before(self):
        line = "Dispositions: I1 fixed; I2 rejected — wrong file; I3 intentional — by design (see ADR); I4 moot"
        self.assertEqual(self.one_review(line, "Counts: Important 4 · Nit 0"), [["4", "1", "1", "1", "1", "0", "0"]])

    def test_a_dispositions_word_inside_a_sentence_is_not_a_line(self):
        self.assertEqual(self.one_review("See the Dispositions: I1 fixed; I2 fixed; I3 fixed"), [["3", "0", "0", "0", "0", "0", "3"]])

    def test_a_list_item_or_bold_line_counts(self):
        for prefix in ("- Dispositions:", "* Dispositions:", "  - Dispositions:", "**Dispositions:**", "**Dispositions**:", "- **Dispositions:**"):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.one_review(prefix + " I1 fixed; I2 rejected; I3 moot"), [["3", "1", "1", "0", "1", "0", "0"]])

    def test_entries_may_be_separated_by_a_full_width_semicolon(self):
        self.assertEqual(self.one_review("Dispositions: I1 fixed；I2 rejected；I3 moot"), [["3", "1", "1", "0", "1", "0", "0"]])

    def test_an_entry_may_carry_a_prefix_before_its_id(self):
        line = "Dispositions: #88 I1 fixed；cr I2 rejected — why; arch I3 intentional"
        self.assertEqual(self.one_review(line), [["3", "1", "1", "1", "0", "0", "0"]])

    def test_a_blanket_entry_covers_every_important_id_of_the_review(self):
        for entry in ("all fixed", "all Important fixed", "全 fixed", "全部 fixed", "All Fixed — merged"):
            with self.subTest(entry=entry):
                self.assertEqual(self.one_review("Dispositions: " + entry), [["3", "3", "0", "0", "0", "0", "0"]])

    def test_a_blanket_entry_uses_the_ids_in_a_report_without_a_counts_line(self):
        self.assertEqual(self.one_review("Dispositions: all moot", "I1 a.py:1 bug\nI2 b.py:2 bug"), [["2", "0", "0", "0", "2", "0", "0"]])

    def test_explicit_entries_win_over_a_blanket(self):
        self.assertEqual(self.one_review("Dispositions: all fixed; I2 rejected — wrong file"), [["3", "2", "1", "0", "0", "0", "0"]])

    def test_a_range_expands_to_its_ids(self):
        for dash in ("-", "–"):
            with self.subTest(dash=dash):
                self.assertEqual(self.one_review(f"Dispositions: I1{dash}I2 fixed; I3 moot"), [["3", "2", "0", "0", "1", "0", "0"]])

    def test_a_role_prefix_may_carry_digits_but_never_looks_like_an_id(self):  # #174
        self.assertEqual(self.one_review("Dispositions: R2-I1 fixed; R2-I2 rejected; AR2-I3 moot"), [["3", "1", "1", "0", "1", "0", "0"]])
        for line in ("Dispositions: I1-I2fixed", "Dispositions: CR-I1-I2 fixed", "Dispositions: I1(x)-I2 fixed", "Dispositions: R２-I1 fixed"):
            with self.subTest(line=line):
                self.assertEqual(self.one_review(line), [["3", "0", "0", "0", "0", "0", "3"]])
        self.assertEqual(self.one_review("Dispositions: I1-I2 fixed"), [["3", "2", "0", "0", "0", "0", "1"]])

    def test_a_list_item_may_name_its_review_before_the_word(self):  # #174
        for line in ("- Re-review run fix — Dispositions: I1 fixed; I2 fixed; I3 fixed", "* **Re-review** – **Dispositions:** I1 fixed; I2 fixed; I3 fixed",
                     "- 😀 fix\u3000—\u3000Dispositions: I1 fixed; I2 fixed; I3 fixed", "- " + "ab " * 3000 + "— Dispositions: I1 fixed; I2 fixed; I3 fixed"):
            with self.subTest(line=line[:40]):
                self.assertEqual(self.one_review(line), [["3", "3", "0", "0", "0", "0", "0"]])
        for line in ("Re-review run fix — Dispositions: I1 fixed", "- Re-review run fix - Dispositions: I1 fixed", "- fix—Dispositions: I1 fixed",
                     "- `fix` — Dispositions: I1 fixed", "- fix; run — Dispositions: I1 fixed", "- — Dispositions: I1 fixed",
                     "- " + "a" * 5000 + "— Dispositions: I1 fixed", "* 複審 0 個 Important。Dispositions: I1 fixed", "I1 is done, Dispositions: I1 fixed"):
            with self.subTest(line=line[:40]):
                self.assertEqual(self.one_review(line), [["3", "0", "0", "0", "0", "0", "3"]])

    def test_a_list_item_is_read_from_its_first_head(self):  # #174: a review name is tried only without one
        self.assertEqual(self.one_review("- Dispositions: I1 rejected — Dispositions: is the word; I2 fixed; I3 fixed"), [["3", "2", "1", "0", "0", "0", "0"]])
        for line in ("- round 2 — menu fix — Dispositions: I1 fixed; I2 fixed; I3 fixed", "- Dispositions for round 2 — Dispositions: I1 fixed; I2 fixed; I3 fixed"):
            with self.subTest(line=line):
                self.assertEqual(self.one_review(line), [["3", "3", "0", "0", "0", "0", "0"]])

    def test_a_head_label_may_nest_one_level_of_parentheses(self):  # #174
        for line in ("Dispositions（Re-review fix diff (code)）: I1 fixed（note）; I2 fixed", "Dispositions(a (b)): I1 fixed; I2 fixed",
                     "Dispositions(a （b）): I1 fixed; I2 fixed"):
            with self.subTest(line=line):
                self.assertEqual(self.one_review(line, "Counts: Important 2 · Nit 0"), [["2", "2", "0", "0", "0", "0", "0"]])
        self.assertEqual(self.one_review("Dispositions(a (b (c))): I1 fixed", "Counts: Important 2 · Nit 0"), [["2", "0", "0", "0", "0", "0", "2"]])

    def test_backticks_around_a_line_or_its_head_are_read_unless_it_is_a_list_item(self):  # #174
        for line in ("`Dispositions: I1 fixed; I2 fixed`", "`Dispositions:` code-review I1 fixed; I2 fixed。", "  `**Dispositions:**` I1 fixed; I2 fixed"):
            with self.subTest(line=line):
                self.assertEqual(self.one_review(line, "Counts: Important 2 · Nit 0"), [["2", "2", "0", "0", "0", "0", "0"]])
        for line in ("- `Dispositions: I1 fixed; I2 fixed`", "* `Dispositions:` I1 fixed; I2 fixed"):
            with self.subTest(line=line):
                self.assertEqual(self.one_review(line, "Counts: Important 2 · Nit 0"), [["2", "0", "0", "0", "0", "0", "2"]])

    def test_a_spaced_middle_dot_separates_entries_like_a_semicolon(self):  # #174
        line = "Dispositions: round 2 I1 fixed; I2 fixed; I3 intentional — reason · round 3 I1 fixed; I2 fixed · round 4 I1 fixed"
        rows = self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review A"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Counts: Important 3 · Nit 0"),
            dispatch("r2", "2026-10-20T10:10:00Z", "code-reviewer", "Review B"),
            result("r2", "2026-10-20T10:15:00Z", "a2", "Counts: Important 2 · Nit 0"),
            dispatch("r3", "2026-10-20T10:20:00Z", "code-reviewer", "Review C"),
            result("r3", "2026-10-20T10:25:00Z", "a3", "Counts: Important 1 · Nit 0"),
            say("2026-10-20T10:26:00Z", line),
        ])
        self.assertEqual(rows, [["3", "2", "0", "1", "0", "0", "0"], ["2", "2", "0", "0", "0", "0", "0"], ["1", "1", "0", "0", "0", "0", "0"]])
        self.assertEqual(self.one_review("Dispositions: I1 fixed·I2 fixed; I3 moot"), [["3", "1", "0", "0", "1", "0", "1"]])

    def test_a_blanket_line_goes_to_the_review_with_findings(self):
        rows = self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Counts: Important 2 · Nit 0"),
            dispatch("r2", "2026-10-20T11:00:00Z", "code-reviewer", "Re-review"),
            result("r2", "2026-10-20T11:05:00Z", "a2", "Counts: Important 0 · Nit 0"),
            say("2026-10-20T11:06:00Z", "**Dispositions:** all fixed"),
        ])
        self.assertEqual(rows, [["2", "2", "0", "0", "0", "0", "0"], ["0", "0", "0", "0", "0", "0", "0"]])

    def test_a_full_width_line_with_a_label_counts(self):
        line = "Dispositions（T1177 code）：I1 fixed；I2 fixed。"
        self.assertEqual(self.one_review(line, "Counts: Important 2 · Nit 0"), [["2", "2", "0", "0", "0", "0", "0"]])

    def two_reviews(self, line, important_a=1, important_b=1):
        return self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Code review"),
            result("r1", "2026-10-20T10:05:00Z", "a1", f"Counts: Important {important_a} · Nit 0"),
            dispatch("r2", "2026-10-20T10:10:00Z", "code-reviewer", "Architecture review"),
            result("r2", "2026-10-20T10:15:00Z", "a2", f"Counts: Important {important_b} · Nit 0"),
            say("2026-10-20T10:16:00Z", line),
        ])

    def test_role_prefixed_ids_on_one_line_answer_both_reviews(self):
        rows = self.two_reviews("Dispositions: CR-I1 fixed; AR-I1 fixed")
        self.assertEqual(rows, [["1", "1", "0", "0", "0", "0", "0"], ["1", "1", "0", "0", "0", "0", "0"]])

    def test_labels_after_ids_and_a_repeated_id_credit_each_review(self):
        rows = self.two_reviews("Dispositions: I1(Alpha login)fixed; I2(Beta)fixed; I3(x)fixed; 複審 I1(y)fixed", 3, 1)
        self.assertEqual(rows, [["3", "3", "0", "0", "0", "0", "0"], ["1", "1", "0", "0", "0", "0", "0"]])

    def test_a_second_dispositions_line_in_one_text_block_counts(self):
        rows = self.two_reviews("Dispositions: I1 fixed\nThe next one is for the first review.\nDispositions: I1 rejected — wrong file")
        self.assertEqual(rows, [["1", "0", "1", "0", "0", "0", "0"], ["1", "1", "0", "0", "0", "0", "0"]])

    def test_a_prose_bullet_is_not_a_dispositions_line(self):
        rows = self.late_lines([
            dispatch("r1", "2026-10-20T10:00:00Z", "code-reviewer", "Review"),
            result("r1", "2026-10-20T10:05:00Z", "a1", "Counts: Important 1 · Nit 0"),
            say("2026-10-20T10:06:00Z", "- **Dispositions**: you were right, it's done"),
            say("2026-10-20T10:07:00Z", "Dispositions: I1 fixed"),
        ])
        self.assertEqual(rows, [["1", "1", "0", "0", "0", "0", "0"]])

    def test_ids_above_the_reviews_important_count_are_not_counted(self):
        self.assertEqual(self.one_review("Dispositions: I1 fixed; I2 rejected; I3 fixed", "Counts: Important 2 · Nit 0"),
                         [["2", "1", "1", "0", "0", "0", "0"]])

    def test_config_dir_overrides_the_default_transcripts_root(self):
        config = self.home / "alt-config"
        jl(config / "projects" / PROJECT / f"{SESSION}.jsonl", [
            dispatch("t1", "2026-10-20T10:00:00Z", "implementer-sonnet", "Add widget"),
            result("t1", "2026-10-20T10:07:00Z", "a1"),
        ])
        out, _ = self.run_report("--tsv", config_dir=config)
        self.assertEqual(len(out), 2)
        self.assertTrue(out[1].endswith("Add widget"))
        # Without the variable the default ~/.claude/projects is read.
        jl(self.proj / f"{SESSION}.jsonl", [
            dispatch("t2", "2026-10-20T10:00:00Z", "implementer-sonnet", "Default root"),
            result("t2", "2026-10-20T10:07:00Z", "a1"),
        ])
        out, _ = self.run_report("--tsv")
        self.assertEqual(len(out), 2)
        self.assertTrue(out[1].endswith("Default root"))


if __name__ == "__main__":
    unittest.main()
