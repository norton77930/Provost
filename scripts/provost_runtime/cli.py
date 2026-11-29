"""JSON-only CLI. No personal settings or Git excludes are modified."""
import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from . import checks, facts, migrate, redact, search
from .config import ConfigError, config_path, handoff_home, load_config, resolve_mode
from .hooks import (binding, cursor, handle_event, last_binding_at, recovery_context,
                    resolve_transcript, workspace_root)
from .facts import SPOOL_SESSION
from .store import (DECLARE_FLAGS, FACTS_FLAGS, StoreError, broken_works, cards, guard, is_done, list_snapshots,
                    newest_entries, prune, prune_counters, read_log, resume, snapshot, storage_ready)


RUNTIME_ROOT = Path(__file__).resolve().parents[2]
REMINDER_FLAGS = FACTS_FLAGS  # touched by hooks/native-facts
STATUS_SOURCES = 10  # recent repo files prefilled into template.sources
STATUS_LOG = 10  # newest decision log entries of the shown work in status


def _redacted_checkpoint(card):
    """The card with secret-like strings out of the payload text shown to the model (phase, next, blockers, source
    item/ref, assignment task; a schema 1 card's decisions and evidence claim/ref). Revision, work_id, agent_id, write_scope and the rest stay verbatim."""
    if not card:
        return card
    payload = dict(card["payload"])
    for key in ("phase", "next", "blockers"):
        payload[key] = search.redact(payload[key])
    payload["sources"] = [{**source, **{key: search.redact(source[key]) for key in ("item", "ref") if key in source}}
                          for source in payload["sources"]]
    payload["assignments"] = [{**item, "task": search.redact(item["task"])} for item in payload["assignments"]]
    if "decisions" in payload:  # schema 1 cards still carry their decisions and evidence inline
        payload["decisions"] = search.redact(payload["decisions"])
    if "evidence" in payload:
        payload["evidence"] = [{**item, **{key: search.redact(item[key]) for key in ("claim", "ref") if key in item}}
                               for item in payload["evidence"]]
    return {**card, "payload": payload}


def _redacted_entry(entry):
    """A log entry with secret-like strings out of its text fields; id, kind, state, at and links stay verbatim."""
    return {**entry, **{key: search.redact(entry[key])
                        for key in ("text", "claim", "ref", "refs", "redaction_reason") if key in entry}}


def clear_reminder_flags(cfg_path, session, names=REMINDER_FLAGS):
    """Best effort: a missing dir or file, or any I/O error, leaves the record untouched."""
    if not isinstance(session, str) or not SPOOL_SESSION.fullmatch(session):
        return
    cache = Path(cfg_path).parent / "cache"
    for name in names:
        flag = cache / "facts" / f"{session}.{name}"
        try:
            guard(cache, flag)
            flag.unlink(missing_ok=True)
        except (OSError, StoreError):
            continue


def runtime_hash(root=RUNTIME_ROOT):
    """Line-ending-insensitive digest of the runtime files; a missing file changes it."""
    root = Path(root)
    rels = {p.relative_to(root).as_posix() for p in (root / "scripts" / "provost_runtime").glob("*.py")}
    rels |= {"hooks/runtime", "hooks/native-event", "hooks/native-facts", "hooks/acceptance-gate", "hooks/_python.sh"}
    digest = hashlib.sha256()
    for rel in sorted(rels):
        try:
            body = (root / rel).read_bytes().replace(b"\r\n", b"\n")
        except OSError:
            body = b"<missing>"
        digest.update(rel.encode("utf-8") + b"\0" + body + b"\0")
    return digest.hexdigest()


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise StoreError("INVALID_ARGUMENTS")


def digest_command(args):
    """`digest [--cwd DIR] PATH...`: the files and digest of a passed gate, as JSON to paste into it.
    `digest --tree [--cwd DIR]`: the tree of a machine, live or visual gate (acceptance.tree_digest()), printed
    as {"tree": ...} and read before its check starts; outside a git work tree it is an error. Paths and --tree
    exclude each other, and one of them is required.

    Needs no config or handoff: acceptance gates work without them. Each path is made absolute against --cwd
    (default: the current directory) and normalised, so the gate does not depend on the cwd it is checked
    from; the list is de-duplicated and sorted. That is acceptance.canonical_files(), the same spelling
    acceptance.digest() applies to whatever list it is given, so the Stop check agrees with what is printed
    here whether a gate's files are written relative or absolute, with `..`, either separator or in any
    order (letter case and the spelling of the cwd are kept). A path that
    cannot be read is an error: a review of a file that is not there is a typo, not a digest."""
    from . import acceptance
    try:
        parser = Parser(prog="digest")
        parser.add_argument("--cwd", default=None)
        parser.add_argument("--tree", action="store_true")
        parser.add_argument("paths", nargs="*")
        options = parser.parse_args(args)
        if options.tree == bool(options.paths):
            raise StoreError("INVALID_ARGUMENTS")
        cwd = os.path.abspath(options.cwd or os.getcwd())
        if options.tree:
            tree = acceptance.tree_digest(cwd)
            if tree is None:
                raise StoreError("TREE_UNKNOWN", detail="not a git work tree, or git could not read it in time")
            print(json.dumps({"tree": tree}, ensure_ascii=True))
            return 0
        files = acceptance.canonical_files(options.paths, cwd)
        try:
            value = acceptance.digest(files, cwd)
        except OSError as exc:
            raise StoreError("FILE_UNREADABLE", detail=str(exc.filename or "")) from None
        print(json.dumps({"files": files, "digest": value}, ensure_ascii=True))
        return 0
    except StoreError as exc:
        print(json.dumps({"error": str(exc), **({"detail": exc.detail} if exc.detail else {})}))
        return 1


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["native-hook"], ["acceptance-hook"]):
        gate = args[0] == "acceptance-hook"  # hooks/acceptance-gate: the synchronous Stop check
        try:
            raw = sys.stdin.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError()
            event = json.loads(raw)
            if not isinstance(event, dict):
                raise ValueError()
            result = handle_event(event, config_path(), acceptance=gate)
        except (ValueError, OSError, RecursionError):  # RecursionError: an event nested past the limit
            # The gate never blocks on its own failure: no decision, the turn ends.
            result = {} if gate else {"systemMessage": "Provost: invalid hook input; no handoff saved."}
        print(json.dumps(result, ensure_ascii=True))
        return 0
    if args[:1] == ["digest"]:
        return digest_command(args[1:])
    try:
        parser = Parser()
        parser.add_argument("command", choices=["doctor", "record", "snapshot", "list", "resume", "status", "changes",
                                                "prune", "search", "redact", "migrate"])
        parser.add_argument("--workspace", required=True)
        parser.add_argument("--session")
        parser.add_argument("--expected")
        parser.add_argument("--request-id")
        parser.add_argument("--from", dest="source")
        parser.add_argument("--input")
        # status: the card of this work_id instead of the session's most recently written one;
        # resume: a work_id of the snapshot to adopt (repeatable; other commands take at most one).
        parser.add_argument("--work", action="append")
        # Prune ages: binding-only dirs (default 14 days) and expired sessions (default 30).
        parser.add_argument("--older-than-days", type=int, default=None)
        parser.add_argument("--expired-older-than-days", type=int, default=None)
        parser.add_argument("--apply", action="store_true")
        # record: the first write of this session to a work that other sessions logged joins that work.
        parser.add_argument("--join", action="store_true")
        # search: keywords, optional date floor/limit/ref (validated in search.py), and scope.
        parser.add_argument("--query")
        parser.add_argument("--since")
        parser.add_argument("--limit")
        parser.add_argument("--show")
        # search: --work keeps one work_id, --kind (decision|evidence) one entry kind.
        parser.add_argument("--kind")
        parser.add_argument("--all-repos", action="store_true")
        # redact (maintainer only, see docs): the entry of the --work log and an optional reason.
        parser.add_argument("--entry")
        parser.add_argument("--reason")
        options = parser.parse_args(args)
        works = options.work or []
        if len(works) > 1 and options.command != "resume":
            raise StoreError("INVALID_ARGUMENTS")
        options.work = works[0] if works else None
        root = workspace_root(options.workspace)
        cfg = load_config(config_path())
        mode = resolve_mode(cfg, root.root, root.main)
        if options.command == "doctor":
            error = None
            try:
                storage_ready(root)
            except StoreError as exc:
                error = str(exc)
            bound_at = last_binding_at(root)
            try:
                listing = prune(root)  # dry run: doctor never deletes
                stale, expired = len(listing["candidates"]), len(listing["expired"])
            except (StoreError, OSError):
                stale = expired = None
            result = {"mode": mode, "python_supported": sys.version_info >= (3, 11),
                      "handoff": mode == "adaptive" and cfg.get("handoff", False),
                      "storage_ready": error is None, "storage_error": error,
                      "host_verified": bound_at is not None, "last_binding_at": bound_at,
                      "stale_sessions": stale, "expired_sessions": expired,
                      "store_home": str(handoff_home()), "repo_key": root.repo_key,
                      "runtime_root": str(RUNTIME_ROOT), "runtime_hash": runtime_hash(RUNTIME_ROOT)}
        elif options.command == "prune" and (mode != "adaptive" or not cfg.get("handoff")):
            # The acceptance gate keeps its counters with handoff off; nothing else is pruned then.
            result = prune_counters(config_path().parent / "cache" / "acceptance",
                                    older_than_days=options.older_than_days,
                                    expired_older_than_days=options.expired_older_than_days,
                                    keep_session=options.session, apply=options.apply)
        else:
            if mode != "adaptive" or not cfg.get("handoff"):
                raise StoreError("HANDOFF_DISABLED")
            if options.command == "list":
                result = list_snapshots(root)
            elif options.command == "search":
                if options.show is not None:
                    result = search.show(root, options.show, all_repos=options.all_repos)
                else:
                    result = search.find(root, options.query, all_repos=options.all_repos,
                                         since=options.since, limit=options.limit,
                                         work=options.work, kind=options.kind)
            elif options.command == "redact":
                if not options.work or options.entry is None:
                    raise StoreError("INVALID_ARGUMENTS")
                result = redact.redact(root, options.work, options.entry, options.reason)
            elif options.command == "migrate":
                result = migrate.migrate(root, apply=options.apply)
            elif options.command == "prune":
                result = prune(root, older_than_days=options.older_than_days,
                               expired_older_than_days=options.expired_older_than_days,
                               keep_session=options.session, apply=options.apply,
                               facts_cache=config_path().parent / "cache" / "facts",
                               acceptance_cache=config_path().parent / "cache" / "acceptance")
            else:
                if not options.session:
                    raise StoreError("SESSION_REQUIRED")
                source = binding(root, options.session)
                if not source:
                    raise StoreError("SESSION_NOT_BOUND")
                if options.command == "status":
                    if options.work == "":
                        raise StoreError("INVALID_ARGUMENTS")
                    heads = cards(root, options.session)
                    work = options.work if options.work is not None else heads[0]["payload"]["work_id"] if heads else None
                    checkpoint = next((head for head in heads if head["payload"]["work_id"] == work), None)
                    result = {"workspace": str(root.root), "session_id": options.session,
                              "expected": checkpoint["revision"] if checkpoint else None,
                              "checkpoint": _redacted_checkpoint(checkpoint),
                              "facts": None,
                              "template": {"work_id": "", "phase": "", "sources": [],
                                           "assignments": [], "blockers": [], "next": "", "suggested_skills": [],
                                           "new_decisions": [], "new_evidence": []}}
                    others = [{"work_id": head["payload"]["work_id"], "phase": search.redact(head["payload"]["phase"]),
                               "revision": head["revision"], "recorded_at": head["recorded_at"]}
                              for head in heads if head["payload"]["work_id"] != work]
                    if others:  # only for a session with several works: single-work output is unchanged
                        result["other_works"] = others
                    broken = broken_works(root, options.session)
                    if broken:  # work chains that fail validation, left out of checkpoint and other_works
                        result["broken_works"] = broken
                    try:
                        entries = read_log(root, work) if work is not None else []
                        result["log"] = {"total": len(entries), "newest": [_redacted_entry(entry)
                                                                      for entry in newest_entries(entries, STATUS_LOG)]}
                    except StoreError as exc:
                        result["log"] = {"error": str(exc)}
                    try:
                        stored, stored_path = facts.stored(root, options.session)
                    except (StoreError, OSError):
                        stored = None  # facts are a convenience; status stays readable without them
                    if stored:
                        result["facts"] = facts.summary(stored, stored_path)
                        result["template"]["sources"] = [{"kind": "file", "ref": path}
                                                         for path in facts.recent_files(stored, STATUS_SOURCES)]
                elif options.command == "changes":
                    result = facts.changes(config_path(), root, options.session)
                elif options.command == "record":
                    if options.expected is None or not options.request_id:
                        raise StoreError("EXPECTED_REVISION_AND_REQUEST_REQUIRED")
                    if options.input is None:
                        # UTF-8 regardless of the console/locale encoding; size checked before decoding
                        # so a cut multi-byte character still reports PAYLOAD_TOO_LARGE.
                        data = sys.stdin.buffer.read(32769)
                        if len(data) > 32768:
                            raise StoreError("PAYLOAD_TOO_LARGE")
                        raw = data.decode("utf-8")
                    else:
                        with open(options.input, encoding="utf-8", newline="") as handle:
                            raw = handle.read(32769)
                    if len(raw.encode("utf-8")) > 32768:
                        raise StoreError("PAYLOAD_TOO_LARGE")
                    payload = json.loads(raw)
                    result = checks.record(root, options.session, payload,
                                           None if options.expected == "null" else options.expected,
                                           options.request_id, config_path=config_path(),
                                           cursor=cursor(resolve_transcript(source.get("transcript_path"))),
                                           join=options.join)
                    clear_reminder_flags(config_path(), options.session)
                    if is_done(payload.get("phase")):  # the declaration covered the work this record closed
                        clear_reminder_flags(config_path(), options.session, DECLARE_FLAGS)
                elif options.command == "snapshot":
                    if not options.request_id:
                        raise StoreError("REQUEST_ID_REQUIRED")
                    result = snapshot(root, options.session, options.request_id)
                else:
                    if not options.source:
                        raise StoreError("SNAPSHOT_ID_REQUIRED")
                    if any(work == "" for work in works):
                        raise StoreError("INVALID_ARGUMENTS")
                    result = resume(root, options.session, options.source, works)
                    result = {**result, "reconciliation": recovery_context(root, options.session)}
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except (ConfigError, StoreError) as exc:
        detail = search.redact(getattr(exc, "detail", None))  # a stored card's key names are quoted
        extra = search.redact(getattr(exc, "extra", None) or {})  # choices quote card text
        print(json.dumps({"error": str(exc), **({"detail": detail} if detail else {}), **extra}))
        return 1
    except (OSError, UnicodeError, json.JSONDecodeError):
        print(json.dumps({"error": "INPUT_OR_IO_ERROR"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
