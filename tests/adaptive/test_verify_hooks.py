import copy
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
import install  # noqa: E402

TOOL = REPO / "tools" / "verify_hooks.py"
# As tests/adaptive/_support.py: PROVOST_TEST_BASH picks another bash (e.g. a non-default Git for Windows install).
BASH = (os.environ.get("PROVOST_TEST_BASH")
        or ("C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else shutil.which("bash")))

# Stands in for `claude -p`: runs the SessionStart hooks of a new session (as Claude Code does), logs how it was called and replays the events of FAKE_SCENARIO for the kind of call
# (start: --session-id; compact: --resume with /compact; answer: any other --resume; new: neither).
# __MARKER__ and __WORK__ are the `next` and work_id of the card the tool wrote to card.json beside the settings file.
FAKE_CLAUDE = r"""
import json, os, sys, uuid
args = sys.argv[1:]
if args == ["--version"]:
    print("9.9.9 (Claude Code)")
    sys.exit(0)
prompt = sys.stdin.read()
scenario = json.load(open(os.environ["FAKE_SCENARIO"], encoding="utf-8"))
settings = args[args.index("--settings") + 1]
resume = args[args.index("--resume") + 1] if "--resume" in args else None
sid = resume or (args[args.index("--session-id") + 1] if "--session-id" in args else str(uuid.uuid4()))
kind = ("compact" if prompt.strip() == "/compact" else "answer") if resume else ("start" if "--session-id" in args else "new")
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"kind": kind, "args": args, "prompt": prompt, "env": dict(os.environ), "cwd": os.getcwd(),
                          "settings": json.load(open(settings, encoding="utf-8"))}) + "\n")
step = scenario[kind]
if kind in ("start", "new"):  # Claude Code runs the SessionStart hooks, which bind the session for `record`
    import subprocess
    for group in json.load(open(settings, encoding="utf-8"))["hooks"]["SessionStart"]:
        for entry in group["hooks"]:
            subprocess.run([os.environ["FAKE_BASH"], entry["command"].split('"')[1]], cwd=os.getcwd(), capture_output=True,
                           input=json.dumps({"hook_event_name": "SessionStart", "source": "startup", "session_id": sid,
                                             "cwd": os.getcwd()}), text=True)
if step.get("compaction"):
    d = os.path.join(os.environ["PROVOST_HOME"], "handoffs", "v2", "repos", "r", "sessions", "s")
    os.makedirs(d, exist_ok=True)
    json.dump({"observed": True, "session_id": sid}, open(os.path.join(d, "compaction.json"), "w"))
card = json.load(open(os.path.join(os.path.dirname(settings), "card.json"), encoding="utf-8"))
text = json.dumps(step.get("events", [])).replace("__MARKER__", card["next"]).replace("__WORK__", card["work_id"])
print("not json, skipped by the tool")
for event in json.loads(text):
    print(json.dumps(event))
sys.stderr.write(step.get("stderr", ""))
sys.exit(step.get("exit", 0))
"""


def force_remove(path):
    def retry(func, name, *_):  # git's object files are read-only on Windows
        os.chmod(name, stat.S_IWRITE)
        func(name)
    shutil.rmtree(path, **({"onexc": retry} if sys.version_info >= (3, 12) else {"onerror": retry}))


def hook(event, name=None, code=0, output="", outcome="success"):
    return {"type": "system", "subtype": "hook_response", "hook_event": event, "hook_name": name or event,
            "output": output, "exit_code": code, "outcome": outcome}


def result(cost=0.002, is_error=False, text="OK"):
    return {"type": "result", "subtype": "success", "is_error": is_error, "total_cost_usd": cost, "result": text}


def stops():
    return [hook("Stop"), hook("Stop", code=1, outcome="cancelled")]  # the async native-event is cancelled at exit


def scenario():
    return {
        "start": {"events": [hook("SessionStart", "SessionStart:startup"), hook("UserPromptSubmit"), *stops(), result()]},
        "compact": {"compaction": True, "events": [
            {"type": "system", "subtype": "compact_boundary"},
            hook("SessionStart", "SessionStart:compact", output='{"next": "__MARKER__"}'), result(text="")]},
        "answer": {"events": [
            hook("SessionStart", "SessionStart:resume", output='{"next": "__MARKER__"}'), hook("UserPromptSubmit"),
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "The next step is __MARKER__"}]}},
            *stops(), result(text="The next step is __MARKER__")]},
        "new": {"events": [
            hook("SessionStart", "SessionStart:startup", output="Joinable works:\n- __WORK__ [building]"),
            hook("UserPromptSubmit"), *stops(), result()]},
    }


class VerifyHooksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="provost-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # TMPDIR of the tool, what is left in it is what it did not clean up; short, as the store paths are long
        self.tmp = Path(tempfile.mkdtemp(prefix="pvt-"))
        self.addCleanup(force_remove, self.tmp)
        self.stub = self.root / "claude.py"
        self.stub.write_text(FAKE_CLAUDE, encoding="utf-8")
        self.log = self.root / "calls.jsonl"

    def run_tool(self, sc=None, *extra, env=None, claude=None):
        (self.root / "scenario.json").write_text(json.dumps(sc or scenario()), encoding="utf-8")
        child = dict(os.environ, FAKE_BASH=BASH, FAKE_SCENARIO=str(self.root / "scenario.json"), FAKE_LOG=str(self.log),
                     TMP=str(self.tmp), TEMP=str(self.tmp), TMPDIR=str(self.tmp))
        child.update(env or {})
        return subprocess.run([sys.executable, str(TOOL), "--claude", str(claude or self.stub), *extra], env=child,
                              capture_output=True, text=True, encoding="utf-8", timeout=180)

    def steps(self, run):
        return {name: status for status, name in re.findall(r"^(PASS|FAIL|SKIP) (\S+)", run.stdout, re.M)}

    def calls(self):
        calls, lines = [], self.log.read_text(encoding="utf-8").splitlines()
        for line in lines:
            try:
                calls.append(json.loads(line))
            except ValueError as error:  # name the line by its start only: the whole one holds the environment
                self.fail(f"call log: {error}; lines (length, start): {[(len(x), x[:40]) for x in lines]}")
        return calls

    def left(self):
        return list(self.tmp.iterdir())

    def test_all_pass_removes_the_temp_folder(self):
        run = self.run_tool()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.steps(run), {"start": "PASS", "record": "PASS", "compact": "PASS", "answer": "PASS",
                                           "new-session": "PASS"})
        self.assertIn("9.9.9 (Claude Code)", run.stdout)
        self.assertIn("NOT checked", run.stdout.splitlines()[-1])  # the acceptance gate's block
        self.assertEqual(self.left(), [])

    def test_keep_leaves_the_folder_with_the_streams(self):
        run = self.run_tool(None, "--keep")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        (kept,) = self.left()
        self.assertIn(str(kept), run.stdout)
        self.assertTrue(list(kept.glob("*.jsonl")))

    def test_marker_missing_after_compact_fails_compact_and_skips_answer(self):
        sc = scenario()
        sc["compact"]["events"][1] = hook("SessionStart", "SessionStart:compact", output="{}")
        run = self.run_tool(sc)
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        steps = self.steps(run)
        self.assertEqual((steps["compact"], steps["answer"], steps["new-session"]), ("FAIL", "SKIP", "PASS"))
        self.assertRegex(run.stdout, r"FAIL compact - .*marker")
        (kept,) = self.left()  # a failed run keeps its folder and says where
        self.assertIn(str(kept), run.stdout)

    def test_compact_needs_the_boundary_and_compaction_json(self):
        sc = scenario()
        sc["compact"]["compaction"] = False
        del sc["compact"]["events"][0]
        run = self.run_tool(sc)
        self.assertEqual(run.returncode, 1)
        self.assertRegex(run.stdout, r"FAIL compact - .*compact_boundary")
        self.assertRegex(run.stdout, r"FAIL compact - .*compaction\.json")

    def test_answer_without_the_marker_fails(self):
        sc = scenario()
        sc["answer"]["events"] = [hook("SessionStart", "SessionStart:resume"), hook("UserPromptSubmit"), *stops(),
                                  result(text="I have no next step.")]
        run = self.run_tool(sc)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(self.steps(run)["answer"], "FAIL")

    def test_hook_exit_non_zero_fails_start(self):
        for events in ([hook("SessionStart", "SessionStart:startup", code=1, outcome="error"), hook("UserPromptSubmit"),
                         *stops(), result()],
                       [hook("SessionStart", "SessionStart:startup"), hook("UserPromptSubmit"),
                        hook("Stop", code=2, outcome="blocking"), result()]):
            with self.subTest(events=events[0]["exit_code"]):
                sc = scenario()
                sc["start"]["events"] = events
                run = self.run_tool(sc)
                self.assertEqual(run.returncode, 1)
                self.assertEqual(self.steps(run)["start"], "FAIL")

    def test_missing_sync_stop_fails_start(self):
        sc = scenario()
        sc["start"]["events"] = [hook("SessionStart", "SessionStart:startup"), hook("UserPromptSubmit"),
                                 hook("Stop", code=1, outcome="cancelled"), result()]
        run = self.run_tool(sc)
        self.assertEqual(run.returncode, 1)
        self.assertRegex(run.stdout, r"FAIL start - .*Stop")

    def test_new_session_that_leaks_the_marker_or_misses_the_work_fails(self):
        for output in ('Joinable works:\n- __WORK__ [building]\nnext: __MARKER__', "Joinable works:\n- other"):
            with self.subTest(output=output):
                sc = scenario()
                sc["new"]["events"][0] = hook("SessionStart", "SessionStart:startup", output=output)
                run = self.run_tool(sc)
                self.assertEqual(run.returncode, 1)
                self.assertEqual(self.steps(run)["new-session"], "FAIL")
                self.assertEqual(self.steps(run)["answer"], "PASS")

    def test_login_or_api_error_is_could_not_run_not_a_broken_hook(self):
        for step in ({"events": [result(is_error=True, text="Not logged in")]},
                     {"events": [], "exit": 1, "stderr": "boom"}):
            with self.subTest(step=step):
                sc = scenario()
                sc["start"] = step
                run = self.run_tool(sc)
                self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
                self.assertNotIn("FAIL", run.stdout)

    def test_missing_claude_or_hooks_dir_is_could_not_run(self):
        self.assertEqual(self.run_tool(claude=self.root / "nope.py").returncode, 2)
        self.assertEqual(self.run_tool(None, "--hooks", str(self.root / "no-hooks")).returncode, 2)

    def test_child_environment_and_settings_file(self):
        drop = ("CLAUDECODE", "CLAUDE_JOB_DIR", "CLAUDE_EFFORT", "CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE",
                "CLAUDE_CODE_PLUGIN_DIRS", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_CHILD_X",
                "PROVOST_HANDOFF_HOME")
        handoff = self.root / "real-store"
        env = {name: "x" for name in drop}
        env.update(CLAUDE_CONFIG_DIR=str(self.root / "cfg"), PROVOST_HANDOFF_HOME=str(handoff),
                   PROVOST_HOME=str(self.root / "real-home"), PROVOST_CONFIG=str(self.root / "real.json"))
        run = self.run_tool(None, env=env)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        calls = self.calls()
        self.assertEqual(sorted(c["kind"] for c in calls), ["answer", "compact", "new", "start"])
        for call in calls:
            for name in drop:
                self.assertNotIn(name, call["env"])
            self.assertEqual(call["env"]["CLAUDE_CONFIG_DIR"], str(self.root / "cfg"))
            self.assertNotEqual(call["env"]["PROVOST_HOME"], str(self.root / "real-home"))
            self.assertTrue(call["env"]["PROVOST_CONFIG"].startswith(call["env"]["PROVOST_HOME"]))
            self.assertEqual(call["env"]["PYTHONDONTWRITEBYTECODE"], "1")
            for flag in ("--setting-sources", "--strict-mcp-config", "--include-hook-events", "--max-budget-usd"):
                self.assertIn(flag, call["args"])
            self.assertNotIn("--no-session-persistence", call["args"])
            self.assertNotIn("--dangerously-skip-permissions", call["args"])
        self.assertFalse((self.root / "real-store").exists() or (self.root / "real-home").exists())
        # the settings file holds exactly the REGISTRATIONS hooks, run as install.py registers them
        settings = calls[0]["settings"]
        self.assertEqual(list(settings), ["hooks"])
        found = []
        for event, groups in settings["hooks"].items():
            for group in groups:
                for entry in group["hooks"]:
                    found.append((event, group.get("matcher"), entry["command"],
                                  {k: v for k, v in entry.items() if k not in ("type", "command")}))
        expected = [(event, matcher, f'bash "{(REPO / "hooks" / name).as_posix()}"', extra)
                    for event, matcher, name, extra in install.REGISTRATIONS]
        self.assertEqual(sorted(found, key=repr), sorted(expected, key=repr))

    def test_installed_takes_the_hooks_from_the_config_dir(self):
        runtime = self.root / "cfg" / install.RUNTIME
        shutil.copytree(REPO / "hooks", runtime / "hooks", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(REPO / "scripts", runtime / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        run = self.run_tool(None, "--installed", env={"CLAUDE_CONFIG_DIR": str(self.root / "cfg")})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        commands = [e["command"] for groups in self.calls()[0]["settings"]["hooks"].values()
                    for g in groups for e in g["hooks"]]
        self.assertTrue(all((runtime / "hooks").as_posix() in c for c in commands), commands)
        self.assertIn("installed", run.stdout.splitlines()[-2])

    def test_a_hooks_dir_without_a_working_runtime_fails_record(self):
        hooks = self.root / "hooks"
        shutil.copytree(REPO / "hooks", hooks, ignore=shutil.ignore_patterns("__pycache__"))
        run = self.run_tool(None, "--hooks", str(hooks))  # no scripts/ beside it
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        steps = self.steps(run)
        self.assertEqual((steps["record"], steps["compact"], steps["answer"], steps["new-session"]),
                         ("FAIL", "SKIP", "SKIP", "SKIP"))


if __name__ == "__main__":
    unittest.main()
