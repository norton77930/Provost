"""Seeded property tests (#142): stdlib random with fixed seeds, no new dependency. Each case is built from
random.Random(seed) and its expectation comes from how the case was built, never from the code under test;
a failing seed shows in the subTest and replays alone."""
import itertools
import json
import os
import random
import time
from collections import Counter
from copy import deepcopy
from unittest import mock
from _support import FixtureCase
from provost_runtime import acceptance, migrate, store
from provost_runtime import redact as log_redact
from provost_runtime.hooks import bind
from provost_runtime.search import redact
from test_prune import backdate

DAY = 86400
# Ordinary text has no "_", "-" or capital A, so it cannot hold or complete any secret by itself.
PLAIN = "abcdefghijklmnopqrstuvwxyz0123456789 \n\t\r.,;:!?()[]{}'\"/@#%&*+=<>~|\u00e9\u65e5\u672c\U0001f600\u00fc"
DELIM = " \n\t,.:;()\"'/\u00e9\u65e5"  # in no token character class
ALNUM = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
CLEAN = "[REDACTED]"


def text(rng, top=40):
    return "".join(rng.choices(PLAIN, k=rng.randint(0, top)))


def chars(rng, alphabet, low, high=None):
    return "".join(rng.choices(alphabet, k=rng.randint(low, high or low)))


# (maker, a delimiter must come before, a delimiter must come after): sk- has a lookbehind and the first three
# end greedily on their character class. Tokens are assembled here so no literal one sits in the source.
TOKENS = {
    "gh": (lambda rng: "gh" + rng.choice("pousr") + "_" + chars(rng, ALNUM, 10, 30), False, True),
    "pat": (lambda rng: "github" + "_pat_" + chars(rng, ALNUM + "_", 10, 30), False, True),
    "sk": (lambda rng: "sk" + "-" + chars(rng, ALNUM + "_-", 16, 40), True, True),
    "akia": (lambda rng: "AK" + "IA" + chars(rng, UPPER, 16), False, False),
    "pem": (lambda rng: "-" * 5 + "BEGIN " + rng.choice(["", "RSA ", "EC ", "OPENSSH "]) + "PRIVATE KEY" + "-" * 5,
            False, False),
}
# Near misses of each alternative: they must come back unchanged.
DECOYS = (
    lambda rng: "x" + "sk-" + chars(rng, ALNUM, 20),            # lookbehind: a letter before sk-
    lambda rng: "_" + "sk-" + chars(rng, ALNUM, 20),
    lambda rng: "sk" + "-" + chars(rng, ALNUM, 15),             # one character short
    lambda rng: "gh" + "p_" + chars(rng, ALNUM, 9),
    lambda rng: "gh" + "a_" + chars(rng, ALNUM, 12),            # a is not one of pousr
    lambda rng: "github" + "_pat_" + chars(rng, ALNUM, 9),
    lambda rng: "AK" + "IA" + chars(rng, UPPER, 15),
    lambda rng: "AK" + "IA" + chars(rng, "abcdefgh", 16),      # lower case
    lambda rng: "-" * 5 + "BEGIN PUBLIC KEY" + "-" * 5,
    lambda rng: "-" * 5 + "BEGIN rsa PRIVATE KEY" + "-" * 5,
    lambda rng: "-" * 5 + "BEGIN PRIVATE KEY" + "-" * 4,
)


def make_string(rng, found):
    """(string, expected): random text with tokens and decoys, each token's expected form being [REDACTED].
    The characters next to a token are picked so it still ends where it was built to end."""
    given, expected = [], []
    for _ in range(rng.randint(0, 5)):
        roll = rng.random()
        if roll < 0.4:
            piece = text(rng)
            given.append(piece)
            expected.append(piece)
        elif roll < 0.55:
            piece = DELIM[0] + rng.choice(DECOYS)(rng) + DELIM[1]
            given.append(piece)
            expected.append(piece)
        else:
            name = rng.choice(sorted(TOKENS))
            make, left, right = TOKENS[name]
            token = make(rng)
            found.append((name, token))
            before = rng.choice(DELIM) if left else rng.choice(["", "x", "7", "Z"])
            after = rng.choice(DELIM) if right else rng.choice(["", "x", "7", "Z"])
            given.append(before + token + after)
            expected.append(before + CLEAN + after)
    return "".join(given), "".join(expected)


def make_value(rng, found, depth=0):
    """(value, expected redact output): nested str, list, dict, numbers, None and bool."""
    roll = rng.random()
    if depth < 3 and roll < 0.25:
        pairs = [make_value(rng, found, depth + 1) for _ in range(rng.randint(0, 4))]
        return [p[0] for p in pairs], [p[1] for p in pairs]
    if depth < 3 and roll < 0.5:
        given, expected = {}, {}
        for index in range(rng.randint(0, 4)):
            key = "k%d%s" % (index, text(rng, 6))
            if rng.random() < 0.3:
                key += TOKENS["gh"][0](rng)  # keys are not redacted
            given[key], expected[key] = make_value(rng, found, depth + 1)
        return given, expected
    if roll < 0.85:
        return make_string(rng, found)
    scalar = rng.choice([0, 7, -3, 2.5, 1e-9, True, False, None, 10 ** 20])
    return scalar, scalar


def strings(value):
    """Every string value (not key) of a nested structure."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)


def tree_bytes(root):
    """{relative path: bytes, or None for a directory} of everything under root."""
    return {path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
            for path in sorted(root.rglob("*"))}


def source_bytes(base):
    """The files migrate reads and must never change: the repo's sessions and archive."""
    return tree_bytes(base / "sessions") | (tree_bytes(base / "archive") if (base / "archive").is_dir() else {})


def normalised(data):
    return data.replace(b"\r\n", b"\n")


class PropertyTests(FixtureCase):
    def fresh_store(self, name):
        """An empty handoff store for one case, so cases never see each other's works or sessions."""
        return mock.patch.dict(os.environ, PROVOST_HANDOFF_HOME=str(self.store_home / name))

    def test_search_redact_replaces_exactly_the_tokens(self):
        seen = Counter()
        for seed in range(400):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                found = []
                value, expected = make_value(rng, found)
                seen.update(name for name, _ in found)
                before = deepcopy(value)
                out = redact(value)
                self.assertEqual(out, expected)
                self.assertEqual(repr(out), repr(expected))  # also the types (True is not 1) and the key order
                self.assertEqual(repr(value), repr(before))  # the input is not mutated
                for _, token in found:
                    self.assertFalse(any(token in item for item in strings(out)), token)
                self.assertEqual(repr(redact(out)), repr(out))  # idempotent
        self.assertEqual(sorted(seen), sorted(TOKENS))  # every alternative was exercised
        self.assertTrue(all(count >= 30 for count in seen.values()), seen)

    def test_log_redact_removes_one_entry_and_leaves_every_other_line(self):
        ws = store.as_workspace(self.root)
        marks = itertools.count()
        for seed in range(5):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                work, session, head = "w%d" % seed, "s%d" % seed, None
                for card in range(rng.randint(1, 2)):
                    payload = dict(self.payload(), work_id=work,
                                   new_decisions=[{"text": "dec-%06d %s" % (next(marks), text(rng, 20))}
                                                  for _ in range(rng.randint(0, 3))],
                                   new_evidence=[{"claim": "clm-%06d %s" % (next(marks), text(rng, 20)),
                                                  "ref": "ref-%06d" % next(marks),
                                                  "state": rng.choice(store.EVIDENCE_STATES)}
                                                 for _ in range(rng.randint(0, 3))])
                    head = store.record(ws, session, payload, head and head["revision"], "q%d" % card)
                log = store.read_log(ws, work)
                path = store._log_paths(ws, work)[0]
                # What each entry's redaction must remove: the JSON form of its content fields.
                content = {e["id"]: [store.encoded(e[k])[1:-1] for k in (("text",) if e["kind"] == "decision"
                                                                         else ("claim", "ref"))] for e in log}
                live = dict(content)
                order = [e["id"] for e in log]
                rng.shuffle(order)
                for entry_id in order[:3]:
                    old = path.read_bytes()
                    out = log_redact.redact(ws, work, entry_id, rng.choice([None, "leaked " + text(rng, 8)]) or None)
                    new = path.read_bytes()
                    self.assertTrue(out["changed"])
                    index = [e["id"] for e in log].index(entry_id)
                    old_lines, new_lines = old.split(b"\n"), new.split(b"\n")
                    self.assertEqual(len(new_lines), len(old_lines))
                    self.assertNotEqual(new_lines[index + 1], old_lines[index + 1])
                    self.assertEqual(new_lines[:index + 1] + new_lines[index + 2:],
                                     old_lines[:index + 1] + old_lines[index + 2:])  # header and other lines
                    live.pop(entry_id)
                    for gone in content[entry_id]:
                        self.assertNotIn(gone, new)
                    for kept in live.values():
                        for part in kept:
                            self.assertIn(part, new)
                    again = log_redact.redact(ws, work, entry_id)
                    self.assertFalse(again["changed"])
                    self.assertEqual(path.read_bytes(), new)

    def test_digest_ignores_spelling_order_and_line_endings_but_not_content(self):
        other = self.root / "elsewhere"
        other.mkdir()
        for seed in range(6):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                tree = self.root / ("t%d" % seed)
                names, texts = [], {}
                for index in range(rng.randint(1, 6)):
                    name = rng.choice(["", "a/", "a/b/"]) + "f%d" % index
                    (tree / name).parent.mkdir(parents=True, exist_ok=True)
                    kind = rng.choice(["text", "text", "empty", "binary"])
                    if kind == "text":
                        texts[name] = "\n".join(text(rng, 20).replace("\r", "") for _ in range(rng.randint(1, 4)))
                        data = texts[name].encode("utf-8")
                    else:
                        data = b"" if kind == "empty" else bytes(rng.randrange(256) for _ in range(rng.randint(1, 60)))
                    (tree / name).write_bytes(data)
                    names.append(name)
                home = os.path.abspath(tree)

                def spell(name):
                    return rng.choice([name, "./" + name, "sub/../" + name, os.path.join(home, name),
                                       os.path.join(home, "x", "..", name)])
                base = acceptance.digest(names, tree)
                self.assertRegex(base, "^[0-9a-f]{64}$")
                for _ in range(2):
                    listing = [spell(n) for n in names + rng.choices(names, k=rng.randint(0, 3))]
                    rng.shuffle(listing)
                    self.assertEqual(acceptance.digest(listing, tree), base)
                    canon = acceptance.canonical_files(listing, tree)
                    self.assertEqual(canon, acceptance.canonical_files(names, tree))
                    self.assertEqual(canon, sorted(set(canon)))  # sorted, no duplicates
                    self.assertEqual(acceptance.canonical_files(canon, other), canon)  # idempotent, cwd-free
                self.assertEqual(acceptance.digest([os.path.join(home, n) for n in names], other), base)
                for name, body in texts.items():  # the same text with CRLF endings
                    (tree / name).write_bytes(body.replace("\n", "\r\n").encode("utf-8"))
                self.assertEqual(acceptance.digest(names, tree), base)
                for name, body in texts.items():
                    (tree / name).write_bytes(body.encode("utf-8"))
                victim = rng.choice(names)
                old = (tree / victim).read_bytes()
                new = old
                while normalised(new) == normalised(old):  # one byte changed, not only a line ending
                    mutable = bytearray(old + b"x" if not old else old)
                    mutable[rng.randrange(len(mutable))] ^= rng.randrange(1, 256)
                    new = bytes(mutable)
                (tree / victim).write_bytes(new)
                self.assertNotEqual(acceptance.digest(names, tree), base, "changed byte")
                (tree / victim).write_bytes(old)
                self.assertEqual(acceptance.digest(names, tree), base)
                (tree / "extra").write_bytes(bytes(rng.randrange(256) for _ in range(rng.randint(0, 20))))
                self.assertNotEqual(acceptance.digest(names + ["extra"], tree), base, "added file")
                dropped = rng.choice(names)
                self.assertNotEqual(acceptance.digest([n for n in names if n != dropped], tree), base, "removed file")
                (tree / "renamed").write_bytes((tree / victim).read_bytes())  # same content under another name
                self.assertNotEqual(acceptance.digest([n if n != victim else "renamed" for n in names], tree), base,
                                    "renamed file")

    def test_migrate_imports_every_decision_and_claim_once_and_only_once(self):
        ws = store.as_workspace(self.root)
        for seed in range(4):
            with self.subTest(seed=seed), self.fresh_store("m%d" % seed):
                rng = random.Random(seed)
                works = ["w%d" % i for i in range(rng.randint(1, 2))]
                sessions = ["s%d" % i for i in range(rng.randint(1, 2))]
                decisions, claims = {w: [] for w in works}, {w: {} for w in works}  # claims: claim -> its state
                ids = itertools.count()
                heads = {}
                for session in sessions:
                    for work in rng.sample(works, rng.randint(1, len(works))):
                        for _ in range(rng.randint(1, 3)):
                            # Restate some earlier ones (any session) and add new ones; a restated claim keeps its state.
                            texts = rng.sample(decisions[work], min(len(decisions[work]), rng.randint(0, 2)))
                            texts += ["decision %d %s" % (next(ids), text(rng, 15)) for _ in range(rng.randint(0, 2))]
                            old = rng.sample(sorted(claims[work]), min(len(claims[work]), rng.randint(0, 2)))
                            new = ["claim %d %s" % (next(ids), text(rng, 15)) for _ in range(rng.randint(0, 2))]
                            decisions[work] += [t for t in texts if t not in decisions[work]]
                            for claim in new:
                                claims[work][claim] = rng.choice(store.EVIDENCE_STATES)
                            evidence = [{"claim": c, "ref": "ref%d" % next(ids), "state": claims[work][c]}
                                        for c in old + new]
                            head = store.current(ws, session, work)
                            heads[work] = self.record_v1(ws, session, dict(
                                self.payload_v1("n", texts, evidence), work_id=work),
                                head["revision"] if head else None, "q%d" % next(ids))
                    if rng.random() < 0.4:
                        store.snapshot(ws, session, "e1")
                base = store._base(ws)
                if rng.random() < 0.5:  # an archive file as prune once wrote them: a copy of a card
                    work = rng.choice(sorted(heads))
                    store.atomic_write(store.handoff_home(), store._archive_path(base / "archive", work), heads[work])
                sources = source_bytes(base)
                out = migrate.migrate(ws, apply=True)
                self.assertEqual((out["skipped"], [w for w in out["works"] if "error" in w]), ([], []))
                full = {w for w in works if decisions[w] or claims[w]}
                self.assertEqual({item["work_id"]: (item["decisions"], item["evidence"]) for item in out["works"]},
                                 {w: (len(decisions[w]), len(claims[w])) for w in full})
                for work in works:
                    log = store.read_log(ws, work)
                    self.assertEqual(Counter(e["text"] for e in log if e["kind"] == "decision"),
                                     Counter(decisions[work]))
                    self.assertEqual(Counter(e["claim"] for e in log if e["kind"] == "evidence"),
                                     Counter(list(claims[work])))
                    self.assertEqual({e["claim"]: e["state"] for e in log if e["kind"] == "evidence"}, claims[work])
                    self.assertTrue(all(e["migrated"] is True and "updates" not in e for e in log))
                logs = {p.name: p.read_bytes() for p in (base / "logs").glob("*.jsonl")}
                again = migrate.migrate(ws, apply=True)
                self.assertEqual([(i["decisions"], i["evidence"]) for i in again["works"]], [(0, 0)] * len(full))
                self.assertIsNone(again["backup"])
                self.assertEqual({p.name: p.read_bytes() for p in (base / "logs").glob("*.jsonl")}, logs)
                self.assertEqual(source_bytes(base), sources)  # sources are only read

    def test_prune_removes_only_what_is_past_its_age_and_not_held(self):
        ws = store.as_workspace(self.root)
        for seed in range(3):
            with self.subTest(seed=seed), self.fresh_store("p%d" % seed):
                rng = random.Random(seed)
                binding_days, expiry_days = rng.randint(5, 20), rng.randint(5, 40)
                sessions = {}  # name -> (kind, age in days, past its limit)
                for index in range(rng.randint(5, 7)):
                    name, kind = "s%d" % index, rng.choice(["binding", "record", "unmigrated", "extra"])
                    limit = binding_days if kind == "binding" else expiry_days
                    age = rng.choice([rng.randint(1, limit - 2), limit + rng.randint(2, 30)])  # 2 days off the limit
                    bind(ws, name, {})
                    directory = store.session_dir(ws, name)
                    if kind == "binding":
                        stamp = time.time() - age * DAY
                        os.utime(directory / "binding.json", (stamp, stamp))
                    else:
                        payload = dict(self.payload(), work_id="w-" + name)
                        if kind == "unmigrated":
                            self.record_v1(ws, name, dict(self.payload_v1(decisions=["decision of " + name]),
                                                          work_id="w-" + name), None, "q")
                        else:
                            store.record(ws, name, payload, None, "q")
                        backdate(directory, age)
                        if kind == "extra":
                            (directory / "notes.txt").write_text("x", encoding="utf-8")
                    sessions[name] = (kind, age, age > limit)
                removable = [n for n, (kind, _, old) in sessions.items() if old and kind in ("binding", "record")]
                roll = rng.random()
                keep = rng.choice(removable) if removable and roll < 0.5 else rng.choice(sorted(sessions)) \
                    if roll < 0.75 else None
                gone = [n for n in removable if n != keep]
                held = {store.session_dir(ws, n).name for n, (kind, _, old) in sessions.items()
                        if kind == "unmigrated" and old and n != keep}
                home = store.handoff_home()
                before = tree_bytes(home)
                now = time.time()
                args = dict(older_than_days=binding_days, expired_older_than_days=expiry_days, keep_session=keep, now=now)
                dry = store.prune(ws, **args)
                self.assertEqual(tree_bytes(home), before)  # a dry run writes nothing
                names = lambda kind: {store.session_dir(ws, n).name for n in gone if sessions[n][0] == kind}
                self.assertEqual({c["session_dir"] for c in dry["candidates"]}, names("binding"))  # the dry run lists
                self.assertEqual({c["session_dir"] for c in dry["expired"]}, names("record"))  # what apply removes
                self.assertEqual({s["entry"] for s in dry["skipped"] if s["reason"] == "UNMIGRATED_DECISIONS"}, held)
                result = store.prune(ws, apply=True, **args)
                prefixes = [store.session_dir(ws, n).relative_to(home).as_posix() for n in gone]
                expected = {path: data for path, data in before.items()
                            if not any(path == p or path.startswith(p + "/") for p in prefixes)}
                self.assertEqual(tree_bytes(home), expected)  # nothing else changed, not one byte
                self.assertEqual((result["removed"], result["expired_removed"]),
                                 tuple(sum(sessions[n][0] == kind for n in gone) for kind in ("binding", "record")))
                self.assertEqual({s["entry"] for s in result["skipped"] if s["reason"] == "UNMIGRATED_DECISIONS"}, held)
                again = store.prune(ws, apply=True, **args)
                self.assertEqual((again["removed"], again["expired_removed"], again["reclaimed"]), (0, 0, 0))
                self.assertEqual(tree_bytes(home), expected)
