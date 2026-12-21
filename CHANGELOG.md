# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

The repository is now the source of truth for the setup in daily use: the
orchestration policy, its roles and the handoff runtime, installed by copying
into the Claude config directory. The graduated-governance design (Tier 0/1/2)
and the plugin distribution are archived at tag `archive/tier2-foreman`.

### Added

- Cost tools: prices for Opus 5.6 and Sonnet 5.6 (same as 5.5) in `tools/dispatch-report.js` and `tools/audit/`. `measure.js` and `measure2.js` now name any model without a price on stderr; before, its cost was left out of the totals with no message. A test keeps the four price tables equal.
- `tools/verify_hooks.py` (#142): runs the hooks under the real `claude -p` and prints PASS, FAIL or SKIP per step (start, record, compact, answer, new-session), so a Claude Code update that changes hook events or payloads is noticed. User settings are ignored, only the hooks of `install.REGISTRATIONS` load (`--installed` takes the installed runtime, `--hooks DIR` another), and a temp Provost home keeps the real store untouched. Exit 0 all pass, 1 a step failed, 2 could not run. By hand only, never in CI (login, quota); it does not check the acceptance gate's block. `tests/adaptive/test_verify_hooks.py` runs it against a stub `claude`. See `CONTRIBUTING.md`.
- `tests/adaptive/test_properties.py` (#142): seeded random property tests, stdlib only, for `search.redact` and the log `redact` (only the chosen entry's content leaves the log, every other line stays byte for byte), `acceptance.digest` and `canonical_files` (spelling, order, duplicates and line endings do not change it; content, a new or a removed file do), `migrate` (every decision and claim imported once, a second apply imports nothing, sources untouched) and `prune` (only sessions past their age go; the kept session and unmigrated decisions stay byte for byte). A failing seed shows in the subTest and replays alone.
- `.claude/code-review/eval/`: an eval set for the official `/code-review` with six merged PRs of this repository, three that shipped a bug and three similar ones (`claude code-review eval show`). Results stay local.
- `tools/test-map.js` (#142): lists the `tests/adaptive` modules (and `tools/tests` files) that name a changed file, with a ready `python -m unittest` line, the files no test names (run the full suite on CI) and, with `--times <csv>`, the estimated time; `--base <ref>` takes the branch's changes. It follows test helpers but not imports between runtime modules, which stay with PR CI. `CONTRIBUTING.md` shows it under "Run the checks".
- `record` rejects a malformed `sources`, `assignments`, `new_decisions` or `new_evidence` entry with a `detail` naming the first bad entry and the shape it expected (`sources[0]: expected {kind: "file"|"url", ref: non-empty string, item?: string}`; the detail never echoes the value), and the SessionStart record contract states the `sources` shape and the evidence `state` values (#103). The error codes and what each accepts are unchanged.
- Dispositions check (#155): the synchronous `Stop` hook (`hooks/acceptance-gate`, new `provost_runtime/dispositions.py`) blocks the turn end once per finished `code-reviewer` review whose report has Important findings when no main-session text after its result has a `Dispositions:` line, naming the review and the expected line. A per-review marker under `<config dir>/cache/acceptance/`, written on the `code-reviewer` dispatch's `PreToolUse`, keeps the bash-only fast path for sessions without a pending review (an unfinished review is dropped 4 hours after its dispatch, and `prune` removes leftover markers with the push counters); a background review's report is read from its hand-back message or task-notification, including the `queued_command` attachment lines a mid-turn delivery writes; the block does not spend the acceptance gates' push budget, and running background work, a `needs input:`/`failed:` line, a subagent's `Stop` and any error end the turn as before. See `docs/native-handoff.md`, "Dispositions check".
- Acceptance of UI work, from a pilot on a page redesign. `skills/create-verification-skill/` is new and installs with its reference and notice: `/create-verification-skill` generates a project-local `verify-<app>` skill and a feature map whose states become acceptance gates. Policy §6: a change to what a user sees or does settles three to six usability statements first, every variant is checked against them before the user picks, and the task plans an acceptance report as a deliverable with its own gate; a state the owner accepts as not captured stays in the file as a `human` gate; a verifier finding that lies in the source stops for the user's ruling, and only that ruling may reword a statement or `check`; evidence is captured once on the judged content; for a verifier-judged gate `tree` is the capture's tree and `ranAt` the verdict time. `acceptance-verifier` gives each usability statement its own verdict, names the parts no evidence covers, reports anything that covers content, and says when a finding also shows in the source.
- `tools/audit/measure2.js` measures a time window: `UNTIL` cuts records, `SFROM`/`SUNTIL` keep only main sessions that started in a range, `NOSUB=1` skips subagent transcripts, and a new summary line prints turns (`turn_duration`, de-duplicated by uuid across resumed transcripts), push-only requests per turn and the ceremony share. Without the variables the class lines are unchanged. `docs/analysis/2026-11-19-remeasure.md` records the 2026-11-19 re-measure of the 2026-11-12 audit with these options; compare the push-only ratio only with same-method numbers (the audit's 0.53 used turn counts that count resumed transcripts twice; the same-method baseline is 0.587).
- `tools/audit/count_verified.js`: counts the `Verified:` trailers on agent commits (#142): per kind, `none` with or without a reason, and commits that lack one. Agent commits are the ones with a `Claude-Session:` or `Co-Authored-By: Claude` line; GitHub squash merges that split the trailer block still count.
- `tools/memory-review.js`: a read-only report of stale auto memory. It lists
  every `<config>/projects/*/memory` dir on each run, so a new project is covered
  with no setup, and suggests fixes for overdue follow-up dates, bloated memory
  files, index problems (missing, oversize, broken or missing links) and old
  status words such as `CURRENT`. It never edits a file. Its output can quote
  private memory text, so read it before sharing.
- `tools/reviewer-cases.js commits` (#142 item 3): lists clean-case candidates from git
  alone, since Claude Code deletes transcripts after 30 days, the same age a clean case
  needs. It keeps single-parent commits at least `--fix-days` (30) old with 250 to 1250
  changed lines (`--min-lines`, `--max-lines`) that no later fix or revert commit touched,
  with the suggested claim per row. `candidates` no longer takes a merge commit named in a
  claim (such as "based on main 2246db3") as the head (#154).
- Reviewer eval lessons from pstack (#56): `reviewer-eval.js run --inject
  DEST=SRC` puts files such as the current `REVIEW.md` into the archived tree, so
  an eval sees the context a real review sees; the temp tree is now `wt-*` with
  the diff at `.changes/change.patch`, so no path says "review" or "eval". New
  `rescore --run NAME[,NAME]` re-scores saved reports with a blind judge model
  (default `sonnet`) that sees only the expected defect, the fix diff and the
  findings relabelled F1, F2…, next to the ±10-line score. `run` and `rescore`
  append a row to `evals/reviewer/decisions.tsv` (`--hypothesis`, empty
  `verdict`). Temp-tree cleanup retries and no longer aborts a run on EPERM.
- `code-reviewer` gives each `Important` finding a `Reproduce:` line (or
  `Reproduce: none — <why>`); §3 adds the `unproven` disposition for a finding
  whose reproduction does not show the failure, handled as a `Nit`; and
  `dispatch-report.js --reviews` counts `unproven` and includes it in precision.
- Acceptance gates, first slice (#44): `hooks/acceptance-gate`, registered for
  `Stop` as a synchronous hook, blocks the main turn end while an acceptance file
  the session wrote (`<cwd>/.claude/acceptance/*.json`, written by its main
  transcript with Write, Edit or NotebookEdit) has a non-`human` gate `pending` or `fail`,
  or is malformed; the reason lists every unmet gate id and the file path. Without
  an acceptance directory it exits before starting Python; any internal error ends
  the turn. The schema and settings entry are in the operations guide;
  `install.py setup` registers the hook and `check` reports `not-registered`
  without a synchronous registration.
- Acceptance gates, exemptions and push budget (#45): the acceptance `Stop` check
  ends the turn with no decision for a subagent's `Stop` (`agent_id`), while
  `background_tasks` is non-empty, and when the answer has a `needs input:` or
  `failed:` line (bullet, quote or bold prefix allowed). It blocks at most three
  times per episode (the reason says `push 1/3`); a `Stop` with no unmet gate or
  the person's next prompt (`hooks/native-facts`, `UserPromptSubmit`, also with
  handoff off) starts a new episode. The per-session count lives in
  `<provost dir>/cache/acceptance/<session_id>.pushes`; a counter error never
  blocks.
- Acceptance gates, stale evidence (#46): a `machine`, `live` or `visual` gate that
  passed before the session's last main-session edit (read from the transcript) is
  stale and holds the turn end until it is re-run.
- Acceptance gates, dispatch reminder (#47): `hooks/acceptance-gate` is also
  registered for `PreToolUse` with matcher `Agent` (synchronous). When the main
  session dispatches `implementer`, `implementer-sonnet` or `mech-executor` while
  the session has an acceptance file and the brief does not mention any session
  file's name (so `.claude/acceptance/<name>` and absolute paths count), it returns
  additional context asking to cite the file and, for visual gates, the fixture
  data and screenshot output directory. Advisory only: never a deny; other roles,
  a cited file, subagent dispatches, no session file or any error return nothing.
  `install.py setup` registers it and `check` reports `not-registered` without it.
- Acceptance gates review fixes: the block reason states the current UTC time and
  `ranAt` must be that clock with a zone; a passed gate whose `ranAt` has no time
  zone is stale once the session has edited; an unreadable edit history no longer
  drops the check, so pending and failed gates still hold the turn; the policy
  says a `needs input:` or `failed:` line must be on its own line.
- Acceptance gates clock and guide path: a passed `machine`, `live` or `visual`
  gate whose zoned `ranAt` is more than 5 minutes after the current UTC time is
  stale even without an edit (Windows PowerShell's `date -u` prints local time
  labelled `Z`); the block reason gives both the Bash and the PowerShell clock
  commands and the absolute path of the operations guide, computed from the
  runtime root so it resolves in the installed runtime. The policy and
  `acceptance-verifier` point at `~/.claude/provost/runtime/native-pilot-v1/docs/native-handoff.md`,
  and the policy sends the judging of captured `visual`, `live` and threshold
  evidence, not its capture, to `acceptance-verifier`.
- `python install.py setup`: a one-step install that also appends the
  `claudex-native` markers to `CLAUDE.md` when there are none, adds the missing
  hook registrations to `settings.json` (other values kept, invalid JSON
  refused, nothing printed from it) and writes a default `provost/config.json`,
  all under the same backup and rollback as `install`. The README's manual hook
  list now includes the `Stop` registration it was missing.
- Native handoff runtime (`scripts/provost_runtime/`, `hooks/native-event`,
  `hooks/native-facts`): sealed per-session record chains shared by a checkout
  and its worktrees, compaction recovery, facts capture and reminders, decision
  search, retention and prune.
- `install.py`: installs the runtime, roles, policy section, skill and tool into
  the Claude config directory with backups, a manifest and rollback; `check` is
  a read-only drift report that also says whether the hooks are registered.
- `native/CLAUDE.native.md`: the orchestration policy (difficulty × risk
  classification, evidence-based review, R2 stop, writer budget, Completion
  Contract), installed between markers in `CLAUDE.md`.
- Eight roles in `agents/`: `Explore`, `mech-executor`, `test-analyst`,
  `implementer-sonnet`, `implementer`, `general-purpose`, `code-reviewer`,
  `architecture-reviewer`.
- `tools/dispatch-report.js`: cost and outcome report of past dispatches.
- CI for the runtime and installer on Windows, Ubuntu and macOS, and a Markdown
  link check.
- Policy §11 Compact instructions: compaction summaries also separate verified
  from unverified work, list what is still running or uncommitted, and carry
  open questions with their options. A 2026-10-13 baseline of 44 compactions
  found no context-loss corrections; these were the only gaps against
  ctx-handoff-mod's handoff checklist. Summaries also keep attribution (hook
  output and injected context are never written up as user requests) and copy
  forbidding and secret rules word for word, after ctx-handoff-mod 0.7.0.
- Declaration reminder: an async `Stop` hook (`hooks/native-event`) scans the
  transcript bytes added since its last scan for the policy §1 `分類:` line and
  for main-session repo edits; when files were edited before any declaration,
  the next prompt's `native-facts` context asks for it, once per window (until a
  `record` with phase `done`). `install.py check` now also requires the `Stop`
  registration.
- Policy §6 task list: an approved plan of three or more steps is recorded with
  `TaskCreate` before the first step starts, and each step is set
  `in_progress` and `completed` with `TaskUpdate` as work moves, so the whole
  plan and its progress stay visible (a task-board mod reads this list).
- Reviewer eval cases, first slice (#56): `tools/reviewer-cases.js candidates`
  lists code-reviewer dispatches from transcripts whose cwd is in a repo, takes the
  first commit within 3h as `head` (its parent as `base`), and classes each as
  `defect` (a later fix or revert commit changed lines `head` introduced, found
  with `git blame`), `clean` (no such fix after `--fix-days`, default 30),
  `pending-age` or `skip`; `save` writes a confirmed case to
  `~/.claude/provost/evals/reviewer/cases/<id>/case.json` and never overwrites.
  Read-only over git; runs from a repo checkout, not installed.
- Reviewer eval runner, second slice (#56): `tools/reviewer-eval.js run` unpacks
  each case's `head` with `git archive` into a temp dir (the source repo is never
  checked out), writes the `base..head` diff to `.review/diff.patch`, runs
  `claude -p --agent code-reviewer` there with only Read, Glob and Grep and the
  role's model and effort, and scores its `I<n>` findings: hit (expected file
  within ±10 lines), file-only hit, and false alarm on clean cases. Rows go to
  stdout and `~/.claude/provost/evals/reviewer/runs/<UTC>-<label>.tsv`; the
  summary gives recall, file-only recall, false-alarm rate, mean Important and
  total cost; `--max-cost` stops after the case that crosses the ceiling. Each
  case's reviewer report is saved verbatim as
  `runs/<UTC>-<label>/<id>.md` (`<id>.err.txt` with the reason and the first
  4000 characters of stdout and stderr for an error without result text) and
  linked in a `report` column, so a score can be audited.

### Changed

- Roles `implementer`, `implementer-sonnet` and `mech-executor` may commit when the brief tells them to, says they work in their own isolated worktree and names the main session's checkout; before, the role files forbade it, so partial work could be lost when the worktree was cleaned up. Creating branches, pushing and installing packages stay forbidden.
- Policy §2 and §10: two conflicts found by a prompt audit. A simple task skips implementation roles and the Completion Contract, but its review follows the risk axis (§3) instead of being ruled out; an undiagnosed bug stays with main (§4), and `implementer` at `effort: high` takes a fix whose cause main has narrowed but not confirmed. `implementer-sonnet`'s description matches.
- Policy §3 (#174): the `Dispositions:` line goes in the final reply of the turn that settles the findings, not before a tool call. Claude Code stored 31% of the main-session messages with text before a tool call as a reworded `narration` block (2026-11-30 to 2026-12-18), and a line in one cannot be read by the `Stop` check or `tools/dispatch-report.js`.
- `code-reviewer` states what an `Important` finding is (#142): a reachable input or sequence and the wrong result it produces at the change's head. A finding is a `Nit` instead when another layer prevents the outcome, when the spec, ticket or a code comment names the limit as known or deferred (describing the behavior is not enough), when the claim or a comment says the code is not wired in yet (a defect in what the change claims to add stays `Important`), or when it needs an event the reviewer cannot show happens. On the 16 judged and clean eval cases, Important findings judged real but minor fell from 11 of 21 to 4 of 18 while all 8 judged defects were still found; 2 of 8 clean cases still got an Important finding (same as before), which the owner accepted.
- `tools/reviewer-eval.js run --agent-file PATH` reviews with a candidate `code-reviewer` agent file instead of the installed one (#142): its model, effort, tools and prompt reach the CLI in memory as `--agents` JSON under the name `code-reviewer` (the `--agents` entry wins over the installed definition), so the review prompt is unchanged and `~/.claude/agents` is never written. The path and the first 12 hex of its sha256 go to the stderr summary and the `injected` column of `decisions.tsv`.
- `tools/reviewer-cases.js commits` treats a commit and its rebased or cherry-picked copies (same `git patch-id --stable`, computed in one batch) as one commit: a later fix that blamed any copy marks the group fixed, and the group is listed once, as the copy reachable from `HEAD`. The summary line gains `dup=N` for the dropped copies.
- `tools/dispatch-report.js --reviews` reads looser `Dispositions:` lines (#155): list or bold prefixes (`- Dispositions:`, `**Dispositions:**`), the full-width `；` separator, entry prefixes (`#88 I1 fixed`, `cr I1 fixed`), ranges (`I1-I3 fixed`) and blanket forms (`all fixed`, `全 fixed`) that apply to every Important id of the matched review. On the 2026-11-13..11-27 transcripts this recovered 5 of 93 unrecorded reviews, so the gap is missing lines, which the new Dispositions check targets.
- `implementer` and `implementer-sonnet` stop on the governance triggers as policy §3 defines them: auth, credentials, secrets and crypto count when the change alters how they decide, persist or protect, not for UI, wording, tests or behavior-preserving refactors of such code; serialization, a dependency boundary and release or deploy are added. The roles kept the list from before §3 was narrowed, so a worker stopped on work main had classified R1, and `implementer-sonnet` contradicted its own routing stop.
- Policy §6: variants before a visible change now have a checkable trigger. A change that adds something to a screen or rearranges what it shows, with no mockup, gets at least two variants for the user to pick from; rewording, recolouring or a fix needs none. The old trigger, "when the look matters", let a real UI task add a line to a card without any variant.
- `skills/create-verification-skill/`: rules for apps that are not a web page with data fixtures, from its first run on an unfamiliar project (a browser extension). A scenario can be a sequence of actions the capture performs; a product can have two kinds of user whose evidence shares one state id; a step can leave a call open. The skill now covers surfaces without an address, content that scrolls inside a container, runs that take over the desktop, one instance per machine, parts the host draws, several built artefacts, setup steps left to the user, and a missing download found only when the prerequisite check runs. A failed state's before file is held back until the state is reached, and the proof run corrects rows that described the app wrongly.
- Prompt-audit wording fixes: `code-reviewer` caps `Nit` findings at three
  unless the repository's `REVIEW.md` sets another number, which settles which
  limit wins when the two differ; the `handoff` skill names the refused
  `decisions` and `evidence` fields without calling them "old".
- Dispositions reasons are checkable (#142, measured on #56): an `intentional`
  reason names where the decision is written down, and an `unproven` reason
  names the run that did not show the failure; a finding whose `Reproduce:`
  step never ran is not `unproven`. Since 2026-10-01, 2 of the 3 findings main
  dropped were real defects fixed later: one marked `intentional`, one marked
  `unproven` without a run.
- Verification rules from the Claude Code team's verification article (#142).
  A change that edits `REVIEW.md` is classified and reviewed by the base-branch
  copy, which main pastes into the `code-reviewer` brief. `REVIEW.md` lists its
  past misses as reliability checks, each with a trigger, a check and the source
  commits, and says when a new check may be added. A test that fails now and
  then when run alone is root-caused or deleted with the reason, never retried
  or slept into passing. Every commit carries a `Verified:` trailer naming the
  evidence kinds that passed, or `none` with a reason.
- `code-reviewer` ends a report that has an `Important` finding with one line
  that shows the `Dispositions:` answer the caller owes, naming that report's
  ids (#126). Measured over 2026-10-31 to 2026-11-12, 39 of 50 reviews with
  `Important` findings have no `Dispositions:` line the report tool can read,
  so the reminder now arrives with the report instead of resting on the policy
  text alone.
- CI covers more (#121): the runtime tests also run on Python 3.12 (one extra
  job on Ubuntu), the `mods` job installs a pinned Claude Code CLI version
  instead of the latest, and it runs `tools/tests/*.test.js` with `node --test`.
- Handoff guidance steers to one `record` per save (#114). The SessionStart text,
  both `native-facts` reminders, the operations guide and the handoff skill now
  say that `record` returns the new `revision`, which is the next `--expected`
  for the same work, so `status` is needed only for a session's first save, after
  a compaction or resume, on a conflict, or for another work. `--input
  <payload-file>` stays the form the texts steer to (worktree guards refuse
  heredocs). No CLI or store behaviour changed.
- Policy §4 ties the writer cap to isolation. Writers sharing one checkout keep
  normal cap 2, burst 3 (`max_writers`/`burst_writers`, now labelled "shared
  checkout writers" in the SessionStart context). Writers each in their own worktree
  have no fixed cap once every task passed the dependency and ownership checks,
  files several tasks would touch were landed first by one preparatory slice,
  and the machine can hold the wave; a wave larger than six states why. Full-suite
  runs are limited to one at a time (two when light), a failure seen only under
  parallel load is rerun alone first, and main merges isolated branches one at a
  time. Measured 2026-10-11..11-12: writer time at concurrency 1 fell from 90% to
  75%, and the user lifted the cap by hand in four sessions (5, 5, 5 and 7
  worktrees) whose branches merged with no or trivial conflicts after a shared
  preparatory commit; what actually limited waves was dependency chains and
  machine load (full suites running out of memory, timing tests failing under
  load).
- Policy §10 says what to do when `code-reviewer` fails for a reason other than
  Fable quota exhaustion: no model override, but retry the same review once a
  transient cause clears (a network error, a 429 after its wait), and report a
  blocker only when the cause persists or the run was refused. The old wording,
  "reported as blockers, not routed around", could be read as "never retry". The
  "Prompting Claude Fable 5.2" guide says the model follows such cautions
  closely and stops retrying, which matters in the long unattended runs §10 now
  puts Fable on.
- Policy §10 suggests Fable at `high` instead of `medium` for long unattended
  runs. The "Prompting Claude Fable 5.2" guide says the model stops early more
  often at `low` and `medium`, and puts long unattended runs at `high`. The rest
  of that guide needs no change here: the policy has no lines that tell the model
  to think less, show its reasoning, or follow a hard style rule, and §4 already
  forbids subagents that check main's own work.
- Second prompt-audit pass: §8 names the Matt skills only the user can invoke
  (`/to-spec`, `/to-tickets`, `/implement`, `/implement-spec`), `architecture-reviewer`
  tags and numbers findings as §3 expects, and both implementers also stop on
  crypto, payments and cross-repo work.
- Policy prompt-audit follow-ups: §6 describes the Stop hook as it behaves since
  #96 (a malformed file blocks, an unchanged all-stale state is not repeated after
  a prompt); §4 sends a `live` gate to `acceptance-verifier` only when its result
  needs interpretation; the pixel-compare rule moves from the §3 negative list to
  the §6 gate rules; §3 drops "as before".
- Reviewer noise is now measurable (#56): `code-reviewer` numbers each `Important`
  finding `I1`, `I2`, …; policy §3 asks main to write a `Dispositions:` line
  (`fixed`, `rejected`, `intentional` or `moot`, with a reason unless `fixed`)
  after reading a report; `tools/dispatch-report.js --reviews` lists each review
  with its counts and prints per-model precision (fixed over decided) on stderr.
- Repository review floor (#72): policy §3 reads an `## Always review` section
  in the repository's root `REVIEW.md` while classifying; a change touching a
  listed path takes at least the listed tier (R1 or R2), the declaration names
  the path, and the negative list cannot lower it. This repository lists
  `hooks/**`, `scripts/provost_runtime/**` and `install.py` at R1.
- Policy §6 names `acceptance-verifier` as the judge of a performance gate, a
  threshold gate, so the "machine-only acceptance gets no verifier" rule in §4
  no longer leaves the verifier's threshold evidence check unused.
- Evidence rules beyond the UI, from pstack's `benchmark-checklist`, `tdd` and
  verification guide: a bug repro's failing run must fail for the reported
  reason; a performance number carries its range and error count; a new §6 row
  makes a storage or side-effect change read the written value back from where
  it lands. `acceptance-verifier` marks a threshold gate BLOCKED when its
  evidence lacks the run count, median and range, matched build and data, error
  count or limiter.
- Policy §6 task-type table names what counts as evidence for each type,
  borrowing the per-type playbooks of pstack (MIT): a bug repro runs on the
  surface where the bug was reported, a refactoring is pinned before it changes,
  a performance number needs a baseline, matched builds, repeated runs and a
  named limiter. A gate passes only on evidence from the surface it names, and
  its `check`, `source`, baseline or fixture data is never edited to make it pass.
- §3 review triggers, after an audit of 86 `code-reviewer` dispatches (92% had a
  real trigger; the misfires were live-verifiable windows, R2 labels on
  behavior-preserving work, and reviews dispatched under a stale declaration):
  a UI change whose failure shows on any screen you can drive (browser, native
  window, popup, CLI) closes with live verification; auth, secrets and crypto are
  R2 only when the diff changes how they decide, persist or protect; every
  reviewer dispatch names its row or R2 trigger; a code deletion that build,
  typecheck and grep can verify joins the negative list.
- `install.py` writes a managed file in place when replacing it is denied (seen
  on Windows for `~/.claude/agents/*.md`); the write still sets the file mode, is
  backed up first and rolled back like any other, including a write that fails
  partway.
- `general-purpose` runs on Sonnet at high effort (was Opus at medium). Its
  work is research, spikes, document comparison and proofreading; output is
  about 7% of its cost, so the saving comes from the model price and high
  effort keeps the checking depth. It matches the `implementer-sonnet` setup
  that passed its trial.
- Policy §10 routing: a plain `implementer` dispatch names the design choice it
  leaves open, otherwise the slice is `implementer-sonnet`'s, and fixed-content
  briefs (exact-spec UI, listed review fixes, selector or harness updates,
  supplied docs) are named as Sonnet work. The `effort: high` triggers are
  narrowed: lifecycle excludes plain error handling, security means changing how
  auth, approval, secrets or crypto behave (not renames nearby), an open root
  cause needs a known defect, and "significant implementation tradeoffs" is
  dropped. The dispatched role must match the declaration. An audit of 135 Opus
  dispatches found 34 of 57 plain `implementer` slices fit Sonnet.
- Prompt audit follow-ups: the handoff skill takes the runtime and operations
  guide paths from the SessionStart `Runtime:` and `Operations guide:` lines
  instead of a plugin-era `<plugin-root>` placeholder; policy §1 cadence lets
  the turn-end `PushNotification` come before the one-sentence plan; the
  implementer roles say "Add tests" where "Commit tests" read like a git commit.
- `code-reviewer` tags each finding `Important`, `Nit` (at most three) or
  `Pre-existing`, opens its report with the count per tag, cites the file and
  line read for each defect, reads a root `REVIEW.md` when present, and on a
  re-review covers only the fix diff without repeating findings. Policy §3: only
  `Important` findings reopen work, and after two fix-and-review rounds with
  `Important` findings left, main reconsiders the approach and reports to the
  user instead of a third round. Policy §10: a defect escaping work that
  `code-reviewer` passed is reported with the reviewed commit, as a future
  reviewer eval case. Added this repository's `REVIEW.md` and a "How to revert"
  section in the PR template. Follows the Claude Code team's code review
  write-up (review convergence, finding tags, `REVIEW.md`).
- Policy §5 risk escalation agrees with §3: R1 found mid-task is finished and
  then reviewed, as when declared up front; only R2 found mid-task stops for the
  user. The old rule stopped on any risk increase, which contradicted §3's R1.
- Policy follow-ups from a prompt audit: the Claudex bridge session scope and the
  `claudex-foreman` suggestion are gone, since the bridge is no longer used; the
  §6 mockup step applies before any spec, including a moderate task's Completion
  Contract; discussion uses `/grill-with-docs` in a repo and `/grill-me` outside
  one; §7 states what `/implement-spec` authorizes (its integration branch,
  worktrees and draft PR, not a merge into the default branch); §10 drops
  "pilot" from its heading.
- Policy §6 covers UI work without a design mockup: each state becomes a `live`
  gate judged against the spec or issue, never a `visual` gate with nothing to
  compare against. When the look matters, a mockup is settled after `grilling`
  and before `/to-spec` with `prototype`, and a screenshot per state is saved as
  the gate `source`.
- Handoff records are state cards per (session, work_id) (#18): `record` checks
  `--expected` against, appends to and trims (newest 5) only the chain of the
  payload's work_id, so recording one work no longer overwrites another's. The
  session's current card is its most recently written one; `status --work
  <work_id>` reads another work's card and `status` lists the session's
  `other_works`. Single-work sessions behave as before, and existing single-chain
  sessions are read without migration (the chain belongs to its head's work_id).
- Decisions and evidence move to an append-only decision log per work_id (#19),
  shared by a checkout and its worktrees at `<repo dir>/logs/`. `record` takes
  `new_decisions` / `new_evidence` (only what is new), appends them under a
  per-work lock with runtime-assigned ids (`D1…`, `E1…`) and returns them as
  `log_entries`; a replayed request appends nothing twice, and a torn last line
  is ignored on read and cut by the next append. **Record schema 2:** cards no
  longer carry `decisions` / `evidence`, and requests using those fields are
  refused (`LEGACY_FIELDS`, with a `detail` naming the new fields). Schema 1
  cards stay readable. `status` adds `log` (the newest 10 entries of the shown
  work) and its template has the new fields.
- The decision log is complete (#20–#29, spec #17). **Schema 2** splits a record
  into a state card per (session, work_id) and the per-work decision log.
  `record` rejects broken entries, returns soft `warnings` and an `echo` of the
  work, and links corrections with `supersedes` / `updates`; `record --join`
  joins another session's work; phase `done` closes a work. Snapshots hold every
  open card, and `resume --work <work_id>` (repeatable) picks works, with
  `WORK_CHOICE_REQUIRED` when several are open. Compact and resume inject the
  card, open evidence and newest decisions; startup, clear and fork list
  joinable works. `search` covers the logs (`--work`, `--kind`, `--show` with the
  chain). New commands: `migrate [--apply]` imports schema 1 decisions and
  evidence, and the maintainer-only `redact` (deny it to the model with a
  permission rule). `prune` lists `idle_logs` and keeps sessions with
  `UNMIGRATED_DECISIONS`. **`prune` no longer writes the archive**; existing
  archive files stay searchable. `install.py` now installs the `/handoff` skill,
  keeping a differing local copy beside it before the first overwrite. Rollout
  order: merge → `install.py install` → `migrate` dry run reviewed by the user
  → `migrate --apply` → only then `prune --apply`. Rollback limits are in the
  guide under [Migrate](docs/native-handoff.md#migrate) and
  [Redact](docs/native-handoff.md#redact).
- Routing for the rarely dispatched roles (1.0% and 0.4% of 838 dispatches,
  2026-09-06..10-17). Policy §2: same-shaped edits across 5 or more files are
  機械, not 簡單, and main doing them needs a named blocker; 機械 also covers
  wording/version changes and docs or tests whose content the brief supplies.
  §3/§4: the planned final verification goes to `test-analyst` when the suite is
  slow or noisy (e2e/Playwright, full multi-language suites), which is not
  double-checking. The `mech-executor` and `test-analyst` descriptions say the
  same. SessionStart warns when `CLAUDE_CODE_SUBAGENT_MODEL` is set, since it
  overrides every role's model frontmatter (idea from pilotfish).
- `install.py check` requires every hook registration that `setup` writes (#113): all
  eight entries, each with a matcher that covers the registered one and in the
  registered sync mode. Before, it looked at four events and at neither matcher nor
  sync mode, so a missing `UserPromptSubmit`, `PreCompact` or `PostCompact` entry read
  as `ok`. Each unmet entry is named (`<Event> <hook>: missing`, `matcher (expected
  ...)` or `sync (expected ...)`) in the text output and in a new `registrations` list
  of `--json`; nothing from `settings.json` is printed. A matcher is judged by coverage
  (absent, empty and `"*"` cover everything; lists may be reordered or split over
  groups); regular expressions are not evaluated and are reported as `matcher`. A
  `settings.json` that cannot be read is still `settings: unknown`, but now counts as
  drift: `check` exits 1 instead of 0.
- Facts fold: one git call fewer per repository (#123). The branch and the
  uncommitted entries come from one `git status --porcelain=v1 -z --branch` call,
  so `rev-parse --abbrev-ref HEAD` is gone and a repository costs two child
  processes (status, log) instead of three. Stored facts are unchanged for a branch
  with or without upstream and for a detached HEAD (`HEAD`). A branch whose name is
  ambiguous with another ref (a branch `v1` beside a tag `v1`) is now stored as `v1`
  where `rev-parse --abbrev-ref` gave `heads/v1`. A repository without
  commits now stores its unborn branch name instead of keeping the previous value;
  its `error` still reads `GIT_FAILED`, from the log step. Branch and uncommitted
  entries now fail together and keep their previous values together: when
  `git status` fails, the branch keeps its previous value along with the dirty list.
- `tools/dispatch-report.js --reviews` gives a `Dispositions:` line to the finished review
  of the session with Important findings and no line yet for which the line records the most
  findings (the latest on a tie), so a line written after a fix and re-review counts for the
  first review instead of the re-review; when no review qualifies the latest review gets it
  as before. The transcripts root is `$CLAUDE_CONFIG_DIR/projects` when that variable is set
  (#126).
- The startup menu's `work_states` checks each store directory for links once per call
  instead of once per card, and no longer reads the first record of each session twice.
  Every card and index file it reads is still checked, writes still check every path
  component on every call, and the returned value is unchanged. The link check (`guard`)
  now makes one `lstat` per path component instead of `is_symlink()` plus `lstat()`, with
  the same result. On a copy of a store with 31 sessions and 197 cards, one call went from
  5,523 stat calls to 691 and from 272 file reads to 241 (#133).
- Prompt audit (2026-11-30): `general-purpose` drops "Use only the tools needed for your assigned task", which newer models follow literally by reading and checking less; its ownership and writer-budget limits are unchanged.

### Fixed

- `tools/audit/count_verified.js` reads a date given to `--since` or `--until` as that whole local day; git filled it in with the time of the run, so the same range counted differently in the morning and in the evening. It also ignores an inherited `GIT_DIR`, which made it read another repository.
- `tools/reviewer-cases.js commits` escapes `|` in its Markdown table; a subject with a pipe shifted the columns.
- `tools/memory-review.js` reads a `~MM-DD` follow-up as the year nearest the file's modified date, so one written in December for January is no longer reported as almost a year overdue, and reports a memory file it cannot read as a C3 finding instead of crashing or dropping the whole project from the report.
- The tool tests that build git fixtures drop the inherited git variables first (`tools/tests/_git-env.js`); run from a git hook they wrote `user.name=Test` and `commit.gpgsign=false` into the real repository's config.
- Dispositions check and `tools/dispatch-report.js --reviews` (#174) read five more forms of the line that sessions write, with the same grammar in both: a role prefix with digits glued to the id (`R2-I1 fixed`; a prefix that is itself an id, as in `I1-I2fixed`, is still no entry), a review name before the word in a list item (`- Re-review run fix — Dispositions: I1 fixed`, separated by an en or em dash with whitespace on both sides), one nested level of parentheses in the head label (`Dispositions（Re-review fix diff (code)）:`), backticks around the line or its head when it is not a list item (in a list item they stay a quotation), and a middle dot with whitespace on both sides between entries, like `;`. A `Dispositions` in the middle of a sentence is still no line, and the rule matching groups to reviews is unchanged.
- Dispositions check (#174): an unanswered review is no longer dropped without an ask. Every `code-reviewer` dispatch in the transcript now takes part in matching `Dispositions:` lines, not only those that still hold a marker; before, an answered review whose marker aged out (4 hours) handed its line to an older unanswered one. Running shells and monitors (a dev server, an artifact watcher) now defer the ask only until 1 hour after the review's dispatch; subagents and other background work still exempt the `Stop`.
- `tools/dispatch-report.js --reviews` (#174) reads the Dispositions lines main sessions write: a full-width label and colon (`Dispositions（x）：`), role-prefixed ids (`CR-I1`), a label after the id (`I1(note)fixed`) and every such line in a text block. A line that names one id several times answers that many reviews, one group each, and a review is credited only with the ids it has. A head with no id, range or blanket (a prose bullet) no longer counts as a line.
- `install.py check` (#120): a hook other than the acceptance gate that runs a second time in the other sync mode beside its registered entry is named as `duplicate`, a by-hand problem that `setup` leaves alone; `"disableAllHooks": true` is named on a line of its own and as `hooks_disabled` in `--json` without counting as drift. The operations guide describes these, the `shape` problem, and how an install that ran off `~/.claude/provost` keeps its records after the `--config-dir` switch.
- `install.py check` (#120): settings whose top level or `hooks` is not an object, or that are nested too deeply for `setup` to write back, are reported as a shape to fix by hand (a `shape` key in `--json`) instead of pointing at `setup`, which refuses them; the by-hand hint names only the entries `setup` cannot fix; `setup` refuses deeply nested settings JSON like malformed JSON instead of ending in a traceback.
- `hooks/native-event` (config fallback) and `hooks/_python.sh` (interpreter cache fallback) take the home folder from `USERPROFILE` under Git Bash or Cygwin, as `native-facts` and `acceptance-gate` do since #159, so they find the folder Windows Python writes when `HOME` differs; `native-event` no longer aborts when `HOME` is unset. The Dispositions scan and the declaration scan skip a transcript line nested too deeply to decode, as the acceptance readers do since #149 (#165).
- `cli` (hook stdin) and `facts` (spool lines) treat input nested too deeply to decode like malformed input instead of raising. The acceptance Stop check decides that the checker itself failed from the failure, not from the reason text, so a file name holding the digest-failure wording no longer gets the report-as-bug hint. An `INVALID_*` detail raised while reading back a stored card (snapshot, record replay) starts with `stored card: `, so it is not taken for a fault in the record input (#165).
- `cli` error output passes the `INVALID_*` detail through the same secret redaction as the other error fields, so a key name quoted from a stored card cannot leak a secret-like value. The Dispositions check reads a code-reviewer notification's result even when the agent description holds a literal `</task-notification>`, and a result-less notification missing its close no longer takes the next notification's result; only a frame that starts a line bounds the one before it (#165).
- `tools/reviewer-cases.js commits` (#159): a patch-id group whose HEAD-reachable copy is older than `--since` while a side copy is newer is listed once, represented by an in-window copy (HEAD-reachable first, else the oldest), instead of being dropped as a duplicate; `git log -p` is streamed into `git patch-id` instead of being buffered up to 256 MB.
- Acceptance `Stop` check (#149): every invalid or unreadable file in a gate's `files` is named in the stale reason whatever order the files sort in; any exception while digesting `files` stales the gate and names the file; a gate or file the checker itself could not judge, read or digest gets a hint to report it as a bug instead of the rerun-and-restamp or fix-the-JSON hint; a deeply nested transcript line is skipped like an unreadable one.
- Dispositions check (#159): a task-notification whose result quotes a hand-back frame is read as its own task's report; every frame in a message is read in order, and a result-less notification ends at its own close; a foreground pointer result that carries `toolUseResult.handbackReport.text` finishes its review at once; an exempt `Stop` (running background work, a `needs input:`/`failed:` line, an unreadable transcript) still applies the 4-hour limit, but keeps a finished, unanswered review with Important findings. Under Git Bash or Cygwin, `hooks/acceptance-gate` and `hooks/native-facts` take the home folder from `USERPROFILE` (falling back to `HOME`), as Windows Python does, and `native-facts` counts a pointer to the hand-back only when its sentence starts a line within the first 600 characters of the result.
- One bad gate or acceptance file no longer drops every gate's verdict in the Stop check (#139). An exception while judging one gate makes only that gate stale (`could not be judged, <error class>`), and one that reads one file makes only that file malformed; the other files and gates are still judged. A file name the system rejects (for example one holding a NUL) in a review gate's `files` now makes the gate stale with the name in the reason, whatever order the files sort in; before, it could read fresh. A `ranAt` the platform cannot show as local time keeps the gate stale with the ISO text in the reason, and a file nested too deeply is reported malformed on its own.
- `tools/audit/count_acceptance.js` reads acceptance files that start with a UTF-8 BOM (the Stop gate already decodes `utf-8-sig`) instead of counting them as unparseable, and splits all-pass files that are not closed into `waitingHuman` (a human gate is still pending) and `allDone` (nothing left but `closed`).
- A review gate whose `files` are written relative, or in another order than `digest`
  printed them, no longer stays stale forever (#135). `acceptance.digest()` now makes
  each name absolute against the gate's cwd, normalises, de-duplicates and sorts it
  before hashing, the same form the `digest` command prints, so a digest recorded from
  the command is unchanged, while adding, removing, replacing or editing a file is
  still a change.
- A Stop no longer passes every gate when one gate lists an unreadable file and an
  invalid name (#137): naming the readable files could raise on the invalid name and the
  fail-soft hook then released the turn, so the stale gate and the pending ones were
  never reported.
- The board mod reads an acceptance file the way the Stop gate does (#127). A gate of an
  unknown kind now makes the whole file malformed instead of being dropped, a file with
  a valid top-level `closed` reason is finished and no longer shows its gates, and
  `source`, `tree`, `files` with `digest`, a blank `id` and a leading BOM are checked
  as the runtime checks them. One list of cases, `mods/board/tests/fixtures/acceptance-cases.ts`,
  is run against both readers (`tests/adaptive/test_acceptance_fixtures.py` and the board
  test); the board still checks only that `ranAt` is a string and does not judge staleness.
- The acceptance `Stop` gate does less work when there is nothing to judge (#112). The
  bash part now exits before any interpreter starts when `<cwd>/.claude/acceptance`
  holds no `*.json` file, not only when the directory is missing. A file with a valid
  `closed` reason is dropped before the transcript is read, so a session with only
  finished files never opens its transcript. A file that does not load cleanly stays a
  candidate and still blocks as malformed when the session owns it. Accepted limit:
  the bash exit cannot delete a session's leftover `.pushes` and `.seen` files; the
  next prompt empties `.pushes` and `prune` removes both once stale.
- `prune` with handoff off (#50) no longer fails with `HANDOFF_DISABLED`: it
  lists, and with `--apply` removes, the acceptance gate's stale
  `cache/acceptance/*.pushes` counters and touches nothing else.
- The acceptance gate's background-work exemption (#50 item 6) is checked
  against real Stop payloads from Claude Code 2.1.318: `background_tasks` is
  `[]` when nothing runs and lists only running tasks, so the non-empty check
  is unchanged; the test now uses the captured entry shape.
- `tools/reviewer-cases.js candidates` (#56) takes the reviewed head from the first
  commit hash in the dispatch claim that resolves in the repo (new `headFrom` column:
  `claim`), and only falls back to the first commit within 3h after the dispatch
  (`window`) when the claim names none; main usually commits before it dispatches the
  review, so the window rule attributed defects to the next commit.
- `facts` (#120): a rename or copy reported in the worktree column (` R`, as `git add -N` produces) no longer reads its source path as a dirty entry, and `git status -z` output cut short before its final NUL is a git failure that keeps the previous branch, as the acceptance check already did. The session-start text says `--expected` takes the full JSON `revision` value, not the 12-character echo; the operations guide renames "Read status before writing" to "Read status for a session's first save" and says when a deleted and recreated acceptance file blocks again.
- Acceptance `review` gates go stale (#71): code changed after `code-reviewer` passed
  no longer ships as reviewed. A review gate can record `files` and `digest` (both or
  neither) from the new `runtime digest [--cwd <dir>] <path>...` command; a passed gate
  whose files no longer match, changed by any process (a subagent or Bash too) or
  deleted, holds the turn as stale. A review gate without them goes stale after any
  main-session edit, like a `machine` gate without `ranAt`. A digest that cannot be
  computed for any other reason holds the turn too (#149).
- The acceptance `Stop` check and the dispatch reminder no longer treat another
  session's acceptance file as the current session's: two sessions in one working
  directory gated each other, because ownership was decided by file modification time
  against the session start. A file now belongs to the session whose transcript holds a
  successful main-session Write, Edit or NotebookEdit of it (the whole transcript is
  searched, so a resume keeps its files); the acceptance file must be written with the
  Write tool, as the guide already says.
- Session facts leave out merge commits, so a PR merged on GitHub and pulled in no
  longer raises `UNREFERENCED_COMMITS` (2 of 4 false positives in a 10-day audit) or
  counts as session activity.
- Hooks run on macOS `/bin/bash` 3.2.
- `facts.json` never exceeds its size cap when the omitted counters grow.
- An interpreter inside the project directory is no longer cached when the
  directory is reached through a symlink, junction or 8.3 short name.
- `python -m` no longer imports modules from the project directory in hooks.
- The interpreter's inside-the-project check restores the working directory,
  `PWD` and `OLDPWD` even when changing back fails, and reads a parent
  directory named `-` literally instead of jumping to `OLDPWD`.
- `install.py` rolls back on an interrupt (not only on write errors) and names the backup dir, says
  nothing changed when the backup step fails, hints at BOM or stray whitespace on policy markers,
  and rejects `check --dry-run`.
- `prune --apply` holds the session lock while removing an expired session, so
  a concurrent record can no longer leave a broken chain; a busy or recreated
  session is skipped or reported instead of deleted.
- `install.py` refuses an empty or whitespace-only policy source instead of
  emptying the installed section, and an interrupt right after a target is
  replaced still rolls that target back; `prune --apply` lists a session kept
  as `skipped` (for example `STORE_BUSY`) only there, no longer also under `expired`.
- `install.py` also refuses a policy source holding only a BOM or Unicode
  whitespace (such as NBSP); `prune --apply` lists a session kept by an OS error
  only under `errors`, no longer also under `expired`.
- `hooks/native-facts` handles a 500 KB Write in about 2 s instead of over
  60 s: it finds the end of `tool_input` by binary search over linear glob
  tests instead of a quadratic bash suffix strip.
- `record` warns about unmentioned dispatches per dispatch instead of per role: read-only
  roles (`Explore`, `claude-code-guide`, `plan`, `statusline-setup`) are skipped, a reworded
  description counts, and one role mention covers one dispatch. `warnings` is now the first
  key of the output, and the guidance says to read the output whole, not through `head`/`grep`.
- Docs and defaults match the code again (#115). `ROADMAP.md`, `CONTRIBUTING.md` and the
  pull request template no longer describe an `install.py` rollback command (an install
  that fails restores itself; there is no command) or say that the installer never
  touches `settings.json` (`setup` adds hook registrations); the role count is nine; both
  READMEs list `digest`. The retired role names `implementer-high` and `implementer-deep`
  are gone from the default `PROVOST_REMINDER_ROLES` of `hooks/native-facts` and from the
  default `--roles` of `tools/dispatch-report.js` (pass `--roles` to analyse old
  transcripts that used them).
- Hooks and runtime installed with `install.py setup --config-dir X` now read
  `X/provost/config.json` and keep the handoff store, the interpreter cache and the
  facts and acceptance caches under `X/provost`, instead of silently answering `{}` or
  using the config and store of an install in `~/.claude`. `PROVOST_CONFIG`,
  `PROVOST_HANDOFF_HOME` and `PROVOST_HOME` still win; a checkout and an install in
  `~/.claude` behave as before (#125).
- `hooks/native-event`, `hooks/native-facts` and `hooks/_python.sh` (#120): a relative script path started from `/` no longer builds a `//` path, and a derived provost directory at the root of a kept `//` prefix is not taken as an installed layout; the tests now run the relative, above-root, UNC and `//` cases against both hooks and keep non-ASCII temp paths on the fast path.
- Dispositions check (#174): the synchronous `Stop` check decides per review whether a Dispositions line answered it, instead of comparing every review against the position of the last line, so a line written for a later review no longer silences an earlier unanswered one. A line answers as many reviews as it names one id, each group going to the unanswered review it records most findings for; a head with no id, range or blanket (a prose bullet) is no answer; lines are read with the same grammar and ASCII character classes as `tools/dispatch-report.js --reviews`. The block reason now says no line answers the review.

### Removed

- Tier 2 governance reference implementation, its launcher, hooks, tests and
  demos (`docs/governance/`, `tests/governance/`, `docs/examples/`).
- Tier 1 orchestration policy (`orchestration.md`), the adaptive plugin policy
  (`policies/`), `docs/concepts.md`, and the plugin manifest and hooks
  (`.claude-plugin/`, `hooks/hooks.json`, `hooks/session-start`,
  `hooks/handoff-event`, `hooks/native-reminder`).
- The runtime's plugin-mode path: the non-native SessionStart policy injection
  and legacy fallback, the `hook` CLI entry (`native-hook` remains), and the
  `native=` switch of `handle_event`. `runtime_hash` no longer lists
  `hooks/native-reminder`, so its value changes.
- The previous seven roles and the `tdd`, `diagnosing-bugs`, `grilling`,
  `grill-me` and `two-axis-review` skills; methodology now comes from the
  `mattpocock-skills` plugin.
- Tier 2 additions previously listed here as unreleased (lifecycle-action
  coverage, governed-session walkthrough, launcher, session liveness and
  enforcement records) were never released; they are preserved at
  `archive/tier2-foreman`.
- `legacy.py`, the read-only bridge to the pre-relocation
  `<workspace>/.provost/handoffs/v1` stores: `status`, compact/resume recovery,
  `record`/`snapshot` (legacy binding), `resume` and `doctor` no longer read
  them; the `list --legacy` flag and the `legacy`, `legacy_path`,
  `legacy_binding` and `legacy_store_present` output fields are gone.

## [0.2.0] - 2026-09-02

### Changed

- **Breaking:** the collaborator role definitions moved from `.claude/agents/`
  to `agents/` so that the repository is installable as a Claude Code plugin.
  A copy step that referenced the old path must be updated, or replaced by
  installing the plugin.
- The PowerShell syntax check now also covers `skills/`, which had left
  `hitl-loop.template.ps1` unchecked.
- CI pins `actions/checkout` to a commit SHA, limits push runs to `main`, and
  cancels superseded runs.
- Temporary-workspace cleanup in the governance test helper retries briefly
  instead of failing the run. An external scanner can still hold a just-written
  ledger file when the whole suite runs back to back, which reported a run
  whose assertions all passed as a failure.

### Added

- A Linux CI job that runs the `SessionStart` hook under Linux bash and parses
  the plugin manifests, so the claim that the collaborator tier runs wherever
  Claude Code runs is backed by a check rather than asserted.
- A Claude Code plugin manifest (`.claude-plugin/plugin.json`) and a marketplace
  entry (`.claude-plugin/marketplace.json`), so the collaborator tier can be
  installed rather than copied directory by directory.
- A `SessionStart` hook that supplies `orchestration.md` to the session, which
  removes the manual merge into the host project's `CLAUDE.md`. Tier 2 hooks are
  deliberately not registered by the plugin; they remain opt-in.
- A role-definition check (`tests/roles/Test-RoleDefinitions.ps1`) that validates
  the shipped `agents/` frontmatter and fails when the role table in
  `README.md` or `README.zh-TW.md` drifts from it, with CI coverage.
- `SECURITY.md` with a private reporting channel, an explicit scope, and a
  statement of what Tier 2 does not claim to defend against.
- A Dependabot configuration for GitHub Actions updates.

### Fixed

- Closing two locks inside the same second overwrote the first lock archive.
  The archive file was named from a second-resolution timestamp alone and
  `Copy-Item` overwrites silently, so the lost archive took the trust record
  for a handoff receipt still on disk with it, and the next `Initialize`
  reported that genuine receipt as tampering. Lock archives now carry a random
  suffix and refuse to overwrite an existing file. This is what had failed CI
  on every push since 0.1.4.

## [0.1.4] - 2026-08-13

Failure-diagnosis and audit-artifacts coverage since 0.1.3.

### Added

- A Windows helper test for v2 failure diagnosis (unsigned FAIL rejected,
  signature persistence, hash normalization, diagnosis brake, reused
  diagnosis rejected), with a walkthrough and CI coverage. Requires `git`.
- A Windows helper test for audit artifacts (`run_initialized` ledger event,
  terminal receipt hash pins, later Initialize rejects a tampered ledger),
  with a walkthrough and CI coverage. Requires `git`.

## [0.1.3] - 2026-08-13

Completion-gate coverage and shared lifecycle test helpers since 0.1.2.

### Added

- A Windows helper test for the completion gate (`Complete PASS` rejected
  until every task is PASS, then the active lock is removed), with a
  walkthrough and CI coverage. Requires `git`.

### Changed

- Shared Foreman lifecycle test helpers live in
  `tests/governance/ForemanTestHelpers.ps1`. Manifest-pin, path-custody, and
  completion-gate tests now dot-source that file. Assertions are unchanged.

## [0.1.2] - 2026-08-13

Public v2 shared-path custody coverage since 0.1.1.

### Added

- A Windows helper test for v2 shared-path custody (unordered writers
  rejected, FinishTask records custody, StartTask transfers it, and
  content drift before the next writer escalates), with a walkthrough
  and CI coverage. Requires `git`.

## [0.1.1] - 2026-08-13

Public tests and maintainer docs since the first release.

### Added

- Install steps for copying methodology skills into a Claude Code
  `.claude/skills/` directory.
- A pin-and-select policy for vendored skills in
  [`CONTRIBUTING.md`](CONTRIBUTING.md), with the recorded snapshot remaining
  in [`skills/NOTICE.md`](skills/NOTICE.md). Adding or removing a skill
  directory also requires updating the install lists in both READMEs.
- A dependency-free Windows test for the Tier 2 ref-guard decision
  logic, with a walkthrough and CI coverage.
- A Windows helper test for v1 manifest hash pinning (Initialize,
  Validate, tampered Plan, tampered approved manifest), with a
  walkthrough and CI coverage. Requires `git`.

## [0.1.0] - 2026-08-11

First public release. There is no earlier published version; the notes below
describe what that tag shipped, including how the extract differed from the
private source tree.

### Added

- Graduated-governance model (tiers 0/1/2), bilingual README, and the
  concepts guide with a mermaid decision rule.
- Six Claude Code collaborator roles and the Tier 1 orchestration policy.
- Methodology skills for TDD, diagnosis, review, grilling, and
  verification-before-completion, with third-party attribution.
- Windows/PowerShell Tier 2 reference helper and hook scripts, plus a
  dependency-free write-scope decision test and walkthrough.
- Governance capability matrix, contributing guide, issue/PR templates,
  and Windows CI for syntax, write-scope, and relative Markdown links.
- Governance-led README framing. Role prompts do not default to a
  GPT-5.6-era 4k-token report cap; that guidance lives in field notes.
- Public tree without the leftover Grok provider adapter from the private
  multi-provider setup.

[Unreleased]: https://github.com/norton77930/Provost/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/norton77930/Provost/compare/v0.1.4...v0.2.0
[0.1.4]: https://github.com/norton77930/Provost/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/norton77930/Provost/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/norton77930/Provost/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/norton77930/Provost/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/norton77930/Provost/releases/tag/v0.1.0
