"""Dispositions check (#155): the second Stop check behind hooks/acceptance-gate.

Policy §3 asks the main session, after reading a code-reviewer report with Important findings, to write one line
`Dispositions: I1 fixed; I2 rejected — <reason>; …`. When the main session's turn ends after a finished
code-reviewer result whose report has Important > 0 that no such line answers, check() asks for it once, naming
the review.

A line answers reviews one by one (#174), as tools/dispatch-report.js --reviews reads it (same grammar and rule):
  Line: an optional list marker (`- `, `* `), optional `**`, `Dispositions`, optional `**`, an optional label in
    (…) or （…）(one nested level of parentheses allowed), `:` or `：`, optional `**`. A list item may name its review
    before the word (`- Re-review run fix — Dispositions:`): a name with no backtick, `;` or `；`, ended by an en or em
    dash with whitespace on both sides. A line that is not a list item may be in backticks, or only its head
    (`` `Dispositions:` ``); in a list item they make a quotation, which is not read. Every such line of a text block
    counts. A line is an answer only when it holds an entry: split on `;`, `；` or a middle dot with whitespace on
    both sides, an entry is `I<n>` (up to two words before it, optionally a role prefix glued to it, `CR-I1` or
    `R2-I1`, never one that is an id itself, and a label after it, `I1(x)`) and an outcome word (fixed, rejected,
    intentional, moot, unproven; a space before it is optional, no label or space is allowed between `Dispositions`
    and its own label), a range (`I1-I3 fixed`, no prefix or label) or a blanket (`all fixed`, `all Important
    fixed`, `全部 fixed`). A head with no entry (prose after `Dispositions:`) is no answer.
  Rule: with k the most times one id occurs on the line (at least 1, a range counting once for each id it
    expands to), the entries split into k groups, group j holding the j-th occurrence of each id; a blanket joins
    group 1, and a line of only a blanket is one group. Each group answers the review among
    those finished before the line, with Important > 0 and not yet answered, for which it records the most
    findings (distinct ids up to the review's Important count; a blanket records all), the latest on a tie. A
    review no group chooses stays unanswered, however many lines follow. The turn's last_assistant_message counts
    as a text after every result, unless the transcript's latest main-session text holds it and lies after every
    finished review (then that text's lines were read there). Characters are read as the JS does: ASCII digits,
    word characters and case folding, lines split at \\n (one \\r before it dropped), ids compared as text.
Every main-session code-reviewer dispatch of the transcript takes part in the assignment, so a line stays with the
review it answered at every later Stop; the markers only choose which reviews may be asked, kept or dropped. A copy of
a transcript line (same uuid) is not read twice.

State: one marker per review, <config dir>/cache/acceptance/<session>.review-<tool_use_id>, holding the
dispatch's transcript path as a JSON string (for a person reading the folder; check() reads the Stop's own
transcript, so after /clear a review missing from it is dropped). note() writes it on the PreToolUse (Agent) event of a main-session
code-reviewer dispatch; check() deletes it once the review is decided (asked, answered, without Important findings,
failed, or gone from the transcript). One file per review means two dispatches in one message never rewrite a
shared file, and only this synchronous hook touches these files. hooks/acceptance-gate starts Python on a Stop
only while such a marker exists, so a session without a pending review keeps its bash-only fast path. A review
still unfinished at a Stop more than WAIT_LIMIT after its dispatch is dropped with no block, so a lost result
cannot send every later Stop to Python; a Stop that asks nothing (a running subagent or other background work, a blocker
line) still applies that limit, keeping only an overdue review whose findings are still to be asked, and an unreadable
transcript drops every marker past it; `prune` removes markers a session left behind. When the only background work is
shells and monitors (background_tasks entries of those types), a Stop asks nothing about a review within DEFER_LIMIT of
its dispatch and decides the others, so a dev server does not keep a session from ever being asked; once it asks one,
it asks every finished one.
Any error ends the turn with no decision: a broken check must never trap a session.
"""
import json
import re
import time
from pathlib import Path

from .acceptance import COUNTER_DIR, SESSION, _blocker

ROLE = "code-reviewer"
MARKER = ".review-"  # <session>.review-<tool_use_id>; hooks/acceptance-gate globs the same name
TOOL_ID = re.compile(r"^[A-Za-z0-9_-]+$")
COUNTS = re.compile(r"Important\s*[:：]?\s*(\d+)")  # the report's counts line (tools/dispatch-report.js reviewInfo)
IDS = re.compile(r"\bI(\d+)\b")  # older reports only number their findings
# A Dispositions line's head and its entries: the same grammar as tools/dispatch-report.js (DISP_RE and the entry
# regexes there), which must change together with these.
ENTRY_LABEL = r"(?:[(（][^)）\n]*[)）])"  # after an id: "(…)" or "（…）", no nesting
HEAD_LABEL = r"(?:[(（](?:[^()（）\n]|[(（][^()（）\n]*[)）])*[)）])?"  # in the head: one nested level, either width
# JS reads ASCII word characters and digits, and case-folds ASCII only: (?a:...) and [0-9] here, not re.ASCII (\s stays Unicode).
OUTCOME = r"((?ai:fixed|rejected|intentional|moot|unproven))(?![A-Za-z0-9_])"
WORDS = r"\s*(?:\S+\s+){0,2}?"  # up to two words of text before an entry ("#88 I1 fixed")
# A role prefix is a letter, then letters or digits, then "-" ("CR-I1", "R2-I1"); never one that is an id itself
# ("I1-I2fixed" is no entry for I2). The head's two forms: a plain or list-item line, where a list item may name its
# review before the word ("- Re-review run fix — Dispositions:"; the name has no backtick, ";" or "；", ends at an en or
# em dash with whitespace on both sides and the word after it, is tried only when the item does not start with a head,
# and starts at a non-space so the whitespace after the marker has one way to match), and a line or head in backticks, which a list item never is (there it is a quotation).
PREFIX = r"(?:(?!(?ai:i)[0-9]+-)[A-Za-z][A-Za-z0-9]*-)?"
NAME = r"[^`;；\s][^`;；]*?\s[–—]\s+"
HEAD_END = r"(?:\*\*)?Dispositions(?:\*\*)?" + HEAD_LABEL + r"[:：](?:\*\*)?"  # no space before a label
HEAD = re.compile(r"\s*(?:(?:[-*]\s+(?:" + NAME + r")??)?" + HEAD_END + r"|`" + HEAD_END + r"`?)")
ENTRY = re.compile(WORDS + PREFIX + r"(?ai:i)([0-9]+)(?:\s*" + ENTRY_LABEL + r")?\s*" + OUTCOME)  # CR-I1, I1(x)fixed
RANGE = re.compile(WORDS + r"(?ai:i)([0-9]+)\s*[-–—]\s*(?ai:i?)([0-9]+)\s+" + OUTCOME)  # no role prefix, no label
BLANKET = re.compile(WORDS + r"(?ai:all|全部|全)\s*(?:(?ai:important)\s+)?" + OUTCOME)
SEPARATOR = re.compile(r"[;；]|\s·\s")  # a middle dot separates entries only with whitespace on both sides
RANGE_LIMIT = 1000
DESCRIPTION_LIMIT = 80
# A background run: its tool_result is a launch notice naming the agent; the report arrives as the agent's
# SubagentHandback (an agent-message frame) or its task-notification <result>, either as a user line or, when it
# is delivered while the main session is mid-turn, as a queued_command attachment line (attachment.prompt).
LAUNCHED = "Async agent launched"
AGENT = re.compile(r"^[A-Za-z0-9_-]+$")
AGENT_ID = re.compile(r"agentId:\s*([A-Za-z0-9_-]+)")
HANDBACK = re.compile(r'<agent-message from="([A-Za-z0-9_-]+)">\s*\[Subagent hand-back\]')
HANDBACK_END = re.compile(r"</agent-message>")
NOTIFICATION = re.compile(r"<task-notification>\s*<task-id>([A-Za-z0-9_-]+)</task-id>")
NOTIFICATION_END = re.compile(r"</task-notification>")
STATUS = re.compile(r"<status>(\w+)</status>")
RESULT = re.compile(r"<result>(.*?)</result>", re.DOTALL)
# A result that only points at the hand-back message: one of the harness's two sentences, starting a line within
# the first POINTER_WINDOW characters (a harness note can precede it; a report that quotes the phrase is the report).
POINTER = re.compile(r'^[ \t]*This agent(?:\'s report was delivered to you as a message from "[A-Za-z0-9_-]+" '
                     r"\(its SubagentHandback call\)|"
                     r" has not reported yet:[^\n]* will deliver its report through SubagentHandback)", re.MULTILINE)
POINTER_WINDOW = 600
# What the transcript prefilter passes on, besides the ids of dispatches awaiting their tool_result: a dispatch (the
# role as a JSON string; a mention inside a text has escaped quotes), a Dispositions line, and the report sources (a
# hand-back can be written before or after its Agent tool_result, so the agent id is not known in time to filter on it).
TOKENS = (b'"%s"' % ROLE.encode("ascii"), b"Dispositions", b"[Subagent hand-back]", b"<task-notification>")
# An unfinished review is dropped at a Stop this long after its dispatch (the marker's mtime): background reviews
# take up to about an hour, and a dropped marker only loses one reminder.
WAIT_LIMIT = 4 * 3600
# Running shells and monitors defer an ask only this long after the review's dispatch (the marker's mtime): a
# reproduce run or a test suite ends within it, a dev server does not.
DEFER_LIMIT = 3600
DEFERRING = ("shell", "monitor")  # the background_tasks types with that limit; any other work exempts the Stop


def note(event, config_path):
    """PreToolUse (Agent): write the marker of a main-session code-reviewer dispatch. Never raises."""
    from .store import atomic_write
    try:
        if "agent_id" in event or event.get("tool_name") not in ("Agent", "Task"):
            return
        tool_input = event.get("tool_input")
        if not isinstance(tool_input, dict) or tool_input.get("subagent_type") != ROLE:
            return
        call, transcript = event.get("tool_use_id"), event.get("transcript_path")
        folder = _folder(event, config_path)
        if folder is None or not isinstance(call, str) or not TOOL_ID.fullmatch(call):
            return
        if not isinstance(transcript, str) or not transcript:
            return
        atomic_write(folder.parent, folder / (event["session_id"] + MARKER + call), transcript)
    except Exception:  # a lost marker only skips this review's check
        return


def check(event, config_path):
    """Stop (sync): the block reason asking for the Dispositions line of each newly finished review, else None.
    Never raises."""
    try:
        if "agent_id" in event:
            return None
        folder = _folder(event, config_path)
        if folder is None:
            return None
        pending = {}
        for marker in folder.glob(event["session_id"] + MARKER + "*"):
            call = marker.name[len(event["session_id"] + MARKER):]
            if TOOL_ID.fullmatch(call):
                pending[call] = marker
        if not pending:
            return None
        # A legitimate pause: nothing is asked, so a later Stop asks. It holds for every review, or, when only shells
        # and monitors run, for those within DEFER_LIMIT. The wait limit still holds there: the transcript is read
        # only when a marker is past the limit that applies, to ask, or to drop an overdue review unless it still
        # has findings to ask about.
        tasks = event.get("background_tasks")
        exempt = bool(tasks and not _deferring(tasks) or _blocker(event.get("last_assistant_message")))
        if (exempt or tasks) and not any(_past(marker, WAIT_LIMIT if exempt else DEFER_LIMIT)
                                         for marker in pending.values()):
            return None
        scanned = _scan(event.get("transcript_path"))
        if scanned is None:  # nothing can be decided: only the wait limit applies
            for marker in pending.values():
                if _past(marker, WAIT_LIMIT):
                    _forget(marker)
            return None
        reviews, (last_text, last_at) = scanned
        message = event.get("last_assistant_message")
        # The turn's last text follows every result. Its line was already read from the transcript when the
        # transcript's latest main-session text holds it and lies after every finished review; an older identical
        # text does not stand for a new message.
        held = (isinstance(message, str) and isinstance(last_text, str) and message.strip() in last_text
                and all(review["finished_at"] < last_at for review in reviews.values() if review["finished"]))
        if not held:
            _assign(reviews, [(float("inf"), groups) for groups in _answers(message)])
        # A Stop that asks a review past DEFER_LIMIT asks the finished ones within it too: the line that answers the ask
        # could tie with a review kept for later and go to it, which would then never be asked.
        defer = tasks and not any(_past(marker, DEFER_LIMIT) and reviews[call]["finished"] and _to_ask(reviews[call])
                                  for call, marker in pending.items() if call in reviews)
        asked = []
        for call, marker in sorted(pending.items()):
            state = reviews.get(call)
            if exempt or defer and not _past(marker, DEFER_LIMIT):
                if _past(marker, WAIT_LIMIT) and not (state and state["finished"] and _to_ask(state)):
                    _forget(marker)
                continue
            if state is None:  # not in this transcript (/clear started a new one): nothing to ask
                _forget(marker)
                continue
            if not state["finished"]:  # still running: the Stop after its report decides, unless it overran
                if _past(marker, WAIT_LIMIT):
                    _forget(marker)
                continue
            if not _forget(marker):
                continue
            if _to_ask(state):
                asked.append(state)
        return _reason(asked) if asked else None
    except Exception:
        return None


def _folder(event, config_path):
    session = event.get("session_id")
    if config_path is None or not isinstance(session, str) or not SESSION.fullmatch(session):
        return None
    return Path(config_path).parent / "cache" / COUNTER_DIR


def _forget(marker):
    """Delete a decided review's marker; False when it is gone or cannot be deleted, so it is never asked twice."""
    try:
        marker.unlink()
        return True
    except OSError:
        return False


def _to_ask(state):
    """A finished review has Important findings that no Dispositions line answers."""
    return state["important"] > 0 and not state["answered"]


def _deferring(tasks):
    """The running background work is only shells and monitors."""
    return isinstance(tasks, list) and all(isinstance(task, dict) and task.get("type") in DEFERRING for task in tasks)


def _past(marker, limit):
    """The review was dispatched more than limit seconds ago."""
    try:
        return time.time() - marker.stat().st_mtime > limit
    except OSError:
        return False


def _answers(text):
    """The groups of each answering Dispositions line of a text, in line order: [[group, ...], ...] where a group is
    (the set of finding ids, as text, one review is answered with, whether a blanket entry joins it)."""
    found = []
    # Lines end at \n, with one \r before it dropped (JS split(/\r?\n/)); str.splitlines() would also end them at
    # \x0b, \x1c-\x1e, \x85, U+2028 and U+2029.
    for line in re.split(r"\r?\n", text) if isinstance(text, str) else ():
        head = HEAD.match(line)
        groups = _groups(line[head.end():]) if head else []
        if groups:
            found.append(groups)
    return found


def _groups(entries):
    """The answer groups of a line's entries (rule R in the module docstring): group j holds the j-th occurrence of
    each id (a range counts once for each id it expands to); a blanket joins the first group, alone it is one."""
    groups, counted, blanket = [], {}, False
    for entry in SEPARATOR.split(entries):
        if BLANKET.match(entry):
            blanket = True
            continue
        ranged, single = RANGE.match(entry), ENTRY.match(entry)
        if ranged:
            first = int(ranged.group(1))
            ids = [str(number) for number in range(first, min(int(ranged.group(2)), first + RANGE_LIMIT - 1) + 1)]
        else:
            ids = [single.group(1)] if single else []  # the digits as written: "I1" and "I01" are two ids
        for number in ids:
            turn = counted[number] = counted.get(number, -1) + 1
            if turn == len(groups):
                groups.append(set())
            groups[turn].add(number)
    if blanket and not groups:
        groups.append(set())
    return [(ids, blanket and turn == 0) for turn, ids in enumerate(groups)]


def _assign(reviews, lines):
    """Mark the reviews the lines answer, in order. lines: (position, [group, ...]) per answering line, position
    comparable with a review's finished_at. A group answers the unanswered finished review with Important findings
    before the line for which it records the most findings, the latest (then the later dispatched) on a tie."""
    for position, groups in lines:
        for group in groups:
            open_reviews = [(index, review) for index, review in enumerate(reviews.values())
                            if review["finished"] and review["finished_at"] < position
                            and review["important"] > 0 and not review["answered"]]
            if not open_reviews:
                break
            _, best = max(open_reviews, key=lambda item: (_recorded(group, item[1]["important"]),
                                                          item[1]["finished_at"], item[0]))
            best["answered"] = True


def _recorded(group, important):
    """How many findings of a review with `important` of them the group records."""
    ids, blanket = group
    return important if blanket else sum(1 for number in ids if int(number) <= important)


def _scan(transcript):
    """({tool_use_id: {"description", "finished", "finished_at", "important", "answered"}} for every main-session
    code-reviewer dispatch in the transcript, with the answers of its main-session Dispositions lines applied; the text
    of its latest main-session assistant text block and its line number, (None, -1) when it has none); None when the
    transcript cannot be read."""
    from .hooks import resolve_transcript  # hooks imports this module
    path = resolve_transcript(transcript)
    if not isinstance(path, str) or not path:
        return None
    try:
        handle = open(path, "rb")
    except OSError:
        return None
    # waiting: background agent id -> its review; reports: agent id -> (line, Important) of a report seen first
    reviews, lines, last_text, waiting, reports = {}, [], (None, -1), {}, {}
    # results: the id, as bytes, of each dispatch whose tool_result is still to come (it follows its tool_use), so the
    # prefilter stays cheap however many reviews the transcript holds.
    results, seen = set(), set()
    with handle:
        for number, raw in enumerate(handle):
            if not any(token in raw for token in TOKENS) and not any(call in raw for call in results):
                continue
            try:
                line = json.loads(raw)
            except (ValueError, RecursionError):  # RecursionError: a line nested too deeply
                continue
            if not isinstance(line, dict) or line.get("isSidechain"):
                continue
            uuid = line.get("uuid")
            if isinstance(uuid, str):
                if uuid in seen:  # a second copy of the line (a resume): its Dispositions line answers no second review
                    continue
                seen.add(uuid)
            kind = line.get("type")
            if kind == "attachment":  # delivered mid-turn: a queued prompt, no message key
                attachment = line.get("attachment")
                if isinstance(attachment, dict) and attachment.get("type") == "queued_command":
                    _report(_text(attachment.get("prompt")), waiting, reports, number)
                continue
            message = line.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if kind == "user":
                _report(_text(content), waiting, reports, number)
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if kind == "assistant" and block.get("type") == "text":
                    if isinstance(block.get("text"), str):
                        last_text = (block["text"], number)
                    lines.extend((number, groups) for groups in _answers(block.get("text")))
                elif kind == "assistant" and block.get("type") == "tool_use" and _dispatch(block):
                    reviews[block["id"]] = {"description": block["input"].get("description"), "finished": False,
                                            "finished_at": None, "important": 0, "answered": False}
                    results.add(block["id"].encode("ascii"))
                elif kind == "user" and block.get("type") == "tool_result" and block.get("tool_use_id") in reviews:
                    review, text = reviews[block["tool_use_id"]], _text(block.get("content"))
                    results.discard(block["tool_use_id"].encode("ascii"))
                    agent = None if block.get("is_error") else _background(text, line.get("toolUseResult"))
                    carried = None if block.get("is_error") else _carried(line.get("toolUseResult"))
                    if agent and carried is not None:  # a foreground pointer result holding the report itself
                        reports.pop(agent, None)
                        review["finished"], review["finished_at"] = True, number
                        review["important"] = _important(carried)
                    elif agent in reports:  # its report was written first
                        review["finished"], review["finished_at"] = True, number
                        review["important"] = reports.pop(agent)[1]
                    elif agent:  # the report comes later
                        waiting[agent] = review
                    else:
                        review["finished"], review["finished_at"] = True, number
                        review["important"] = 0 if block.get("is_error") else _important(text)
    _assign(reviews, lines)  # after the scan, when every review's finished_at is known; only a line after it answers
    return reviews, last_text


def _dispatch(block):
    """A tool_use block is a code-reviewer dispatch, as note() marks one."""
    call, tool_input = block.get("id"), block.get("input")
    return (block.get("name") in ("Agent", "Task") and isinstance(tool_input, dict)
            and tool_input.get("subagent_type") == ROLE
            and isinstance(call, str) and TOOL_ID.fullmatch(call) is not None)


def _background(text, result):
    """The agent id of a background run (or of a foreground one that delivered its report through a hand-back
    message), else None: this tool_result is the report itself."""
    result = result if isinstance(result, dict) else {}
    if not (result.get("isAsync") or text.lstrip().startswith(LAUNCHED) or _pointer(text)):
        return None
    agent = result.get("agentId")
    if not isinstance(agent, str):
        found = AGENT_ID.search(text)
        agent = found.group(1) if found else None
    return agent if isinstance(agent, str) and AGENT.fullmatch(agent) else None


def _carried(result):
    """The report a foreground run's tool_result carries beside its pointer (toolUseResult.handbackReport.text),
    else None."""
    carried = result.get("handbackReport") if isinstance(result, dict) else None
    text = carried.get("text") if isinstance(carried, dict) else None
    return text if isinstance(text, str) else None


def _pointer(text):
    found = POINTER.search(text)
    return found is not None and found.start() < POINTER_WINDOW


def _report(text, waiting, reports, number):
    """Read a report source, a user line's text or a queued attachment's prompt: each agent's SubagentHandback
    message, or completed task-notification whose result is the report (not a pointer to the hand-back), in text
    order; a notification of a failed or killed run reports no finding. A frame quoted inside another frame's report
    belongs to that report. Each finishes the waiting review of its agent, or is kept in reports (first one per
    agent) for a tool_result written after it."""
    for agent, report in _frames(text):
        if agent in waiting:
            review = waiting.pop(agent)
            review["finished"], review["finished_at"], review["important"] = True, number, _important(report)
        else:
            reports.setdefault(agent, (number, _important(report)))


def _next_frame(text, position):
    """Where the next frame opens at or after position: at the start of the text or of a line, as the harness
    writes one; a frame opened mid-line (quoted in an agent description) is not a boundary. len(text) if none."""
    starts = []
    for pattern in (HANDBACK, NOTIFICATION):
        for match in pattern.finditer(text, position):
            if match.start() == 0 or text[match.start() - 1] == "\n":
                starts.append(match.start())
                break
    return min(starts, default=len(text))


def _frames(text):
    """(agent id, report) of each report frame in text, in order; the scan resumes after a frame's end, so a frame
    quoted inside a report is not read as one of its own, provided the report's close tag follows it. A
    notification is bounded by the next line-start frame, so a result-less one does not take that frame's result;
    a result that opens before the bound is the notification's even when it runs past the bound (an unclosed
    <result> can still span into the next frame), and the frame ends no earlier than that result."""
    position = 0
    while True:
        handback, notification = HANDBACK.search(text, position), NOTIFICATION.search(text, position)
        if handback and (not notification or handback.start() < notification.start()):
            close = HANDBACK_END.search(text, handback.end())
            end = close.start() if close else len(text)
            yield handback.group(1), text[handback.end():end]
            position = close.end() if close else end
        elif notification:
            # The frame stops where the next frame starts. A result belongs to it when it opens before that
            # bound, and the frame ends at the first close after its result (a literal close tag in the summary
            # does not hide it), or at the result's end when none follows; a result-less notification (a
            # background command, a killed run) ends at its own close before the bound, or at the bound.
            bound = _next_frame(text, notification.end())
            result = RESULT.search(text, notification.end())
            if result and result.start() >= bound:
                result = None
            close = (NOTIFICATION_END.search(text, result.end()) if result
                     else NOTIFICATION_END.search(text, notification.end(), bound))
            end = close.end() if close else max(bound, result.end() if result else 0)
            status = STATUS.search(text, notification.end(), result.start() if result else end)
            position = end
            if status and status.group(1) != "completed":
                yield notification.group(1), ""
                continue
            report = result.group(1) if result else text[notification.end():end]
            if not _pointer(report):
                yield notification.group(1), report
        else:
            return
        if position >= len(text):
            return


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part["text"] for part in content
                         if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str))
    return ""


def _important(report):
    """Important findings of a report: its counts line, else the distinct I<n> ids it names."""
    counts = COUNTS.search(report)
    if counts:
        return int(counts.group(1))
    return len(set(IDS.findall(report)))


def _description(review):
    text = review["description"] if isinstance(review["description"], str) else ""
    text = " ".join(text.split()) or "(no description)"
    return text if len(text) <= DESCRIPTION_LIMIT else text[:DESCRIPTION_LIMIT - 1] + "…"


def _reason(asked):
    named = "; ".join('"%s" (%d Important)' % (_description(review), review["important"]) for review in asked)
    return ("Dispositions: no Dispositions line answers code-reviewer %s %s. "
            "Write one line per review naming each Important finding with exactly one outcome: "
            "`Dispositions: I1 fixed; I2 rejected — <reason>; …` (fixed, rejected, intentional, moot or unproven; "
            "every outcome but fixed needs a reason after —). This is asked once per review."
            % ("reviews" if len(asked) > 1 else "review", named))
