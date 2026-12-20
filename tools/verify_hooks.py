#!/usr/bin/env python3
"""Run Provost's hooks under the real Claude Code (`claude -p`) and say PASS or FAIL per step.

python tools/verify_hooks.py [--installed | --hooks DIR] [--claude PATH] [--model MODEL] [--keep]

Run it by hand before an install or after a Claude Code update, so a changed hook event or payload is noticed.
Never in CI: it needs a login and spends quota (about 0.01 USD on Haiku). Claude Code ignores your user settings
(--setting-sources "") and loads only the hooks of install.REGISTRATIONS, taken from this repository's hooks/
(--installed: the installed runtime, read-only; --hooks DIR: any hooks dir that has scripts/ beside it).
PROVOST_HOME points to a temp folder, so your real handoff store is never touched. Steps: start, record,
compact, answer, new-session; a failed step makes the steps that depend on it SKIP.
Exit 0 all pass, 1 a step failed, 2 could not run (claude missing or not logged in, API error, timeout).
On a pass the temp folder is deleted; otherwise (or with --keep) it stays, with the saved stream files.
Stdlib only; it never reads or prints credentials or the environment.
"""
import argparse
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import install  # noqa: E402  (REGISTRATIONS and DEFAULT_CONFIG: a registration change is followed automatically)

TIMEOUT = 150
# Claude Code state that would load the user's mods or join the parent session, and git's repository overrides.
DROP = ("CLAUDECODE", "CLAUDE_JOB_DIR", "CLAUDE_EFFORT", "CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE",
        "CLAUDE_CODE_PLUGIN_DIRS", "PROVOST_HANDOFF_HOME", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")
DROP_PREFIX = ("CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRY", "CLAUDE_CODE_CHILD")
OK_PROMPT = "Reply with the single word OK."
ASK_PROMPT = "Quote the next step given in your handoff context, if any. Reply with only that quote."
GATE_NOTE = ("The acceptance gate's block is NOT checked: Claude Code refuses an unattended write into .claude/ "
             "and the gate only counts files the session wrote itself.")


class CouldNotRun(Exception):
    pass


def parse(text):
    events = []
    for line in text.splitlines():
        if line.startswith("{"):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
    return events


def hook_responses(events, event, name=None):
    return [e for e in events if e.get("subtype") == "hook_response" and e.get("hook_event") == event
            and (name is None or e.get("hook_name") == name)]


def exit_code(hook):
    try:
        return int(hook.get("exit_code"))
    except (TypeError, ValueError):
        return None


def output(hooks):
    return "\n".join(str(h.get("output") or "") + str(h.get("stdout") or "") for h in hooks)


def say(text, width=160):
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:width - 3] + "..."


def find_bash():
    """Git Bash, which Claude Code runs the hook commands with; a bare `bash` on Windows can be WSL."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    candidates = [Path(git).resolve().parents[1] / "bin" / "bash.exe"] if git else []
    candidates += [Path(os.environ[v]) / sub / "bin" / "bash.exe" for v, sub in (
        ("ProgramFiles", "Git"), ("ProgramFiles(x86)", "Git"), ("LOCALAPPDATA", "Programs/Git")) if v in os.environ]
    return next((str(p) for p in candidates if p.is_file()), None)


def force_rmtree(path):
    def retry(func, name, *_):  # git's object files are read-only on Windows
        os.chmod(name, stat.S_IWRITE)
        func(name)
    kw = {"onexc": retry} if sys.version_info >= (3, 12) else {"onerror": retry}
    shutil.rmtree(path, **kw)


class Check:
    def __init__(self, args, tmp):
        self.tmp = tmp
        self.model, self.lock, self.cost, self.calls = args.model, threading.Lock(), 0.0, 0
        if args.hooks:
            self.hooks, self.source = Path(os.path.abspath(args.hooks)), "dir"
        elif args.installed:
            config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
            self.hooks, self.source = config / install.RUNTIME / "hooks", "installed"
        else:
            self.hooks, self.source = REPO / "hooks", "repo"
        if not (self.hooks / "native-event").is_file():
            raise CouldNotRun(f"no hooks at {self.hooks}")
        exe = args.claude or "claude"
        found = shutil.which(exe) or (exe if Path(exe).is_file() else None)
        if not found:
            raise CouldNotRun(f"claude not found ({exe})")
        self.claude = [sys.executable, found] if found.endswith(".py") else [found]
        self.ws, self.home = tmp / "ws", tmp / "h"  # short: the store paths below it are 187 characters
        if os.name == "nt" and len(str(self.home)) > 70:  # the store would pass MAX_PATH and `record` fail WRITE_FAILED
            raise CouldNotRun(f"temp folder path is too long for the store: {self.home}; set TMP to a shorter folder")
        self.ws.mkdir(), self.home.mkdir()
        self.ws = self.ws.resolve()
        self.sid, self.marker, self.work = str(uuid.uuid4()), "NEXT-" + secrets.token_hex(6).upper(), "vh-" + secrets.token_hex(4)
        env = {k: v for k, v in os.environ.items() if k not in DROP and not k.startswith(DROP_PREFIX)}
        self.env = dict(env, PROVOST_CONFIG=str(self.home / "config.json"), PROVOST_HOME=str(self.home),
                        PYTHONDONTWRITEBYTECODE="1")
        (self.home / "config.json").write_text(json.dumps(install.DEFAULT_CONFIG), encoding="utf-8")
        (self.ws / ".gitignore").write_text(".claude/\n", encoding="utf-8")
        self.run(["git", "init", "-q", str(self.ws)], "git init")
        hooks = {}
        for event, matcher, name, extra in install.REGISTRATIONS:
            group = {"hooks": [{"type": "command", "command": f'bash "{(self.hooks / name).as_posix()}"', **extra}]}
            if matcher:
                group["matcher"] = matcher
            hooks.setdefault(event, []).append(group)
        self.settings = tmp / "settings.json"
        self.settings.write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
        self.card = tmp / "card.json"
        self.card.write_text(json.dumps({
            "work_id": self.work, "phase": "building", "sources": [{"kind": "file", "ref": "a.txt"}],
            "assignments": [], "blockers": [], "next": self.marker, "suggested_skills": [],
            "new_decisions": [{"text": "The verify-hooks check stores this card because it must survive a compaction."}],
            "new_evidence": []}), encoding="utf-8")

    def run(self, command, what, **kw):
        try:
            return subprocess.run(command, env=self.env, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=TIMEOUT, **kw)
        except subprocess.TimeoutExpired:
            raise CouldNotRun(f"{what}: no answer in {TIMEOUT} s") from None
        except OSError as exc:
            raise CouldNotRun(f"{what}: cannot start ({exc.strerror})") from None

    def version(self):
        run = self.run([*self.claude, "--version"], "claude --version")
        if run.returncode:
            raise CouldNotRun("claude --version failed: " + say(run.stderr or run.stdout, 100))
        return (run.stdout.strip().splitlines() or ["unknown"])[0]

    def ask(self, name, prompt, *extra):
        """One `claude -p` call: its events. An error result, or no result at all, is could-not-run."""
        command = [*self.claude, "-p", "--model", self.model, "--setting-sources", "", "--settings",
                   str(self.settings), "--strict-mcp-config", "--tools", "", "--max-budget-usd", "0.3",
                   "--output-format", "stream-json", "--verbose", "--include-hook-events", *extra]
        run = self.run(command, name, input=prompt, cwd=self.ws)
        with self.lock:
            self.calls += 1
            (self.tmp / f"{self.calls}-{name}.jsonl").write_text(run.stdout, encoding="utf-8")
        events = parse(run.stdout)
        final = next((e for e in reversed(events) if e.get("type") == "result"), None)
        if final is None or final.get("is_error"):
            raise CouldNotRun(f"{name}: claude exit {run.returncode}: "
                              + say((final or {}).get("result") or run.stderr or "no result event", 120))
        with self.lock:
            self.cost += final.get("total_cost_usd") or 0
        return events

    def reply(self, events):
        blocks = [c.get("text", "") for e in events if e.get("type") == "assistant"
                  for c in (e.get("message") or {}).get("content") or [] if c.get("type") == "text"]
        return "\n".join(blocks + [str(e.get("result") or "") for e in events if e.get("type") == "result"])

    # The steps: each returns a list of problems, empty for a pass.
    def start(self):
        events = self.ask("start", OK_PROMPT, "--session-id", self.sid)
        found = []
        for event in ("SessionStart", "UserPromptSubmit"):
            hooks = hook_responses(events, event)
            found += [f"{event} did not run"] if not hooks else [f"{event} exit {exit_code(h)}" for h in hooks if exit_code(h) != 0]
        done = [h for h in hook_responses(events, "Stop") if h.get("outcome") != "cancelled"]  # async is cancelled at exit
        need = sum(1 for ev, _, _, extra in install.REGISTRATIONS if ev == "Stop" and not extra.get("async"))
        if len(done) < need:
            found.append(f"Stop: {len(done)} of {need} synchronous hooks finished")
        return found + [f"Stop exit {exit_code(h)}" for h in done if exit_code(h) != 0]

    def record(self):
        bash = find_bash()
        if not bash:
            raise CouldNotRun("bash not found")
        run = self.run([bash, (self.hooks / "runtime").as_posix(), "record", "--workspace", str(self.ws), "--session",
                        self.sid, "--expected", "null", "--request-id", "verify-hooks-1", "--input", str(self.card)],
                       "record")
        return [f"record exit {run.returncode}: {say(run.stderr or run.stdout, 120)}"] if run.returncode else []

    def compact(self):
        events = self.ask("compact", "/compact", "--resume", self.sid)
        found = [] if any(e.get("subtype") == "compact_boundary" for e in events) else ["no compact_boundary event"]
        hooks = hook_responses(events, "SessionStart", "SessionStart:compact")
        if not hooks or any(exit_code(h) != 0 for h in hooks):
            found.append("SessionStart:compact did not run or failed")
        elif self.marker not in output(hooks):
            found.append("marker not in the SessionStart:compact output")
        if not any(self.session_of(p) == self.sid for p in self.home.rglob("compaction.json")):
            found.append("compaction.json not written")
        return found

    @staticmethod
    def session_of(path):
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("session_id")
        except (OSError, ValueError, AttributeError):
            return None

    def answer(self):
        events = self.ask("answer", ASK_PROMPT, "--resume", self.sid)
        return [] if self.marker in self.reply(events) else ["the answer lacks the marker"]

    def new_session(self):
        text = output(hook_responses(self.ask("new", OK_PROMPT), "SessionStart", "SessionStart:startup"))
        return ([] if text else ["no SessionStart:startup output"]) + (
            ["work_id not listed"] if text and self.work not in text else []) + (
            ["marker leaked into the menu"] if self.marker in text else [])


DETAILS = {"start": "SessionStart, UserPromptSubmit and the synchronous Stop hook exit 0",
           "record": "card stored through hooks/runtime",
           "compact": "compact_boundary, compaction.json and the card handed back by SessionStart:compact",
           "answer": "the model quoted the marker from the handoff context",
           "new-session": "the menu lists the work and not its content"}


def verify(check):
    results, lock = {}, threading.Lock()

    def step(name, func, needs=()):
        blocked = [n for n in needs if results.get(n) != "PASS"]
        problems = [] if blocked else func()
        status = "SKIP" if blocked else "FAIL" if problems else "PASS"
        with lock:
            results[name] = status
            print(f"{status} {name} - " + (f"needs {', '.join(blocked)}" if blocked else "; ".join(problems) or DETAILS[name]),
                  flush=True)

    step("start", check.start)
    step("record", check.record)
    with ThreadPoolExecutor(max_workers=1) as pool:
        later = pool.submit(step, "new-session", check.new_session, ("record",))
        try:
            step("compact", check.compact, ("start", "record"))
            step("answer", check.answer, ("compact",))
        finally:
            later.result()
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--installed", action="store_true", help="hooks of the installed runtime ($CLAUDE_CONFIG_DIR or ~/.claude)")
    where.add_argument("--hooks", metavar="DIR", help="hooks from this directory (its scripts/ must be beside it)")
    parser.add_argument("--claude", metavar="PATH", help="the claude executable (default: claude on PATH)")
    parser.add_argument("--model", default="haiku")
    parser.add_argument("--keep", action="store_true", help="keep the temp folder")
    args = parser.parse_args(argv)
    tmp = Path(tempfile.mkdtemp(prefix="vh-"))
    summary = None
    try:
        check = Check(args, tmp)
        version = check.version()
        results = verify(check)
        summary = f"claude {version} | hooks {check.source}: {check.hooks} | cost ${check.cost:.4f}"
        code = 1 if "FAIL" in results.values() else 0
    except CouldNotRun as exc:
        print(f"could not run: {exc}")
        code = 2
    saved = tmp.exists() and any(tmp.glob("*.jsonl"))
    if code == 0 and not args.keep or code == 2 and not saved:
        try:
            force_rmtree(tmp)
        except OSError as exc:
            print(f"could not delete {tmp}: {exc.strerror}")
    else:
        print(f"kept: {tmp} (settings, card and the stream of each call)")
    if summary:
        print(summary)
        print(GATE_NOTE)
    return code


if __name__ == "__main__":
    sys.exit(main())
