# Contributing to Provost

Provost is one person's working Claude Code setup, published as it is used.
Bug reports, runtime fixes, tests, cross-platform work and documentation
improvements are welcome. Policy changes are welcome as proposals; the policy
reflects how its maintainer works, so expect discussion before a change lands.

## Report a bug

Use the bug-report template and include the operating system, Claude Code and
Python versions, the smallest reproduction, and the expected and actual result.
Redact credentials, private paths, and private repository content.

Do not report a suspected vulnerability in a public issue. Use the private
channel described in [`SECURITY.md`](SECURITY.md).

## Changing things

- **Runtime and hooks** (`scripts/provost_runtime/`, `hooks/`): start with a
  focused failing test in `tests/adaptive/`, make the smallest coherent fix, and
  keep hooks fail-soft — a hook must never block or break a session. Hooks must
  run on bash 3.2 (macOS); `test_packaging` scans for newer constructs.
- **Installer** (`install.py`): never write outside the config directory, back
  up before writing, and keep `check` read-only. `install` never touches
  `settings.json`; only `setup` adds hook registrations to it.
- **Policy and roles** (`native/`, `agents/`): update the role table in both
  `README.md` and `README.zh-TW.md` when a model, effort or tool list changes.
- **Skills**: vendored skills stay pinned to the snapshot recorded in
  [`skills/NOTICE.md`](skills/NOTICE.md). Do not remove third-party attribution.
- Keep `README.md` and `README.zh-TW.md` consistent.

## Run the checks

```bash
python -m unittest discover -s tests/adaptive -p "test_*.py"
```

The full suite takes about an hour on Windows, and PR CI runs it on every
push. Locally you can run only the test modules your change names:
`node tools/test-map.js --base origin/main` lists them with a ready
`python -m unittest ...` line to run from `tests/adaptive`. A module is picked
when it imports, runs or spells the path of a changed file; imports between
runtime modules are not followed, and a file no test names is listed as
unmapped, so leave that one to the full suite on CI.

On Windows, also run the link check:

```powershell
powershell.exe -NoProfile -File .\tests\docs\Test-MarkdownLinks.ps1
```

To see how your working copy differs from your own live setup:

```bash
python install.py check
```

## Check the hooks against the real Claude Code

```bash
python tools/verify_hooks.py              # this repository's hooks
python tools/verify_hooks.py --installed  # the installed runtime, read-only
```

Run it by hand before an install and after a Claude Code update; never in CI, because it needs a login and spends
quota (about 0.01 USD on Haiku). It starts `claude -p` with your user settings ignored and only the hooks of
`install.REGISTRATIONS`, in a temp folder with its own Provost home, and prints PASS, FAIL or SKIP per step: the
session start hooks run, a card is recorded, `/compact` hands the card back through `SessionStart:compact`, the model
quotes it, and a new session lists the work without its content. Exit 0 all pass, 1 a step failed, 2 it could not run
(no claude, not logged in, API error, timeout). A failed run keeps its temp folder with the stream of each call.

It does not check the acceptance gate's block: Claude Code refuses an unattended write into `.claude/`, and the gate
only counts files the session wrote itself. `PreCompact` and `PostCompact` are seen only through their effect
(`compaction.json`); the asynchronous `Stop` hook is cancelled when `claude -p` exits, which is not a failure.

## Pull requests

Describe the change, the evidence (tests run, live check), and any behaviour
that changes for existing installs. CI must pass: the runtime and installer
tests on Windows, Ubuntu and macOS, the docs link check on Windows and the mods
checks on Ubuntu.
