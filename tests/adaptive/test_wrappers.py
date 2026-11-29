import json
import os
import subprocess
import unittest
from pathlib import Path
from _support import BASH, FixtureCase, REPO


class WrapperTests(FixtureCase):
    def test_project_modules_in_cwd_do_not_shadow_runtime_imports(self):
        # Hooks run with the project as cwd; `python -m` would put it first on sys.path.
        project = self.root / "untrusted"
        project.mkdir()
        marker = self.root / "shadowed"
        (project / "json.py").write_text(f"open({str(marker)!r}, 'w').close()\nraise SystemExit(3)\n",
                                         encoding="utf-8")
        env = dict(os.environ, PROVOST_CONFIG=str(self.config_path), PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run([BASH, str(REPO / "hooks" / "runtime"), "doctor", "--workspace", str(project)],
                                capture_output=True, text=True, encoding="utf-8", env=env, cwd=project, timeout=60)
        self.assertFalse(marker.exists(), result.stderr)
        self.assertNotEqual(result.returncode, 3)

    def test_record_through_the_wrapper_takes_the_payload_on_stdin_and_returns_the_next_expected(self):
        from provost_runtime.hooks import bind
        bind(self.root, "s1", {})
        def record(expected, request_id, next_step):
            result = self.run_bash(REPO / "hooks" / "runtime", "record", "--workspace", str(self.root), "--session", "s1",
                                   "--expected", expected, "--request-id", request_id,
                                   stdin=json.dumps(self.payload(next_step)))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout)
        first = record("null", "r1", "first")
        self.assertRegex(first["revision"], r"\S+")
        second = record(first["revision"], "r2", "second")  # no status call in between
        self.assertNotEqual(second["revision"], first["revision"])
        self.assertEqual(second["payload"]["next"], "second")


class InterpreterCacheTests(FixtureCase):
    """hooks/runtime resolves the interpreter once, then reuses the cached path."""

    def setUp(self):
        super().setUp()
        self.log = self.root / "calls.log"
        self.bin = self.root / "bin"

    def calls(self, log=None):
        log = Path(log or self.log)
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def probes(self, log=None):
        return [c for c in self.calls(log) if " -c " in c]

    def runtime(self, *args, **kwargs):
        return self.run_bash(REPO / "hooks" / "runtime", *args, path_dirs=[self.bin], **kwargs)

    def test_cache_written_after_first_probe(self):
        self.fake_interpreter(self.bin, "python3", self.log)
        result = self.runtime("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.cache_file.is_file())
        self.assertTrue(self.cache_file.read_text(encoding="utf-8").strip().endswith("/bin/python3"))
        self.assertEqual(len(self.probes()), 1)

    def test_cached_interpreter_runs_without_probe(self):
        cached_log = self.root / "cached.log"
        cached = self.fake_interpreter(self.root / "cached", "python", cached_log)
        self.fake_interpreter(self.bin, "python3", self.log)
        self.cache_file.parent.mkdir(parents=True)
        self.cache_file.write_text(cached.as_posix() + "\n", encoding="utf-8")
        result = self.runtime("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls(cached_log)
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("-m provost_runtime.cli status", calls[0])
        self.assertEqual(self.calls(), [])

    def test_cache_folder_matches_python_when_home_and_userprofile_differ(self):
        # With neither PROVOST_HOME nor an installed layout, the cache sits in ~/.claude/provost, read as
        # Python's Path.home() reads it: USERPROFILE on Windows, HOME elsewhere (#159, #165).
        from unittest import mock
        from provost_runtime.config import config_path
        env = {"PROVOST_HOME": "", "PROVOST_CONFIG": "", "HOME": str(self.root / "bash-home"),
               "USERPROFILE": str(self.root / "win-home")}
        with mock.patch.dict(os.environ, env):
            cache_file = config_path().parent / "cache" / "python"
        cached_log = self.root / "cached.log"
        cached = self.fake_interpreter(self.root / "cached", "python", cached_log)
        self.fake_interpreter(self.bin, "python3", self.log)
        cache_file.parent.mkdir(parents=True)
        cache_file.write_text(cached.as_posix() + "\n", encoding="utf-8")
        result = self.runtime("status", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls(cached_log)), 1, self.calls(cached_log))
        self.assertEqual(self.calls(), [])

    def test_unusable_cache_falls_back_and_is_rewritten(self):
        self.fake_interpreter(self.bin, "python3", self.log)
        plain = self.root / "plain-file"
        plain.write_text("not executable", encoding="utf-8")
        plain.chmod(0o644)
        for label, content in (("missing", (self.root / "gone" / "python").as_posix()), ("empty", ""),
                               ("not-executable", plain.as_posix())):
            with self.subTest(label):
                self.log.unlink(missing_ok=True)
                self.cache_file.parent.mkdir(parents=True, exist_ok=True)
                self.cache_file.write_text(content, encoding="utf-8")
                result = self.runtime("status")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(self.cache_file.read_text(encoding="utf-8").strip().endswith("/bin/python3"))
                self.assertEqual(len(self.probes()), 1)

    def test_interpreter_inside_cwd_is_never_cached_or_reused(self):
        # A project venv on PATH must not be pinned for every other repo.
        project = self.root / "project"
        venv_log = self.root / "venv.log"
        venv = self.fake_interpreter(project / ".venv" / "bin", "python3", venv_log)
        result = self.run_bash(REPO / "hooks" / "runtime", "status", path_dirs=[venv.parent], cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.probes(venv_log)), 1)
        self.assertFalse(self.cache_file.exists())
        # A cache entry inside the project (as an older runtime wrote it) is probed past, not reused.
        self.fake_interpreter(self.bin, "python3", self.log)
        self.cache_file.parent.mkdir(parents=True)
        bash_spelling = (venv.as_posix() if os.name != "nt" else subprocess.run(
            [BASH, "-c", 'cygpath -u "$1"', "probe", str(venv)], capture_output=True, text=True,
            encoding="utf-8", timeout=60).stdout.strip())
        self.cache_file.write_text(bash_spelling + "\n", encoding="utf-8")
        venv_log.unlink()
        result = self.runtime("status", cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(venv_log), [])
        self.assertEqual(len(self.probes()), 1)
        cached = self.cache_file.read_text(encoding="utf-8").strip()
        self.assertTrue(cached.endswith("/bin/python3") and ".venv" not in cached, cached)

    def assert_venv_on_path_is_not_cached(self, project, path_dir):
        venv_log = self.root / "venv.log"
        self.fake_interpreter(project / ".venv" / "bin", "python3", venv_log)
        result = self.run_bash(REPO / "hooks" / "runtime", "status", path_dirs=[path_dir], cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.probes(venv_log)), 1)
        self.assertFalse(self.cache_file.exists(), self.cache_file.read_text(encoding="utf-8")
                         if self.cache_file.exists() else "")

    def test_interpreter_inside_cwd_through_a_link_is_not_cached(self):
        # macOS: PATH says /var/folders/..., the shell's PWD says /private/var/folders/...
        project = self.root / "project"
        (project / ".venv" / "bin").mkdir(parents=True)
        alias = self.root / "alias"
        try:
            os.symlink(project, alias, target_is_directory=True)
        except OSError:
            try:
                import _winapi
                _winapi.CreateJunction(str(project), str(alias))
            except (ImportError, AttributeError, OSError):
                self.skipTest("OS permits neither symlinks nor junctions")
        self.assert_venv_on_path_is_not_cached(project, alias / ".venv" / "bin")

    @unittest.skipUnless(os.name == "nt", "8.3 short names exist only on Windows")
    def test_interpreter_inside_cwd_by_short_name_is_not_cached(self):
        # Windows runners: Python's temp path says RUNNER~1, the shell's PWD the long name.
        import ctypes
        project = self.root / "project with a long name"
        (project / ".venv" / "bin").mkdir(parents=True)
        def spelled(api, path):
            buffer = ctypes.create_unicode_buffer(32768)
            return buffer.value if api(str(path), buffer, len(buffer)) else None
        long_project = spelled(ctypes.windll.kernel32.GetLongPathNameW, project)
        short_bin = spelled(ctypes.windll.kernel32.GetShortPathNameW, project / ".venv" / "bin")
        if not short_bin or "~" not in short_bin or not long_project:
            self.skipTest("8.3 short names are disabled on this volume")
        self.assert_venv_on_path_is_not_cached(Path(long_project), short_bin)

    def test_inside_cwd_check_matches_whole_directories_only(self):
        # PWD is set by hand (no spawn on the cached path): inside is a string match, and an
        # outside answer is confirmed physically, so those directories exist. One that does
        # not resolve counts as inside (fail-safe: never cached).
        w = self.root / "w"
        for sub in ("proj/.venv/bin", "proj2/bin", "bin"):
            (w / sub).mkdir(parents=True)
        base = w.as_posix()
        proj = base + "/proj"
        cases = [(proj, proj + "/.venv/bin/python3", True), (proj, base + "/proj2/bin/python3", False),
                 (proj, base + "/bin/python3", False), ("/", "/usr/bin/python3", False),
                 (proj, base + "/gone/bin/python3", True)]
        if os.name == "nt":  # Git Bash: drive spelling and case-insensitivity
            drive_form = "/" + proj[0].lower() + proj[2:]  # C:/x -> /c/x
            cases += [(drive_form, proj.swapcase() + "/.venv/Scripts/python.exe", True),
                      (drive_form, (proj + "/venv/python.exe").replace("/", "\\"), True),
                      (drive_form, base + "/proj2/bin/python.exe", False)]
        script = ('source "$1"; shift; while (( $# )); do PWD="$1"; '
                  'if _provost_in_cwd "$2"; then echo 1; else echo 0; fi; shift 2; done')
        args = [part for pwd, path, _ in cases for part in (pwd, path)]
        result = subprocess.run([BASH, "-c", script, "probe", (REPO / "hooks" / "_python.sh").as_posix(), *args],
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["1" if inside else "0" for *_, inside in cases])

    def test_physical_check_leaves_the_shell_where_it_was(self):
        project, other = self.root / "project", self.root / "other" / "bin"
        project.mkdir()
        other.mkdir(parents=True)
        # The temp root's logical spelling (Windows 8.3 names, macOS /var) is what `cd -P` rewrites.
        script = ('source "$1"; cd "$2" || exit 9; OLDPWD=before; start="$PWD"; '
                  'for path in "$3/python3" "$2/gone/python3"; do _provost_in_cwd "$path"; echo "rc=$?"; done; '
                  '[[ "$PWD" == "$start" ]] && echo pwd-kept; [[ "$OLDPWD" == before ]] && echo oldpwd-kept; '
                  '[[ "$(pwd -P)" -ef "$2" ]] && echo cwd-kept; '
                  'unset OLDPWD; _provost_in_cwd "$3/python3"; [[ -z "${OLDPWD+set}" ]] && echo oldpwd-unset')
        result = subprocess.run([BASH, "-c", script, "probe", (REPO / "hooks" / "_python.sh").as_posix(),
                                 project.as_posix(), other.as_posix()],
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(),
                         ["rc=1", "rc=0", "pwd-kept", "oldpwd-kept", "cwd-kept", "oldpwd-unset"])

    def test_failed_return_cd_still_restores_the_shell(self):
        project, other = self.root / "project", self.root / "other" / "bin"
        project.mkdir()
        other.mkdir(parents=True)
        # A `builtin` override fails the third cd (the way back from the candidate's parent),
        # as a cwd removed or made untraversable mid-check would.
        script = ('source "$1"; cd "$2" || exit 9; OLDPWD=before; start="$PWD"; n=0; '
                  'builtin() { if [[ "$1" == cd ]]; then n=$((n + 1)); [[ $n != 3 ]] || return 1; fi; '
                  'command builtin "$@"; }; '
                  '_provost_in_cwd "$3/python3"; echo "rc=$?"; unset -f builtin; '
                  '[[ "$PWD" == "$start" ]] && echo pwd-kept; [[ "$OLDPWD" == before ]] && echo oldpwd-kept; '
                  '[[ "$(pwd -P)" -ef "$2" ]] && echo cwd-kept; exit 0')
        result = subprocess.run([BASH, "-c", script, "probe", (REPO / "hooks" / "_python.sh").as_posix(),
                                 project.as_posix(), other.as_posix()],
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Unresolved counts as inside (never cached); the shell is back where it was.
        self.assertEqual(result.stdout.split(), ["rc=0", "pwd-kept", "oldpwd-kept", "cwd-kept"])

    def test_parent_named_dash_is_a_literal_directory_not_oldpwd(self):
        project, other = self.root / "project", self.root / "other"
        project.mkdir()
        other.mkdir()
        # `cd -P -- -` would jump to OLDPWD (outside) and print it to stdout.
        script = ('source "$1"; cd "$2" || exit 9; OLDPWD="$3"; start="$PWD"; '
                  '_provost_in_cwd "-/python3"; echo "rc=$?"; mkdir -- -; '
                  '_provost_in_cwd "-/python3"; echo "rc=$?"; '
                  '[[ "$PWD" == "$start" && "$OLDPWD" == "$3" ]] && echo kept')
        result = subprocess.run([BASH, "-c", script, "probe", (REPO / "hooks" / "_python.sh").as_posix(),
                                 project.as_posix(), other.as_posix()],
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["rc=0", "rc=0", "kept"])

    def test_provost_python_overrides_cache_and_probe(self):
        override_log = self.root / "override.log"
        override = self.fake_interpreter(self.root / "override", "python", override_log)
        self.fake_interpreter(self.bin, "python3", self.log)
        result = self.runtime("status", env={"PROVOST_PYTHON": override.as_posix()})
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls(override_log)
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("-m provost_runtime.cli status", calls[0])
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.cache_file.exists())

    def test_unusable_provost_python_falls_back_to_probe(self):
        self.fake_interpreter(self.bin, "python3", self.log)
        result = self.runtime("status", env={"PROVOST_PYTHON": (self.root / "nope").as_posix()})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.probes()), 1)

    def test_no_qualifying_interpreter_exits_127(self):
        self.bin.mkdir()
        for name in ("python3", "python", "py"):
            candidate = self.bin / name
            candidate.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8", newline="\n")
            candidate.chmod(0o755)
        result = self.runtime("status")
        self.assertEqual(result.returncode, 127)
        self.assertIn("requires Python 3.11+", result.stderr)
        self.assertFalse(self.cache_file.exists())

    def test_module_root_from_every_invocation_form(self):
        self.fake_interpreter(self.bin, "python3", self.log)
        forms = {"absolute": (str(REPO / "hooks" / "runtime"), None),
                 "relative": ("hooks/runtime", REPO),
                 "same-directory": ("runtime", REPO / "hooks"),
                 "parent-relative": ("../hooks/runtime", REPO / "scripts")}
        if os.name == "nt":
            forms["msys-posix"] = ("/" + REPO.drive[0].lower() + REPO.as_posix()[2:] + "/hooks/runtime", None)
        for label, (script, cwd) in forms.items():
            with self.subTest(label):
                self.log.unlink(missing_ok=True)
                result = self.run_bash(script, "status", path_dirs=[self.bin], cwd=cwd)
                self.assertEqual(result.returncode, 0, result.stderr)
                line = self.calls()[-1]
                pythonpath = line.split("PYTHONPATH=", 1)[1].split(" -m ", 1)[0]
                self.assertEqual(Path(pythonpath).resolve(), (REPO / "scripts").resolve(), line)


class AcceptanceGateFastPathTests(FixtureCase):
    """hooks/acceptance-gate exits with bash builtins alone unless <cwd>/.claude/acceptance can hold a *.json file."""

    def setUp(self):
        super().setUp()
        self.log = self.root / "python.log"
        self.bin = self.root / "bin"
        self.fake_interpreter(self.bin, "python3", self.log)

    def event(self, cwd, kind):
        base = {"session_id": "s1", "transcript_path": str(self.root / "t.jsonl"), "cwd": str(cwd)}
        if kind == "Stop":
            return json.dumps({**base, "hook_event_name": "Stop", "last_assistant_message": "done"},
                              ensure_ascii=False)
        return json.dumps({**base, "hook_event_name": "PreToolUse", "tool_name": "Agent",
                           "tool_input": {"subagent_type": "implementer", "prompt": "Build it."}},
                          ensure_ascii=False)

    def gate(self, cwd, kind="Stop"):
        self.log.unlink(missing_ok=True)
        result = self.run_bash(REPO / "hooks" / "acceptance-gate", path_dirs=[self.bin], stdin=self.event(cwd, kind))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def assert_no_interpreter(self, cwd):
        for kind in ("Stop", "PreToolUse"):
            with self.subTest(kind):
                result = self.gate(cwd, kind)
                self.assertEqual(result.stdout, "", result.stderr)
                self.assertFalse(self.log.exists(), "no *.json file: no interpreter may start")

    def assert_interpreter(self, cwd):
        for kind in ("Stop", "PreToolUse"):
            with self.subTest(kind):
                self.gate(cwd, kind)
                self.assertIn("-m provost_runtime.cli acceptance-hook", self.log.read_text(encoding="utf-8"))

    def test_directory_without_json_files_starts_no_interpreter(self):
        directory = self.root / ".claude" / "acceptance"
        directory.mkdir(parents=True)
        self.assert_no_interpreter(self.root)
        (directory / "notes.txt").write_text("not a gate file", encoding="utf-8")
        (directory / "task.json.bak").write_text("{}", encoding="utf-8")
        self.assert_no_interpreter(self.root)
        self.assert_no_interpreter(str(self.root) + "/")

    def test_a_json_file_hands_the_decision_to_python(self):
        directory = self.root / ".claude" / "acceptance"
        directory.mkdir(parents=True)
        (directory / "task.json").write_text("{}", encoding="utf-8")
        self.assert_interpreter(self.root)

    def test_json_file_python_would_count_is_never_skipped(self):
        # Path.glob("*.json") counts hidden files, and on Windows ignores case: bash must not skip either.
        directory = self.root / ".claude" / "acceptance"
        directory.mkdir(parents=True)
        for name in (".json", ".hidden.json", "UPPER.JSON"):
            with self.subTest(name):
                (directory / name).write_text("{}", encoding="utf-8")
                self.assert_interpreter(self.root)
                (directory / name).unlink()
        self.assert_no_interpreter(self.root)

    def test_glob_characters_in_the_cwd_stay_literal(self):
        project = self.root / "proj[ab]"
        (self.root / "proja").mkdir()
        directory = project / ".claude" / "acceptance"
        directory.mkdir(parents=True)
        self.assert_no_interpreter(project)
        (directory / "task.json").write_text("{}", encoding="utf-8")
        self.assert_interpreter(project)

    def test_inherited_glob_settings_do_not_hide_a_json_file(self):
        # BASH_ENV runs in every non-interactive bash: the way a person's profile could leave noglob or a
        # GLOBIGNORE behind (bash does not take GLOBIGNORE from the environment itself).
        directory = self.root / ".claude" / "acceptance"
        directory.mkdir(parents=True)
        (directory / "task.json").write_text("{}", encoding="utf-8")
        for label, setting in (("noglob", "set -f"), ("GLOBIGNORE", "GLOBIGNORE='*'")):
            startup = self.root / (label + ".sh")
            startup.write_text(setting + "\n", encoding="utf-8", newline="\n")
            for kind in ("Stop", "PreToolUse"):
                with self.subTest(label + " " + kind):
                    self.log.unlink(missing_ok=True)
                    result = self.run_bash(REPO / "hooks" / "acceptance-gate", path_dirs=[self.bin],
                                           stdin=self.event(self.root, kind), env={"BASH_ENV": startup.as_posix()})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("-m provost_runtime.cli acceptance-hook", self.log.read_text(encoding="utf-8"))

    def started(self, stdin, env=None):
        self.log.unlink(missing_ok=True)
        result = self.run_bash(REPO / "hooks" / "acceptance-gate", path_dirs=[self.bin], stdin=stdin, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.log.exists()

    def test_a_pending_review_marker_sends_only_its_sessions_stop_to_python(self):
        # The Dispositions check (#155): <config dir>/cache/acceptance/<session>.review-<tool_use_id>.
        cache = self.config_path.parent / "cache" / "acceptance"
        cache.mkdir(parents=True)
        (cache / "s1.pushes").write_text("1", encoding="utf-8")
        (cache / "other.review-toolu_1").write_text('"t"', encoding="utf-8")
        (cache / "s1.review-").mkdir()  # no tool id: not a marker
        self.assert_no_interpreter(self.root)
        (cache / "s1.review-toolu_1").write_text('"t"', encoding="utf-8")
        self.assertTrue(self.started(self.event(self.root, "Stop")))
        self.assertFalse(self.started(self.event(self.root, "PreToolUse")))  # an implementer dispatch

    def test_marker_folder_of_an_installed_runtime_without_provost_config(self):
        from unittest import mock
        from provost_runtime.config import config_path
        env = {"PROVOST_CONFIG": "", "USERPROFILE": str(self.provost_home)}  # never the real ~ on Windows
        with mock.patch.dict(os.environ, env):
            cache = config_path().parent / "cache" / "acceptance"  # ~/.claude/provost as Python reads ~
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "s1.review-toolu_1").write_text('"t"', encoding="utf-8")
        self.assertTrue(self.started(self.event(self.root, "Stop"), env=env))

    def test_marker_folder_of_a_runtime_installed_in_a_provost_folder(self):
        # _provost_installed (hooks/_python.sh): <provost dir>/runtime/<name>/hooks/acceptance-gate.
        import shutil
        provost = self.root / "inst" / "provost"
        shutil.copytree(REPO / "hooks", provost / "runtime" / "v1" / "hooks")
        gate = provost / "runtime" / "v1" / "hooks" / "acceptance-gate"
        cache = provost / "cache" / "acceptance"
        cache.mkdir(parents=True)

        def started():
            self.log.unlink(missing_ok=True)
            result = self.run_bash(gate, path_dirs=[self.bin], stdin=self.event(self.root, "Stop"),
                                   env={"PROVOST_CONFIG": ""})
            self.assertEqual(result.returncode, 0, result.stderr)
            return self.log.exists()

        self.assertFalse(started())
        (self.provost_home / ".claude" / "provost" / "cache" / "acceptance").mkdir(parents=True)
        (self.provost_home / ".claude" / "provost" / "cache" / "acceptance" / "s1.review-toolu_1").write_text(
            '"t"', encoding="utf-8")
        self.assertFalse(started())  # HOME's folder is not this runtime's
        (cache / "s1.review-toolu_1").write_text('"t"', encoding="utf-8")
        self.assertTrue(started())

    def test_marker_folder_matches_python_when_home_and_userprofile_differ(self):
        # Checkout mode: Python's Path.home() reads USERPROFILE on Windows and HOME elsewhere (#159).
        from unittest import mock
        from provost_runtime.config import config_path
        env = {"PROVOST_CONFIG": "", "HOME": str(self.root / "bash-home"), "USERPROFILE": str(self.root / "win-home")}
        with mock.patch.dict(os.environ, env):
            cache = config_path().parent / "cache" / "acceptance"  # where dispositions.note writes the marker
        cache.mkdir(parents=True)
        (cache / "s1.review-toolu_1").write_text('"t"', encoding="utf-8")
        self.assertTrue(self.started(self.event(self.root, "Stop"), env=env))

    def test_a_code_reviewer_dispatch_reaches_python_without_an_acceptance_file(self):
        dispatch = json.dumps({"session_id": "s1", "transcript_path": str(self.root / "t.jsonl"),
                               "cwd": str(self.root), "hook_event_name": "PreToolUse", "tool_name": "Agent",
                               "tool_input": {"subagent_type": "code-reviewer", "prompt": "Review it."},
                               "tool_use_id": "toolu_1"})
        self.assertTrue(self.started(dispatch))
        quoted = json.loads(dispatch)
        quoted["tool_input"] = {"subagent_type": "implementer", "prompt": '"subagent_type": "code-reviewer"'}
        self.assertFalse(self.started(json.dumps(quoted)))  # the words inside a brief are not the role
