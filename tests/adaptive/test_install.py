import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from _support import REPO

SPEC = importlib.util.spec_from_file_location("provost_install", REPO / "install.py")
install = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(install)

RUNTIME = "provost/runtime/native-pilot-v1"
BEGIN, END = "<!-- claudex-native:begin -->", "<!-- claudex-native:end -->"
SECRET = "ghp_SECRETVALUE0123456789"
ABSENT = object()  # a hook group without a "matcher" key


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def make_source(root):
    for name in ("_python.sh", "runtime", "native-event", "native-facts", "acceptance-gate"):
        write(root / "hooks" / name, f"#!/bin/sh\necho {name}\n")
        os.chmod(root / "hooks" / name, 0o755)
    write(root / "hooks" / "native-reminder", "legacy\n")  # not managed
    for name in ("__init__.py", "store.py"):
        write(root / "scripts/provost_runtime" / name, f"# {name}\n")
    write(root / "scripts/provost_runtime/__pycache__/store.cpython-311.pyc", b"\0pyc")
    write(root / "docs/native-handoff.md", "# handoff\n")
    write(root / "docs/concepts.md", "not managed\n")
    write(root / "docs/compatibility/spec-kit.md", "# spec-kit\r\n")  # CRLF kept as bytes
    write(root / "agents/implementer.md", "implementer\n")
    write(root / "agents/code-reviewer.md", "reviewer\n")
    write(root / "skills/verification-before-completion/SKILL.md", "verify\n")
    write(root / "skills/handoff/SKILL.md", "repo handoff\n")
    write(root / "skills/create-verification-skill/SKILL.md", "generator\n")
    write(root / "skills/create-verification-skill/NOTICE.md", "notice\n")
    write(root / "skills/create-verification-skill/references/feature-map.md", "map\n")
    write(root / "tools/dispatch-report.js", "console.log(1)\n")
    write(root / "native/CLAUDE.native.md", "# Policy\n\nline two\n")
    write(root / "install.py", "# placeholder\n")


def claude_md(body="old body\n", eol="\n"):
    text = f"# Mine\n\nkeep this\n{BEGIN}\n{body}{END}\ntrailer\n"
    return text.replace("\n", eol).encode("utf-8")


def link_directory(link, target):
    """Make link point at target: a symlink, else (Windows) a directory junction. False if neither works."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name != "nt":
        return False
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, AttributeError, OSError):
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                capture_output=True, timeout=30)
        if result.returncode != 0:
            return False
    return link.exists()


def remove_link(link):
    """Remove a symlink or junction without touching its target."""
    try:
        os.rmdir(link) if os.path.isdir(link) and not os.path.islink(link) else os.unlink(link)
    except OSError:
        pass


class InstallCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="provost-install-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.source, self.config = base / "repo", base / "claude"
        make_source(self.source)
        write(self.config / "CLAUDE.md", claude_md())
        write(self.config / "agents/old.md.bak", "backup copy\n")
        write(self.config / "agents/other.md", "someone else's role\n")
        write(self.config / "skills/handoff/SKILL.md", "local handoff\n")
        write(self.config / "settings.json", json.dumps({"env": {"TOKEN": SECRET}}))

    def register_hooks(self):
        """Replace settings.json with one that registers every hook (as setup does), so that check's
        exit code depends on the installed files alone."""
        runtime = (self.config / RUNTIME).as_posix()
        hooks = {}
        for event, matcher, name, extra in install.REGISTRATIONS:
            group = {} if matcher is None else {"matcher": matcher}
            group["hooks"] = [{"type": "command", "command": f'bash "{runtime}/hooks/{name}"', **extra}]
            hooks.setdefault(event, []).append(group)
        write(self.config / "settings.json", json.dumps({"hooks": hooks}))

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = install.main([*argv, "--source", str(self.source), "--config-dir", str(self.config)])
        return code, out.getvalue(), err.getvalue()

    def check_json(self):
        code, out, _ = self.run_cli("check", "--json")
        return code, json.loads(out)

    def statuses(self, report):
        return {item["path"]: item["status"] for item in report["targets"]}

    def snapshot(self):
        return {p.relative_to(self.config).as_posix(): p.read_bytes()
                for p in self.config.rglob("*") if p.is_file()}

    def backups(self):
        root = self.config / "provost/backups"
        return sorted(root.iterdir()) if root.is_dir() else []


class CheckTests(InstallCase):
    def test_fresh_config_reports_missing_and_drift(self):
        code, report = self.check_json()
        self.assertEqual(code, 1)
        status = self.statuses(report)
        self.assertEqual(status[f"{RUNTIME}/hooks/native-event"], "missing")
        self.assertEqual(status[f"{RUNTIME}/scripts/provost_runtime/store.py"], "missing")
        self.assertEqual(status["experiments/dispatch-report.js"], "missing")
        self.assertEqual(status["CLAUDE.md"], "modified")
        self.assertTrue(report["drift"])
        self.assertFalse(any("__pycache__" in path for path in status))

    def test_check_is_default_command_and_read_only(self):
        before = self.snapshot()
        code, out, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("missing", out)
        self.assertEqual(self.snapshot(), before)

    def test_modified_and_extra_after_install(self):
        self.assertEqual(self.run_cli("install")[0], 0)
        write(self.config / RUNTIME / "hooks/runtime", "tampered\n")
        write(self.config / RUNTIME / "hooks/native-reminder", "old\n")
        write(self.config / RUNTIME / "scripts/provost_runtime/__pycache__/x.pyc", b"x")
        code, report = self.check_json()
        self.assertEqual(code, 1)
        self.assertEqual(self.statuses(report)[f"{RUNTIME}/hooks/runtime"], "modified")
        self.assertEqual(report["extra"], [f"{RUNTIME}/hooks/native-reminder"])

    def test_extra_alone_is_not_drift_and_agents_extras_not_reported(self):
        self.assertEqual(self.run_cli("install")[0], 0)
        write(self.config / RUNTIME / "hooks/native-reminder", "old\n")
        self.register_hooks()
        code, report = self.check_json()
        self.assertEqual(code, 0)
        self.assertFalse(report["drift"])
        self.assertEqual(report["extra"], [f"{RUNTIME}/hooks/native-reminder"])
        self.assertFalse(any(path.startswith("agents/") for path in report["extra"]))

    def test_dry_run_is_rejected_for_check(self):
        for argv in (["check", "--dry-run"], ["--dry-run"]):  # bare form defaults to check
            with self.subTest(argv=argv):
                before = self.snapshot()
                err = io.StringIO()
                with redirect_stderr(err), self.assertRaises(SystemExit) as caught:
                    install.main([*argv, "--source", str(self.source), "--config-dir", str(self.config)])
                self.assertEqual(caught.exception.code, 2)
                self.assertIn("--dry-run", err.getvalue())
                self.assertEqual(self.snapshot(), before)

    def test_missing_source_is_error(self):
        (self.source / "tools/dispatch-report.js").unlink()
        for command in ("check", "install"):
            code, _, err = self.run_cli(command)
            self.assertEqual(code, 2, command)
            self.assertIn("dispatch-report.js", err)


class InstallTests(InstallCase):
    def test_acceptance_verifier_role_is_a_managed_install_target(self):
        # The #43 gate kinds name acceptance-verifier; a config without the role file could not dispatch it.
        rels = [t.rel for t in install.source_targets(REPO)]
        self.assertIn("agents/acceptance-verifier.md", rels)
        write(self.source / "agents/acceptance-verifier.md", "verifier\n")
        self.assertEqual(self.run_cli("install")[0], 0)
        self.assertEqual((self.config / "agents/acceptance-verifier.md").read_bytes(), b"verifier\n")

    def test_dry_run_writes_nothing(self):
        before = self.snapshot()
        code, out, _ = self.run_cli("install", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("experiments/dispatch-report.js", out)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.backups(), [])

    def test_install_then_check_is_clean_and_idempotent(self):
        code, out, _ = self.run_cli("install")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.backups()), 1)
        self.assertIn(str(self.backups()[0]), out)
        self.register_hooks()
        code, report = self.check_json()
        self.assertEqual(code, 0, report)
        self.assertEqual(set(self.statuses(report).values()), {"ok"})
        self.assertEqual((self.config / RUNTIME / "docs/compatibility/spec-kit.md").read_bytes(),
                         b"# spec-kit\r\n")
        self.assertEqual((self.config / "agents/implementer.md").read_bytes(), b"implementer\n")
        before = self.snapshot()
        code, out, _ = self.run_cli("install")
        self.assertEqual(code, 0)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.backups()), 1)

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_hook_mode_is_copied(self):
        self.assertEqual(self.run_cli("install")[0], 0)
        mode = (self.config / RUNTIME / "hooks/native-event").stat().st_mode
        self.assertTrue(mode & stat.S_IXUSR)

    def test_backup_contents_and_manifest(self):
        write(self.config / "agents/implementer.md", "previous implementer\n")
        self.assertEqual(self.run_cli("install")[0], 0)
        backup = self.backups()[0]
        self.assertRegex(backup.name, r"^install-\d{8}T\d{6}Z")
        self.assertEqual((backup / "agents/implementer.md").read_bytes(), b"previous implementer\n")
        self.assertEqual((backup / "CLAUDE.md").read_bytes(), claude_md())
        self.assertFalse((backup / "agents/code-reviewer.md").exists())
        manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(manifest["changed"]),
                         ["CLAUDE.md", "agents/implementer.md", "skills/handoff/SKILL.md"])
        self.assertIn("agents/code-reviewer.md", manifest["created"])
        self.assertIn(f"{RUNTIME}/hooks/native-event", manifest["created"])

    def test_rollback_on_failed_write(self):
        write(self.config / "agents/implementer.md", "previous implementer\n")
        before = self.snapshot()
        real_replace = os.replace

        def flaky(src, dst):  # the policy section is the last write: earlier ones must be undone
            if Path(dst).name == "CLAUDE.md":
                raise OSError("disk full")
            return real_replace(src, dst)

        with mock.patch.object(install.os, "replace", flaky):
            code, out, err = self.run_cli("install")
        self.assertEqual(code, 2)
        self.assertIn("rolled back", err)
        self.assertNotIn("rollback incomplete", err)
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)
        self.assertFalse((self.config / RUNTIME).exists())
        self.assertFalse(any(p.name.startswith(".pending-") for p in self.config.rglob("*")))

    def test_interrupt_rolls_back_and_names_backup(self):
        write(self.config / "agents/implementer.md", "previous implementer\n")
        before = self.snapshot()
        real_replace, calls = os.replace, []

        def interrupted(src, dst):
            calls.append(dst)
            if len(calls) == 4:
                raise KeyboardInterrupt
            return real_replace(src, dst)

        err = io.StringIO()
        with mock.patch.object(install.os, "replace", interrupted), redirect_stderr(err):
            with self.assertRaises(KeyboardInterrupt):
                install.main(["install", "--source", str(self.source), "--config-dir", str(self.config)])
        self.assertGreaterEqual(len(calls), 4)
        self.assertEqual(len(self.backups()), 1)
        self.assertIn("rolled back", err.getvalue())
        self.assertNotIn("rollback incomplete", err.getvalue())
        self.assertIn(str(self.backups()[0]), err.getvalue())
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)
        self.assertFalse((self.config / RUNTIME).exists())
        self.assertFalse(any(p.name.startswith(".pending-") for p in self.config.rglob("*")))

    def test_interrupt_right_after_replace_restores_that_target(self):
        write(self.config / "agents/implementer.md", "previous implementer\n")
        before = self.snapshot()
        real_write = install.atomic_write

        def interrupted_after(path, data, mode=None):  # the replace landed, the bookkeeping did not
            real_write(path, data, mode)
            if Path(path).name == "implementer.md":
                raise KeyboardInterrupt

        err = io.StringIO()
        with mock.patch.object(install, "atomic_write", interrupted_after), redirect_stderr(err):
            with self.assertRaises(KeyboardInterrupt):
                install.main(["install", "--source", str(self.source), "--config-dir", str(self.config)])
        self.assertIn("all changes rolled back", err.getvalue())
        self.assertEqual((self.config / "agents/implementer.md").read_bytes(), b"previous implementer\n")
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)
        self.assertFalse((self.config / RUNTIME).exists())

    def pending(self):
        return [p for p in self.config.rglob("*") if p.name.startswith(".pending-")]

    def test_atomic_write_falls_back_in_place_when_replace_denied(self):
        target = self.config / "agents/implementer.md"
        write(target, "previous implementer, longer than the new one\n")

        def denied(src, dst):
            raise PermissionError(5, "Access denied")

        with mock.patch.object(install.os, "replace", denied):
            install.atomic_write(target, b"new\n")
        self.assertEqual(target.read_bytes(), b"new\n")
        self.assertEqual(self.pending(), [])

    @unittest.skipIf(os.name == "nt", "file modes are not applied on Windows")
    def test_atomic_write_in_place_applies_mode(self):
        target = self.config / "hooks-runtime"
        write(target, "old\n")
        os.chmod(target, 0o644)

        def denied(src, dst):
            raise PermissionError(5, "Access denied")

        with mock.patch.object(install.os, "replace", denied):
            install.atomic_write(target, b"new\n", 0o755)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)

    def test_install_rolls_back_a_partial_in_place_write(self):
        write(self.config / "agents/implementer.md", "previous implementer, longer than the new one\n")
        before = self.snapshot()
        real_replace, real_open = os.replace, open
        failed = []

        def denied_on_agents(src, dst):
            if Path(dst).parent.name == "agents" and Path(dst).exists():
                raise PermissionError(5, "Access denied")
            return real_replace(src, dst)

        class HalfWrite:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.stream.close()

            def write(self, data):
                self.stream.write(data[:len(data) // 2])
                self.stream.flush()
                raise OSError("disk full")

        def open_failing_once(path, mode="r", *args, **kwargs):
            stream = real_open(path, mode, *args, **kwargs)
            if mode == "r+b" and not failed:
                failed.append(path)
                return HalfWrite(stream)
            return stream

        err = io.StringIO()
        with mock.patch.object(install.os, "replace", denied_on_agents), \
                mock.patch.object(install, "open", open_failing_once, create=True), redirect_stderr(err):
            code = install.main(["install", "--source", str(self.source), "--config-dir", str(self.config)])
        self.assertEqual(code, 2, err.getvalue())
        self.assertTrue(failed)
        self.assertIn("all changes rolled back", err.getvalue())
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)
        self.assertEqual(self.pending(), [])

    def test_atomic_write_denied_on_missing_target_propagates(self):
        target = self.config / "agents/new-role.md"

        def denied(src, dst):
            raise PermissionError(5, "Access denied")

        with mock.patch.object(install.os, "replace", denied):
            with self.assertRaises(PermissionError):
                install.atomic_write(target, b"new\n")
        self.assertFalse(target.exists())
        self.assertEqual(self.pending(), [])

    def test_atomic_write_other_replace_error_propagates_and_keeps_target(self):
        target = self.config / "agents/implementer.md"
        write(target, "previous implementer\n")

        def full(src, dst):
            raise OSError("disk full")

        with mock.patch.object(install.os, "replace", full):
            with self.assertRaises(OSError) as caught:
                install.atomic_write(target, b"new\n")
        self.assertNotIsInstance(caught.exception, PermissionError)
        self.assertEqual(target.read_bytes(), b"previous implementer\n")
        self.assertEqual(self.pending(), [])

    def test_install_writes_in_place_when_replace_denied_on_agents(self):
        write(self.config / "agents/implementer.md", "previous implementer\n")
        real_replace = os.replace

        def denied_on_agents(src, dst):
            if Path(dst).parent.name == "agents" and Path(dst).exists():
                raise PermissionError(5, "Access denied")
            return real_replace(src, dst)

        with mock.patch.object(install.os, "replace", denied_on_agents):
            code, _, err = self.run_cli("install")
        self.assertEqual(code, 0, err)
        self.assertEqual((self.config / "agents/implementer.md").read_bytes(), b"implementer\n")
        self.assertEqual(self.pending(), [])

    def test_backup_phase_failure_says_nothing_changed(self):
        write(self.config / "agents/implementer.md", "previous implementer\n")
        before = self.snapshot()

        def broken_copy(src, dst, *args, **kwargs):
            raise OSError("backup disk full")

        with mock.patch.object(install.shutil, "copy2", broken_copy):
            code, _, err = self.run_cli("install")
        self.assertEqual(code, 2)
        self.assertIn("backup disk full", err)
        self.assertIn("no managed file was changed", err)
        partial = self.backups()
        self.assertEqual(len(partial), 1)
        self.assertIn(str(partial[0]), err)
        self.assertIn("no manifest", err)
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)

    def test_manifest_write_failure_says_nothing_changed(self):
        real_replace = os.replace

        def flaky(src, dst):
            if Path(dst).name == "manifest.json":
                raise OSError("manifest refused")
            return real_replace(src, dst)

        before = self.snapshot()
        with mock.patch.object(install.os, "replace", flaky):
            code, _, err = self.run_cli("install")
        self.assertEqual(code, 2)
        self.assertIn("no managed file was changed", err)
        self.assertIn(str(self.backups()[0]), err)
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)

    def side_backups(self):
        return sorted((self.config / "skills/handoff").glob("SKILL.md.local-*.bak"))

    def test_handoff_skill_is_checked_missing_drift_and_ok(self):
        _, report = self.check_json()
        self.assertEqual(self.statuses(report)["skills/handoff/SKILL.md"], "modified")
        (self.config / "skills/handoff/SKILL.md").unlink()
        _, report = self.check_json()
        self.assertEqual(self.statuses(report)["skills/handoff/SKILL.md"], "missing")
        self.assertEqual(self.run_cli("install")[0], 0)
        _, report = self.check_json()
        self.assertEqual(self.statuses(report)["skills/handoff/SKILL.md"], "ok")
        self.assertEqual(self.side_backups(), [])  # nothing local to keep

    def test_handoff_skill_install_keeps_the_local_copy_beside_it_once(self):
        code, out, _ = self.run_cli("install", "--json")
        self.assertEqual(code, 0)
        skill = self.config / "skills/handoff/SKILL.md"
        self.assertEqual(skill.read_bytes(), b"repo handoff\n")
        [kept] = self.side_backups()
        self.assertRegex(kept.name, r"^SKILL\.md\.local-\d{8}T\d{6}Z(-\d+)?\.bak$")
        self.assertEqual(kept.read_bytes(), b"local handoff\n")
        self.assertEqual(json.loads(out)["kept_local"], [kept.relative_to(self.config).as_posix()])
        manifest = json.loads((self.backups()[0] / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["kept_local"], [kept.relative_to(self.config).as_posix()])
        self.assertEqual((self.backups()[0] / "skills/handoff/SKILL.md").read_bytes(), b"local handoff\n")
        # Later overwrites replace the installer's own copy: the first local copy stays, no new one.
        write(self.source / "skills/handoff/SKILL.md", "repo handoff v2\n")
        write(skill, "edited again\n")
        self.assertEqual(self.run_cli("install")[0], 0)
        self.assertEqual(skill.read_bytes(), b"repo handoff v2\n")
        self.assertEqual(self.side_backups(), [kept])
        self.assertEqual(kept.read_bytes(), b"local handoff\n")
        _, report = self.check_json()
        self.assertNotIn(kept.relative_to(self.config).as_posix(), report["extra"])

    def test_handoff_skill_side_backup_never_overwrites_an_existing_name(self):
        stamp = "20261014T000000Z"
        taken = self.config / f"skills/handoff/SKILL.md.local-{stamp}.bak"
        with mock.patch.object(install, "_stamp", return_value=stamp):
            path = install.keep_local(self.config, "skills/handoff/SKILL.md")
            self.assertEqual(path.name, f"SKILL.md.local-{stamp}.bak")
            write(self.config / "skills/handoff/SKILL.md", "second local\n")
            again = install.keep_local(self.config, "skills/handoff/SKILL.md", force=True)
        self.assertEqual(taken.read_bytes(), b"local handoff\n")
        self.assertEqual(again.name, f"SKILL.md.local-{stamp}-1.bak")
        self.assertEqual(again.read_bytes(), b"second local\n")

    def test_failed_write_drops_the_kept_skill_copy_and_restores_the_local_one(self):
        before = self.snapshot()
        real_replace = os.replace

        def flaky(src, dst):  # CLAUDE.md is written last: the skill was already overwritten by then
            if Path(dst).name == "CLAUDE.md":
                raise OSError("disk full")
            return real_replace(src, dst)

        with mock.patch.object(install.os, "replace", flaky):
            code, _, err = self.run_cli("install")
        self.assertEqual(code, 2)
        self.assertIn("all changes rolled back", err)
        self.assertNotIn("rollback incomplete", err)
        self.assertEqual(self.side_backups(), [])
        self.assertEqual((self.config / "skills/handoff/SKILL.md").read_bytes(), b"local handoff\n")
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)

    def test_failed_backup_phase_drops_the_kept_skill_copy(self):
        real_replace = os.replace

        def flaky(src, dst):  # the kept copy exists by the time the manifest is written
            if Path(dst).name == "manifest.json":
                self.assertEqual(len(self.side_backups()), 1)
                raise OSError("manifest refused")
            return real_replace(src, dst)

        before = self.snapshot()
        with mock.patch.object(install.os, "replace", flaky):
            code, _, err = self.run_cli("install")
        self.assertEqual(code, 2)
        self.assertIn("no managed file was changed", err)
        self.assertEqual(self.side_backups(), [])
        self.assertEqual((self.config / "skills/handoff/SKILL.md").read_bytes(), b"local handoff\n")
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)

    def test_exhausted_kept_copy_names_fails_like_any_backup_failure(self):
        before = self.snapshot()
        # Every candidate name reports as taken, so keep_local raises InstallError (not OSError).
        with mock.patch.object(install, "open", side_effect=FileExistsError, create=True):
            code, _, err = self.run_cli("install")
        self.assertEqual(code, 2)
        self.assertIn("could not create a unique local copy", err)
        self.assertIn("backup failed", err)
        self.assertIn("no managed file was changed", err)
        [partial] = self.backups()
        self.assertIn(str(partial), err)
        self.assertIn("can be deleted", err)
        self.assertEqual(self.side_backups(), [])
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)

    def test_dry_run_names_the_local_skill_copy_it_would_keep(self):
        before = self.snapshot()
        code, out, _ = self.run_cli("install", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("would keep local skills/handoff/SKILL.md", out)
        self.assertEqual(self.snapshot(), before)

    def test_verification_skill_installed(self):
        self.assertEqual(self.run_cli("install")[0], 0)
        self.assertEqual((self.config / "skills/verification-before-completion/SKILL.md").read_bytes(),
                         b"verify\n")

    def test_create_verification_skill_installed_with_its_reference_and_notice(self):
        # SKILL.md points at references/feature-map.md and NOTICE.md; one without the others is a broken skill.
        self.assertEqual(self.run_cli("install")[0], 0)
        base = self.config / "skills/create-verification-skill"
        self.assertEqual((base / "SKILL.md").read_bytes(), b"generator\n")
        self.assertEqual((base / "NOTICE.md").read_bytes(), b"notice\n")
        self.assertEqual((base / "references/feature-map.md").read_bytes(), b"map\n")

    def test_create_verification_skill_missing_reference_is_an_error(self):
        (self.source / "skills/create-verification-skill/references/feature-map.md").unlink()
        with self.assertRaises(install.InstallError):
            install.source_targets(self.source)

    def test_agents_dir_other_files_untouched(self):
        self.assertEqual(self.run_cli("install")[0], 0)
        self.assertEqual((self.config / "agents/old.md.bak").read_bytes(), b"backup copy\n")
        self.assertEqual((self.config / "agents/other.md").read_bytes(), b"someone else's role\n")

    def test_settings_json_never_written(self):
        before = (self.config / "settings.json").read_bytes()
        self.assertEqual(self.run_cli("install")[0], 0)
        self.assertEqual((self.config / "settings.json").read_bytes(), before)


class PolicySectionTests(InstallCase):
    def setUp(self):
        super().setUp()
        self.register_hooks()

    def assert_policy(self, eol):
        write(self.config / "CLAUDE.md", claude_md(eol=eol))
        self.assertEqual(self.run_cli("install")[0], 0)
        expected = claude_md(body="# Policy\n\nline two\n", eol=eol)
        self.assertEqual((self.config / "CLAUDE.md").read_bytes(), expected)
        self.assertEqual(self.check_json()[0], 0)

    def test_replace_between_markers_lf(self):
        self.assert_policy("\n")

    def test_replace_between_markers_crlf(self):
        self.assert_policy("\r\n")

    def test_marker_errors_never_rewrite(self):
        cases = {
            "missing": b"# Mine\nno markers\n",
            "duplicate": claude_md() + f"{BEGIN}\n".encode(),
            "misordered": f"{END}\nbody\n{BEGIN}\n".encode(),
        }
        for name, data in cases.items():
            with self.subTest(name):
                write(self.config / "CLAUDE.md", data)
                for command in ("check", "install"):
                    code, _, err = self.run_cli(command)
                    self.assertEqual(code, 2, command)
                    self.assertIn("marker", err)
                self.assertEqual((self.config / "CLAUDE.md").read_bytes(), data)
                self.assertFalse((self.config / RUNTIME).exists())

    def assert_rejected_with_hint(self, data, *hints):
        write(self.config / "CLAUDE.md", data)
        for command in ("check", "install"):
            code, _, err = self.run_cli(command)
            self.assertEqual(code, 2, command)
            self.assertIn("marker", err)
            for hint in hints:
                self.assertIn(hint, err)
        self.assertEqual((self.config / "CLAUDE.md").read_bytes(), data)
        self.assertFalse((self.config / RUNTIME).exists())

    def test_bom_before_begin_marker_is_rejected_with_hint(self):
        data = b"\xef\xbb\xbf" + f"{BEGIN}\nold\n{END}\ntrailer\n".encode()
        self.assert_rejected_with_hint(data, "begin marker", "BOM", "line 1")

    def test_trailing_whitespace_on_marker_is_rejected_with_hint(self):
        for suffix in (" ", "\t"):
            with self.subTest(suffix=repr(suffix)):
                data = claude_md().replace(BEGIN.encode(), (BEGIN + suffix).encode())
                self.assert_rejected_with_hint(data, "whitespace", "line 4")
        self.assert_rejected_with_hint(claude_md().replace(END.encode(), (END + " ").encode()),
                                       "whitespace", "line 6")

    def test_leading_whitespace_on_marker_is_rejected_with_hint(self):
        self.assert_rejected_with_hint(claude_md().replace(BEGIN.encode(), b"  " + BEGIN.encode()),
                                       "whitespace", "line 4")

    def test_end_marker_without_final_newline(self):
        data = f"# Mine\n{BEGIN}\nold\n{END}".encode()
        write(self.config / "CLAUDE.md", data)
        self.assertEqual(self.run_cli("install")[0], 0)
        self.assertEqual((self.config / "CLAUDE.md").read_bytes(),
                         f"# Mine\n{BEGIN}\n# Policy\n\nline two\n{END}".encode())
        self.assertEqual(self.check_json()[0], 0)

    def test_empty_section_is_filled(self):
        write(self.config / "CLAUDE.md", f"{BEGIN}\n{END}\n".encode())
        self.assertEqual(self.run_cli("install")[0], 0)
        self.assertEqual((self.config / "CLAUDE.md").read_bytes(),
                         f"{BEGIN}\n# Policy\n\nline two\n{END}\n".encode())

    def test_empty_policy_source_is_refused(self):
        bom = b"\xef\xbb\xbf"
        nbsp = " ".encode()
        for data in (b"", b" \r\n\t\n", bom, bom + b" \r\n\t\n", nbsp, bom + nbsp + b"\n" + " ".encode()):
            write(self.source / "native/CLAUDE.native.md", data)
            for command in ("check", "install"):
                with self.subTest(data=data, command=command):
                    before = self.snapshot()
                    code, _, err = self.run_cli(command)
                    self.assertEqual(code, 2)
                    self.assertIn("CLAUDE.native.md", err)
                    self.assertIn("empty", err)
                    self.assertEqual(self.snapshot(), before)
                    self.assertEqual(self.backups(), [])

    def test_policy_source_starting_with_a_bom_still_installs(self):
        write(self.source / "native/CLAUDE.native.md", b"\xef\xbb\xbf# Policy\n")
        self.assertEqual(self.run_cli("install")[0], 0)
        self.assertEqual(self.run_cli("check")[0], 0)
        self.assertIn(b"# Policy", (self.config / "CLAUDE.md").read_bytes())

    def test_mixed_line_endings_outside_the_section_are_preserved(self):
        for begin_eol, body_eol in ((b"\n", b"\n"), (b"\r\n", b"\r\n")):
            with self.subTest(begin_eol=begin_eol):
                prefix = b"# Mine\r\nkeep\nold\rlone cr\r\n"
                suffix = b"\r\ntrailer\nlast\r\nno newline"
                data = prefix + BEGIN.encode() + begin_eol + b"old" + body_eol + END.encode() + suffix
                write(self.config / "CLAUDE.md", data)
                self.assertEqual(self.run_cli("install")[0], 0)
                body = b"# Policy\n\nline two\n".replace(b"\n", begin_eol)
                self.assertEqual((self.config / "CLAUDE.md").read_bytes(),
                                 prefix + BEGIN.encode() + begin_eol + body + END.encode() + suffix)
                self.assertEqual(self.check_json()[0], 0)

    def test_missing_claude_md_is_error(self):
        (self.config / "CLAUDE.md").unlink()
        self.assertEqual(self.run_cli("install")[0], 2)
        self.assertFalse((self.config / "CLAUDE.md").exists())


class SettingsTests(InstallCase):
    def settings(self, value):
        write(self.config / "settings.json", value if isinstance(value, str) else json.dumps(value))
        code, out, err = self.run_cli("check", "--json")
        self.assertNotIn(SECRET, out + err)
        text_out = self.run_cli("check")
        self.assertNotIn(SECRET, text_out[1] + text_out[2])
        return json.loads(out)["settings"]

    def hooks(self, start, post, gate=None, pre=None):
        """gate: the synchronous Stop entry; by default start's command with acceptance-gate for native-event.
        pre: the PreToolUse Agent entry; by default the same as gate's default."""
        default = json.loads(json.dumps(start).replace("native-event", "acceptance-gate"))
        commands = {("PreToolUse", "acceptance-gate"): default if pre is None else pre,
                    ("Stop", "acceptance-gate"): default if gate is None else gate,
                    "native-event": start, "native-facts": post}
        hooks = {}
        for event, matcher, name, extra in install.REGISTRATIONS:
            command = commands.get((event, name), commands.get(name))
            hook = {"type": "command", **command}
            if extra.get("async"):
                hook.setdefault("async", True)
            group = {} if matcher is None else {"matcher": matcher}
            hooks.setdefault(event, []).append({**group, "hooks": [hook]})
        return {"env": {"TOKEN": SECRET}, "hooks": hooks}

    def test_plain_command_strings(self):
        base = "/home/u/.claude/" + RUNTIME + "/hooks/"
        self.assertEqual(self.settings(self.hooks({"command": base + "native-event"},
                                                  {"command": f'bash "{base}native-facts"'})), "ok")

    def test_command_with_args_and_backslashes(self):
        bash = "C:/Program Files/Git/bin/bash.exe"
        base = "C:\\Users\\u\\.claude\\provost\\runtime\\native-pilot-v1\\hooks\\"
        self.assertEqual(self.settings(self.hooks({"command": bash, "args": [base + "native-event"]},
                                                  {"command": bash, "args": [base + "native-facts"]})), "ok")

    def test_not_registered(self):
        self.assertEqual(self.settings({"env": {"TOKEN": SECRET}}), "not-registered")
        partial = self.hooks({"command": f"/x/{RUNTIME}/hooks/native-event"}, {"command": "/x/other"})
        self.assertEqual(self.settings(partial), "not-registered")
        no_stop = self.hooks({"command": f"/x/{RUNTIME}/hooks/native-event"},
                             {"command": f"/x/{RUNTIME}/hooks/native-facts"})
        del no_stop["hooks"]["Stop"]
        self.assertEqual(self.settings(no_stop), "not-registered")

    def test_synchronous_stop_gate_is_required(self):
        base = f"/x/{RUNTIME}/hooks/"
        start, post = {"command": base + "native-event"}, {"command": base + "native-facts"}
        self.assertEqual(self.settings(self.hooks(start, post)), "ok")
        no_gate = self.hooks(start, post)
        del no_gate["hooks"]["Stop"][1]
        self.assertEqual(self.settings(no_gate), "not-registered")
        # An async registration cannot block the turn end, so it does not count.
        async_gate = self.hooks(start, post, gate={"command": base + "acceptance-gate", "async": True})
        self.assertEqual(self.settings(async_gate), "not-registered")

    def test_pretooluse_acceptance_gate_is_required(self):
        base = f"/x/{RUNTIME}/hooks/"
        start, post = {"command": base + "native-event"}, {"command": base + "native-facts"}
        no_pre = self.hooks(start, post)
        del no_pre["hooks"]["PreToolUse"]
        self.assertEqual(self.settings(no_pre), "not-registered")
        # An async hook cannot add context to the dispatch, so it does not count.
        async_pre = self.hooks(start, post, pre={"command": base + "acceptance-gate", "async": True})
        self.assertEqual(self.settings(async_pre), "not-registered")
        other = self.hooks(start, post, pre={"command": base + "native-facts"})
        self.assertEqual(self.settings(other), "not-registered")

    def test_async_duplicate_of_the_acceptance_gate_is_reported(self):
        base = f"/x/{RUNTIME}/hooks/"
        start, post = {"command": base + "native-event"}, {"command": base + "native-facts"}
        dup = self.hooks(start, post)
        dup["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": base + "acceptance-gate",
                                                "async": True}]})
        self.assertEqual(self.settings(dup), "async-duplicate")
        code, out, _ = self.run_cli("check")
        self.assertIn("async", out)

    def test_unparsable_is_unknown(self):
        self.assertEqual(self.settings('{"env": {"TOKEN": "' + SECRET + '"'), "unknown")

    def test_missing_settings_file_is_not_registered_and_drift(self):
        # Nothing is registered without a settings.json: only setup can create it.
        self.assertEqual(self.run_cli("install")[0], 0)
        (self.config / "settings.json").unlink()
        code, report = self.check_json()
        self.assertEqual((code, report["settings"], report["drift"]), (1, "not-registered", True))
        code, out, _ = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("python install.py setup", out)

    def test_missing_registrations_are_drift_and_point_at_setup(self):
        # Files in sync, hooks not registered: only setup can fix that, so check exits non-zero and says so.
        self.assertEqual(self.run_cli("install")[0], 0)
        code, report = self.check_json()
        self.assertEqual((code, report["settings"], report["drift"]), (1, "not-registered", True))
        code, out, _ = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("python install.py setup", out)

    def test_missing_acceptance_gate_registrations_are_drift(self):
        base = f"/x/{RUNTIME}/hooks/"
        start, post = {"command": base + "native-event"}, {"command": base + "native-facts"}
        no_pre = self.hooks(start, post)
        del no_pre["hooks"]["PreToolUse"]
        no_gate = self.hooks(start, post)
        del no_gate["hooks"]["Stop"][1]
        self.assertEqual(self.run_cli("install")[0], 0)
        for name, value in (("PreToolUse", no_pre), ("sync Stop", no_gate)):
            with self.subTest(name):
                write(self.config / "settings.json", json.dumps(value))
                code, report = self.check_json()
                self.assertEqual((code, report["settings"], report["drift"]), (1, "not-registered", True))
                self.assertIn("python install.py setup", self.run_cli("check")[1])
        write(self.config / "settings.json", json.dumps(self.hooks(start, post)))
        code, out, _ = self.run_cli("check")
        self.assertEqual(code, 0)
        self.assertNotIn("python install.py setup", out)

    # check requires every registration that setup writes: event, matcher and sync mode, not only the hook.

    def set_up(self):
        """Run setup; return the settings.json it wrote."""
        self.assertEqual(self.run_cli("setup")[0], 0)
        return json.loads((self.config / "settings.json").read_text(encoding="utf-8"))

    def entry(self, data, event, matcher, name):
        """The (group, hook) of data's registration (event, matcher, name)."""
        for group in data["hooks"][event]:
            for hook in group["hooks"]:
                if group.get("matcher") == matcher and hook["command"].endswith(f'/hooks/{name}"'):
                    return group, hook
        self.fail(f"no {event} {name} registration")

    def check_with(self, data):
        """Write data as settings.json, run check in both formats; return (exit code, JSON report, text)."""
        write(self.config / "settings.json", json.dumps(data))
        code, report = self.check_json()
        text_code, out, err = self.run_cli("check")
        self.assertEqual(text_code, code)
        self.assertNotIn(SECRET, out + err + json.dumps(report))
        self.assertNotIn("MARKERMATCHER", out + err + json.dumps(report))
        return code, report, out

    def problem(self, event, name, kind):
        """The line check prints for a registration problem; the expected value comes from REGISTRATIONS."""
        (matcher, extra), = [(m, x) for e, m, n, x in install.REGISTRATIONS if (e, n) == (event, name)]
        expected = {"missing": None, "matcher": matcher, "sync": "async" if extra.get("async") else "sync"}[kind]
        return f"{event} {name}: {kind}" + (f" (expected {expected})" if expected else "")

    def assert_names(self, data, *names):
        """check exits 1 and names exactly names (as '<Event> <hook>: <problem>') in text and JSON."""
        code, report, out = self.check_with(data)
        self.assertEqual((code, report["settings"], report["drift"]), (1, "not-registered", True))
        self.assertEqual(report["registrations"], list(names))
        for name in names:
            self.assertIn(name, out)
        return out

    def test_setup_written_settings_are_ok_with_no_registration_problem(self):
        self.set_up()
        code, report = self.check_json()
        self.assertEqual((code, report["settings"], report["registrations"]), (0, "ok", []))

    def test_each_missing_registration_is_named(self):
        data = self.set_up()
        for event, matcher, name, _ in install.REGISTRATIONS:
            with self.subTest(event=event, hook=name):
                changed = json.loads(json.dumps(data))
                group, _ = self.entry(changed, event, matcher, name)
                changed["hooks"][event].remove(group)
                out = self.assert_names(changed, f"{event} {name}: missing")
                self.assertIn("python install.py setup", out)

    def test_changed_matcher_is_named_and_left_to_the_user(self):
        data = self.set_up()
        for event, matcher, name, _ in install.REGISTRATIONS:
            with self.subTest(event=event, hook=name):
                changed = json.loads(json.dumps(data))
                self.entry(changed, event, matcher, name)[0]["matcher"] = "MARKERMATCHER"
                if matcher is None:  # UserPromptSubmit and Stop ignore the matcher field
                    self.assertEqual(self.check_with(changed)[1]["settings"], "ok")
                    continue
                out = self.assert_names(changed, self.problem(event, name, "matcher"))
                self.assertIn("by hand", out)
                self.assertNotIn("python install.py setup", out)

    def test_matcher_registrations_accept_the_forms_that_match_everything(self):
        data = self.set_up()
        for event, matcher, name, _ in install.REGISTRATIONS:
            for form in ("*", "", ABSENT):
                if matcher is None:
                    continue
                with self.subTest(event=event, hook=name, form=form):
                    changed = json.loads(json.dumps(data))
                    group = self.entry(changed, event, matcher, name)[0]
                    del group["matcher"]
                    if form is not ABSENT:
                        group["matcher"] = form
                    code, report, _ = self.check_with(changed)
                    self.assertEqual((code, report["settings"], report["registrations"]), (0, "ok", []))

    def test_registrations_without_a_matcher_accept_any_matcher_value(self):
        data = self.set_up()
        group = self.entry(data, "Stop", None, "native-event")[0]
        for value in ("", "*", ".*", "Edit", ["Edit"], 3, None):
            with self.subTest(value=value):
                group["matcher"] = value
                self.assertEqual(self.check_with(data)[1]["settings"], "ok")

    def probe(self, matcher, groups, is_async=False):
        """install._problem for a PostToolUse native-facts registration against groups, a list of
        (group matcher or ABSENT, hook extras list)."""
        command = f'bash "/x/{RUNTIME}/hooks/native-facts"'
        built = []
        for group_matcher, hooks in groups:
            group = {} if group_matcher is ABSENT else {"matcher": group_matcher}
            built.append({**group, "hooks": [{"type": "command", "command": command, **h} for h in hooks]})
        return install._problem(built, matcher, "native-facts", is_async)

    def test_matcher_coverage(self):
        registered, plain, asyn = "Edit|Write|Bash", [{}], [{"async": True}]
        cases = (
            ("same", [(registered, plain)], None),
            ("reordered", [("Bash|Write|Edit", plain)], None),
            ("comma list with spaces", [("Edit , Write,Bash", plain)], None),
            ("pipe list with spaces", [(" Edit | Write | Bash ", plain)], None),
            ("one group per alternative", [("Edit", plain), ("Write", plain), ("Bash", plain)], None),
            ("broader list", [("Edit|Write|Bash|Agent", plain)], None),
            ("wildcard", [("*", plain)], None),
            ("empty", [("", plain)], None),
            ("absent", [(ABSENT, plain)], None),
            ("narrower list", [("Edit|Write", plain)], "matcher"),
            ("one tool", [("Edit", plain)], "matcher"),
            ("regular expression", [("Edit.*", plain)], "matcher"),
            ("anchored regular expression", [("^Edit$|^Write$|^Bash$", plain)], "matcher"),
            ("regular expression beside a narrower list", [("Edit.*", plain), ("Edit", plain)], "matcher"),
            ("list value", [(["Edit", "Write", "Bash"], plain)], "matcher"),
            ("number value", [(3, plain)], "matcher"),
            ("null value", [(None, plain)], "matcher"),
            ("covered only by async and sync entries together",
             [("Edit|Write", plain), ("Bash", asyn)], "sync"),
            # Regular-expression boundary: one metacharacter makes the whole value a regular expression, which
            # check does not evaluate, even where it would match everything.
            ("list with a regular-expression alternative", [("Edit|Write|Bash|.*", plain)], "matcher"),
            ("match-everything regular expression", [(".*", plain)], "matcher"),
            ("regular expression beside a full list", [("Edit|Write|Bash|.*", plain), (registered, plain)], None),
            # Tool names are case sensitive.
            ("lowercase names", [("edit|write|bash", plain)], "matcher"),
            ("one lowercase name", [("Edit|Write|bash", plain)], "matcher"),
            # A value that is only separators lists no name.
            ("pipe only", [("|", plain)], "matcher"),
            ("pipe with spaces only", [(" | ", plain)], "matcher"),
            ("comma only", [(",", plain)], "matcher"),
            ("separators beside a narrower list", [("|", plain), ("Edit|Write", plain)], "matcher"),
            ("empty alternatives inside a full list", [("Edit||Write|,Bash", plain)], None),
        )
        for label, groups, kind in cases:
            with self.subTest(label):
                self.assertEqual(self.probe(registered, groups), kind)
        # An async registration applies the same union rule to the async entries.
        self.assertIsNone(self.probe(registered, [("Edit|Write", asyn), ("Bash", asyn)], True))
        self.assertEqual(self.probe(registered, [(registered, plain)], True), "sync")

    def test_malformed_shapes_never_raise(self):
        base = f"/x/{RUNTIME}/hooks/"
        data = self.hooks({"command": base + "native-event"}, {"command": base + "native-facts"})
        data["hooks"]["PreCompact"] = {"not": "a list"}
        data["hooks"]["PostCompact"] = [{"matcher": "manual|auto", "hooks": "not a list"}, "not a group",
                                        {"matcher": "manual|auto", "hooks": ["not a hook", 7, None]}]
        # "true" and 1 are not True: they count as synchronous
        data["hooks"]["UserPromptSubmit"][0]["hooks"][0]["async"] = "true"
        data["hooks"]["SessionStart"][0]["hooks"][0]["async"] = 1
        del data["hooks"]["Stop"][0]["hooks"][0]["async"]  # the async Stop registration, now synchronous
        data["hooks"]["Stop"][1]["hooks"][0]["async"] = 1  # the sync gate stays synchronous
        code, report, _ = self.check_with(data)
        self.assertEqual((code, report["settings"]), (1, "not-registered"))
        self.assertEqual(report["registrations"], [
            self.problem("PreCompact", "native-event", "missing"),
            self.problem("PostCompact", "native-event", "missing"),
            self.problem("Stop", "native-event", "sync")])

    def test_flipped_sync_mode_is_named(self):
        data = self.set_up()
        for event, matcher, name, extra in install.REGISTRATIONS:
            with self.subTest(event=event, hook=name):
                changed = json.loads(json.dumps(data))
                hook = self.entry(changed, event, matcher, name)[1]
                if extra.get("async"):
                    del hook["async"]
                else:
                    hook["async"] = True
                out = self.assert_names(changed, self.problem(event, name, "sync"))
                # setup replaces an async acceptance-gate entry with the sync one; it leaves the others alone
                fixed_by_setup = name in install.SYNC_HOOKS
                self.assertEqual("python install.py setup" in out, fixed_by_setup)
                self.assertEqual("by hand" in out, not fixed_by_setup)

    def test_problem_lines_are_pinned_literally(self):
        # Independent of problem(), which builds its expected line from REGISTRATIONS the way install.py does.
        data = self.set_up()
        changed = json.loads(json.dumps(data))
        group = self.entry(changed, "PreCompact", "manual|auto", "native-event")[0]
        changed["hooks"]["PreCompact"].remove(group)
        self.entry(changed, "SessionStart", "startup|clear|compact|resume|fork", "native-event")[0]["matcher"] = "x"
        del self.entry(changed, "Stop", None, "native-event")[1]["async"]
        self.entry(changed, "Stop", None, "acceptance-gate")[1]["async"] = True
        self.assert_names(changed,
                          "SessionStart native-event: matcher (expected startup|clear|compact|resume|fork)",
                          "PreCompact native-event: missing",
                          "Stop native-event: sync (expected async)",
                          "Stop acceptance-gate: sync (expected sync)")

    def test_by_hand_hint_names_only_what_setup_cannot_fix(self):
        data = self.set_up()
        post = [m for e, m, n, _ in install.REGISTRATIONS if (e, n) == ("PostToolUse", "native-facts")][0]
        self.entry(data, "PostToolUse", post, "native-facts")[0]["matcher"] = "MARKERMATCHER"  # setup leaves it
        self.entry(data, "Stop", None, "acceptance-gate")[1]["async"] = True  # setup replaces it
        out = self.assert_names(data, self.problem("PostToolUse", "native-facts", "matcher"),
                                self.problem("Stop", "acceptance-gate", "sync"))
        self.assertIn("python install.py setup", out)
        (hint,) = [line for line in out.splitlines() if "by hand" in line]
        self.assertIn("PostToolUse native-facts", hint)
        self.assertNotIn("acceptance-gate", hint)

    def test_wrong_mode_duplicate_of_other_hooks_is_named_and_left_to_the_user(self):
        data = self.set_up()
        for event, matcher, name, extra in install.REGISTRATIONS:
            if name in install.SYNC_HOOKS:  # the acceptance gate has its own async-duplicate handling
                continue
            with self.subTest(event=event, hook=name):
                changed = json.loads(json.dumps(data))
                other = {"type": "command", "command": f'bash "/x/{RUNTIME}/hooks/{name}"'}
                if not extra.get("async"):
                    other["async"] = True
                changed["hooks"][event].append({**({} if matcher is None else {"matcher": matcher}),
                                                "hooks": [other]})
                mode = "async" if extra.get("async") else "sync"
                out = self.assert_names(changed, f"{event} {name}: duplicate (expected {mode})")
                self.assertIn("by hand", out)
                self.assertNotIn("python install.py setup", out)
                # setup never changes a hook that is already registered
                write(self.config / "settings.json", json.dumps(changed))
                before = (self.config / "settings.json").read_bytes()
                self.assertEqual(self.run_cli("setup")[0], 0)
                self.assertEqual((self.config / "settings.json").read_bytes(), before)

    def test_disable_all_hooks_is_reported_without_changing_the_verdict(self):
        data = self.set_up()
        code, report, out = self.check_with(data)
        self.assertEqual((code, report["settings"], report["drift"], report.get("hooks_disabled")),
                         (0, "ok", False, False))
        self.assertNotIn("disableAllHooks", out)
        for value in (False, "true", 1, None):  # only a JSON true switches the hooks off
            with self.subTest(value=value):
                code, report, out = self.check_with({**data, "disableAllHooks": value})
                self.assertEqual((code, report.get("hooks_disabled")), (0, False))
                self.assertNotIn("disableAllHooks", out)
        disabled = {**json.loads(json.dumps(data)), "disableAllHooks": True}
        code, report, out = self.check_with(disabled)
        self.assertEqual((code, report["settings"], report["drift"], report.get("hooks_disabled")),
                         (0, "ok", False, True))
        (line,) = [line for line in out.splitlines() if "disableAllHooks" in line]
        self.assertIn("every hook is disabled", line)
        self.assertIn("drift: no", out)
        # drift and exit code stay what they are without the key
        group, _ = self.entry(disabled, "PreCompact", "manual|auto", "native-event")
        disabled["hooks"]["PreCompact"].remove(group)
        code, report, out = self.check_with(disabled)
        without = {k: v for k, v in disabled.items() if k != "disableAllHooks"}
        self.assertEqual((code, report["settings"], report["drift"]), (1, "not-registered", True))
        self.assertEqual(self.check_with(without)[:2], (code, {**report, "hooks_disabled": False}))
        # setup ignores the key
        write(self.config / "settings.json", json.dumps(data | {"disableAllHooks": True}))
        before = (self.config / "settings.json").read_bytes()
        self.assertEqual(self.run_cli("setup")[0], 0)
        self.assertEqual((self.config / "settings.json").read_bytes(), before)

    def test_exec_form_of_every_hook_is_ok(self):
        data = self.set_up()
        bash = "C:/Program Files/Git/bin/bash.exe"
        for groups in data["hooks"].values():
            for group in groups:
                for hook in group["hooks"]:
                    path = hook.pop("command")[len('bash "'):-1]
                    hook.update(command=bash, args=[path.replace("/", "\\")])
        code, report, _ = self.check_with(data)
        self.assertEqual((code, report["settings"], report["registrations"]), (0, "ok", []))

    def test_missing_and_mismatched_registrations_get_both_hints(self):
        data = self.set_up()
        group, _ = self.entry(data, "PreCompact", "manual|auto", "native-event")
        data["hooks"]["PreCompact"].remove(group)
        post = [m for e, m, n, _ in install.REGISTRATIONS if (e, n) == ("PostToolUse", "native-facts")][0]
        self.entry(data, "PostToolUse", post, "native-facts")[0]["matcher"] = "MARKERMATCHER"
        out = self.assert_names(data, self.problem("PreCompact", "native-event", "missing"),
                                self.problem("PostToolUse", "native-facts", "matcher"))
        self.assertIn("python install.py setup", out)
        self.assertIn("by hand", out)

    def test_missing_settings_file_names_every_registration(self):
        (self.config / "settings.json").unlink()
        code, report = self.check_json()
        self.assertEqual(code, 1)
        self.assertEqual(report["registrations"],
                         [f"{event} {name}: missing" for event, _, name, _ in install.REGISTRATIONS])

    def test_unreadable_settings_exit_one_and_say_so(self):
        for text in ('{"env": {"TOKEN": "' + SECRET + '"', b"\xff\xfe\x00", "[1, 2]", "[" * 200000):
            with self.subTest(text=text[:20]):
                write(self.config / "settings.json", text)
                code, report = self.check_json()
                _, out, err = self.run_cli("check")
                self.assertNotIn(SECRET, out + err)
                self.assertNotIn("Traceback", err)
                if text == "[1, 2]":  # readable, but nothing is registered
                    self.assertEqual((code, report["settings"]), (1, "not-registered"))
                    continue
                self.assertEqual((code, report["settings"], report["drift"]), (1, "unknown", True))
                self.assertEqual(report["registrations"], [])
                self.assertEqual(self.run_cli("check")[0], 1)
                self.assertIn("settings.json could not be read", out)


class SetupTests(InstallCase):
    EVENTS = ("SessionStart", "PreCompact", "PostCompact", "PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")

    def test_shapes_setup_refuses_are_not_pointed_at_setup_by_check(self):
        cases = {"top-level list": "[1, 2]", "top-level string": '"hooks"', "top-level null": "null",
                 "hooks list": json.dumps({"env": {"TOKEN": SECRET}, "hooks": []}),
                 "hooks null": json.dumps({"hooks": None})}
        for name, text in cases.items():
            with self.subTest(name):
                write(self.config / "settings.json", text)
                code, report = self.check_json()
                _, out, err = self.run_cli("check")
                self.assertEqual((code, report["settings"], report["drift"]), (1, "not-registered", True))
                self.assertNotIn("python install.py setup", out)
                self.assertIn("by hand", out)
                self.assertTrue(report.get("shape"), report)
                self.assertEqual(self.run_cli("setup")[0], 2)  # the claim in the hint: setup refuses it
        write(self.config / "settings.json", json.dumps({"env": {"TOKEN": SECRET}}))
        self.assertIsNone(self.check_json()[1].get("shape", "absent"))
        self.assertIn("python install.py setup", self.run_cli("check")[1])

    def test_deeply_nested_settings_are_refused_like_malformed_json(self):
        write(self.config / "settings.json", '{"env": {"TOKEN": "' + SECRET + '"')
        refusal = self.run_setup()[2]
        write(self.config / "settings.json", "[" * 200000)
        before = self.snapshot()
        code, _, err = self.run_setup()
        self.assertEqual((code, err), (2, refusal))
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.backups(), [])

    def test_nested_past_the_python_limit_is_refused_like_malformed_json(self):
        # json.loads can read what the encoder behind indent=2 cannot write back (Python 3.12.1 and later).
        write(self.config / "settings.json", '{"env": {"TOKEN": "' + SECRET + '"')
        refusal = self.run_setup()[2]
        write(self.config / "settings.json", '{"x": ' + "[" * 1500 + "]" * 1500 + "}")
        before = self.snapshot()
        code, _, err = self.run_setup()
        self.assertEqual((code, err), (2, refusal))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.backups(), [])

    def test_check_does_not_point_at_setup_for_a_file_setup_cannot_rewrite(self):
        text = '{"x": ' + "[" * 1500 + "]" * 1500 + "}"
        write(self.config / "settings.json", text)
        code, report = self.check_json()
        out = self.run_cli("check")[1]
        self.assertEqual((code, report["drift"]), (1, True))
        self.assertNotIn("python install.py setup", out)
        try:
            json.loads(text)
        except RecursionError:  # Python before 3.12.1: loads shares the 1000-frame limit, so the file is unreadable
            self.assertEqual(report["settings"], "unknown")
            self.assertIn("could not be read", out)
        else:  # loads reads it, but the encoder behind setup's indent=2 cannot write it back
            self.assertEqual(report["settings"], "not-registered")
            self.assertTrue(report["shape"], report)
            self.assertIn("by hand", out)
        self.assertEqual(self.run_cli("setup")[0], 2)

    def run_setup(self, *argv):
        code, out, err = self.run_cli("setup", *argv)
        self.assertNotIn(SECRET, out + err)
        return code, out, err

    def settings_data(self):
        return json.loads((self.config / "settings.json").read_text(encoding="utf-8-sig"))

    def provost_commands(self, event):
        return [hook["command"] for group in self.settings_data()["hooks"].get(event, [])
                for hook in group["hooks"] if RUNTIME in hook.get("command", "")]

    def test_fresh_config_is_fully_set_up(self):
        (self.config / "CLAUDE.md").unlink()
        (self.config / "settings.json").unlink()
        code, out, err = self.run_setup()
        self.assertEqual(code, 0, err)
        code, report = self.check_json()
        self.assertEqual((code, report["settings"]), (0, "ok"), report)
        text = (self.config / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn(f"{BEGIN}\n# Policy\n\nline two\n{END}\n", text)
        runtime = (self.config / RUNTIME).as_posix()
        for event in self.EVENTS:
            names = {"PostToolUse": ["native-facts"], "UserPromptSubmit": ["native-facts"],
                     "PreToolUse": ["acceptance-gate"],
                     "Stop": ["native-event", "acceptance-gate"]}.get(event, ["native-event"])
            self.assertEqual(self.provost_commands(event), [f'bash "{runtime}/hooks/{n}"' for n in names], event)
        stop, gate = (group["hooks"][0] for group in self.settings_data()["hooks"]["Stop"])
        self.assertEqual((stop.get("async"), stop.get("timeout")), (True, 20))
        self.assertEqual((gate.get("async"), gate.get("timeout")), (None, 30))
        (group,) = self.settings_data()["hooks"]["PreToolUse"]
        self.assertEqual((group["matcher"], group["hooks"][0].get("async"), group["hooks"][0].get("timeout")),
                         ("Agent", None, 30))
        config = json.loads((self.config / "provost/config.json").read_text(encoding="utf-8"))
        self.assertEqual((config["mode"], config["handoff"], config["max_writers"]), ("adaptive", True, 2))

    def test_other_settings_are_kept_and_backed_up(self):
        mine = {"type": "command", "command": "my-linter"}
        original = {"model": "opus", "env": {"TOKEN": SECRET},
                    "hooks": {"PostToolUse": [{"matcher": "Edit", "hooks": [mine]}]}, "theme": "dark"}
        write(self.config / "settings.json", json.dumps(original, indent=4))
        before = (self.config / "settings.json").read_bytes()
        for argv in ((), ("--json",)):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_setup("--dry-run", *argv)[0], 0)
        self.assertEqual(self.run_setup()[0], 0)
        data = self.settings_data()
        self.assertEqual(list(data), ["model", "env", "hooks", "theme"])
        self.assertEqual(data["env"], {"TOKEN": SECRET})
        self.assertEqual(data["hooks"]["PostToolUse"][0], {"matcher": "Edit", "hooks": [mine]})
        self.assertEqual(len(data["hooks"]["PostToolUse"]), 2)
        self.assertEqual((self.backups()[0] / "settings.json").read_bytes(), before)

    def test_second_setup_changes_nothing(self):
        self.assertEqual(self.run_setup()[0], 0)
        before = self.snapshot()
        code, out, _ = self.run_setup()
        self.assertEqual(code, 0)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.backups()), 1)

    def test_existing_registration_is_not_duplicated(self):
        bash = "C:/Program Files/Git/bin/bash.exe"
        stop = {"type": "command", "command": bash, "args": [f"C:\\x\\{RUNTIME}\\hooks\\native-event"]}
        write(self.config / "settings.json", json.dumps({"hooks": {"Stop": [{"hooks": [stop]}]}}))
        self.assertEqual(self.run_setup()[0], 0)
        data = self.settings_data()
        gate = {"type": "command", "command": f'bash "{(self.config / RUNTIME).as_posix()}/hooks/acceptance-gate"',
                "timeout": 30}
        self.assertEqual(data["hooks"]["Stop"], [{"hooks": [stop]}, {"hooks": [gate]}])
        self.assertEqual(set(data["hooks"]), set(self.EVENTS))

    def test_async_acceptance_gate_entries_are_dropped_and_the_sync_one_kept(self):
        # An async copy would run beside the sync one on every Stop and spend a second push each time.
        runtime = (self.config / RUNTIME).as_posix()
        command = f'bash "{runtime}/hooks/acceptance-gate"'
        mine = {"type": "command", "command": "my-linter"}
        asyn = {"type": "command", "command": command, "async": True, "timeout": 30}
        sync = {"type": "command", "command": command, "timeout": 30}
        write(self.config / "settings.json", json.dumps({"hooks": {
            "Stop": [{"hooks": [asyn]}, {"hooks": [mine, dict(asyn)]}, {"hooks": [sync]}],
            "PreToolUse": [{"matcher": "Agent", "hooks": [dict(asyn)]}]}}))
        code, out, _ = self.run_setup()
        self.assertEqual(code, 0)
        data = self.settings_data()
        self.assertEqual(data["hooks"]["Stop"][:2], [{"hooks": [mine]}, {"hooks": [sync]}])
        self.assertEqual([h for g in data["hooks"]["Stop"] for h in g["hooks"] if h.get("async") is True
                          and "acceptance-gate" in h["command"]], [])
        self.assertEqual(data["hooks"]["PreToolUse"], [{"matcher": "Agent", "hooks": [sync]}])
        self.assertIn("async", out)
        self.assertEqual(self.check_json()[1]["settings"], "ok")
        before = self.snapshot()
        self.assertEqual(self.run_setup()[0], 0)
        self.assertEqual(self.snapshot(), before)

    def test_dry_run_names_the_async_acceptance_gate_it_would_drop(self):
        command = f'bash "{(self.config / RUNTIME).as_posix()}/hooks/acceptance-gate"'
        write(self.config / "settings.json", json.dumps({"hooks": {"Stop": [
            {"hooks": [{"type": "command", "command": command, "async": True}]}]}}))
        before = self.snapshot()
        code, out, _ = self.run_setup("--dry-run", "--json")
        self.assertEqual((code, json.loads(out)["drop_async"]), (0, ["Stop"]))
        self.assertEqual(self.snapshot(), before)

    def test_unusable_settings_are_refused_and_nothing_written(self):
        cases = {"unparsable": '{"env": {"TOKEN": "' + SECRET + '"',
                 "not an object": "[1, 2]",
                 "hooks not an object": json.dumps({"env": {"TOKEN": SECRET}, "hooks": []}),
                 "event not a list": json.dumps({"hooks": {"Stop": {"hooks": []}}})}
        for name, text in cases.items():
            with self.subTest(name):
                write(self.config / "settings.json", text)
                before = self.snapshot()
                code, _, err = self.run_setup()
                self.assertEqual(code, 2)
                self.assertIn("settings.json", err)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.backups(), [])

    def test_settings_bom_and_crlf_are_kept(self):
        write(self.config / "settings.json", b"\xef\xbb\xbf" + b'{\r\n  "env": {"TOKEN": "x"}\r\n}\r\n')
        self.assertEqual(self.run_setup()[0], 0)
        data = (self.config / "settings.json").read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf{\r\n"))
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))

    def test_markers_are_appended_when_absent(self):
        for eol in ("\n", "\r\n"):
            with self.subTest(eol=repr(eol)):
                mine = f"# Mine{eol}keep this".encode()
                write(self.config / "CLAUDE.md", mine)
                self.assertEqual(self.run_setup()[0], 0)
                body = "# Policy\n\nline two\n".replace("\n", eol)
                self.assertEqual((self.config / "CLAUDE.md").read_bytes(),
                                 mine + f"{eol}{eol}{BEGIN}{eol}{body}{END}{eol}".encode())

    def test_malformed_markers_are_refused(self):
        for data in (claude_md() + f"{BEGIN}\n".encode(), f"# Mine\n {BEGIN}\n{END}\n".encode(),
                     f"{END}\n{BEGIN}\n".encode(), f"# Mine\n{BEGIN}\n".encode()):
            with self.subTest(data=data):
                write(self.config / "CLAUDE.md", data)
                before = self.snapshot()
                code, _, err = self.run_setup()
                self.assertEqual(code, 2)
                self.assertIn("marker", err)
                self.assertEqual(self.snapshot(), before)

    def test_existing_runtime_config_is_kept(self):
        write(self.config / "provost/config.json", '{"mine": true}\n')
        self.assertEqual(self.run_setup()[0], 0)
        self.assertEqual((self.config / "provost/config.json").read_bytes(), b'{"mine": true}\n')

    def test_dry_run_writes_nothing_and_names_the_plan(self):
        before = self.snapshot()
        code, out, _ = self.run_setup("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.backups(), [])
        for word in ("settings.json", "provost/config.json", "Stop"):
            self.assertIn(word, out)
        code, out, _ = self.run_setup("--dry-run", "--json")
        plan = json.loads(out)
        self.assertEqual(sorted(plan["register"]), sorted(self.EVENTS))
        self.assertTrue(plan["dry_run"])

    def test_lone_surrogate_in_config_path_is_a_one_line_error(self):
        # Nothing is created: the path is only used to build the hook commands.
        self.config = self.config.parent / "cl\udc80aude"
        code, out, err = self.run_setup("--dry-run")
        self.assertEqual(code, 2)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertTrue(err.startswith("install.py: error:"), err)
        self.assertFalse(self.config.exists())

    def test_shell_special_characters_in_config_path_are_refused(self):
        # bash expands $, ` and \ inside the double quotes the hook command is written with.
        base = self.config.parent
        for char in ("$", "`", "\\"):
            if char == "\\" and os.name == "nt":
                continue  # a separator there, as_posix() never contains it
            with self.subTest(char=char):
                self.config = base / f"a{char}b"
                code, out, err = self.run_setup("--dry-run")
                self.assertEqual(code, 2)
                self.assertEqual(len(err.strip().splitlines()), 1, err)
                self.assertIn("register the hooks by hand", err)
                self.assertFalse(self.config.exists())

    def test_duplicate_key_settings_are_refused_and_nothing_written(self):
        write(self.config / "settings.json", '{"env": {"TOKEN": "%s"}, "env": {}}' % SECRET)
        before = self.snapshot()
        code, _, err = self.run_setup()
        self.assertEqual(code, 2)
        self.assertIn("repeats a key", err)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.backups(), [])

    def test_hooks_null_is_refused_and_nothing_written(self):
        write(self.config / "settings.json", json.dumps({"env": {"TOKEN": SECRET}, "hooks": None}))
        before = self.snapshot()
        code, _, err = self.run_setup()
        self.assertEqual(code, 2)
        self.assertIn('"hooks" is not an object', err)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.backups(), [])

    def test_failed_write_removes_a_settings_json_the_run_created(self):
        (self.config / "settings.json").unlink()
        before = self.snapshot()
        real_replace = os.replace

        def flaky(src, dst):
            if Path(dst).name == "config.json":  # a later target than settings.json
                raise OSError("disk full")
            return real_replace(src, dst)

        with mock.patch.object(install.os, "replace", flaky):
            code, _, err = self.run_setup()
        self.assertEqual(code, 2)
        self.assertIn("rolled back", err)
        self.assertFalse((self.config / "settings.json").exists())
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)

    def test_failed_write_rolls_back_settings_too(self):
        before = self.snapshot()
        real_replace = os.replace

        def flaky(src, dst):
            if Path(dst).name == "CLAUDE.md":
                raise OSError("disk full")
            return real_replace(src, dst)

        with mock.patch.object(install.os, "replace", flaky):
            code, _, err = self.run_setup()
        self.assertEqual(code, 2)
        self.assertIn("rolled back", err)
        after = {k: v for k, v in self.snapshot().items() if not k.startswith("provost/backups/")}
        self.assertEqual(after, before)


class SafetyTests(InstallCase):
    def test_config_inside_source_refused(self):
        inner = self.source / "claude"
        write(inner / "CLAUDE.md", claude_md())
        self.config = inner
        before = self.snapshot()
        self.assertEqual(self.run_cli("install")[0], 2)
        self.assertEqual(self.snapshot(), before)

    def test_source_inside_config_refused(self):
        self.source = self.config / "repo-copy"
        make_source(self.source)
        self.assertEqual(self.run_cli("install")[0], 2)
        self.assertFalse((self.config / RUNTIME).exists())

    def test_symlinked_target_escape_refused(self):
        outside = self.config.parent / "outside"
        outside.mkdir()
        link = self.config / "experiments"
        if not link_directory(link, outside):
            self.skipTest("neither symlinks nor junctions available")
        self.addCleanup(remove_link, link)  # runs before the temp dir is removed
        for command in ("check", "install"):
            code, _, err = self.run_cli(command)
            self.assertEqual(code, 2, command)
            self.assertIn("outside", err)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.config / RUNTIME).exists())

    def test_cli_entrypoint_exit_code(self):
        result = subprocess.run(
            [sys.executable, "-I", str(REPO / "install.py"), "check",
             "--source", str(self.source), "--config-dir", str(self.config)],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn(SECRET, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
