"""Follow-ups to #148 (#149): the named invalid file in either sort order (N1), a hint of its own for the two
checker-failure states (N3), transcript readers that survive a deeply nested line (P1), and any digest
failure staling the gate and naming the file (P2)."""
import time
from unittest import mock

import test_acceptance
from test_acceptance import AcceptanceCase, SESSION, gate, iso

NESTED = b'{"x": "Edit", "note": "acceptance", "deep": ' + b"[" * 100000 + b"\n"  # json raises RecursionError


class ReviewFilesCase(AcceptanceCase):
    def review(self, files, digest="0" * 64):
        return gate("code-review", "pass", kind="review", files=files, digest=digest)


class InvalidNameOrderTests(ReviewFilesCase):  # N1
    def test_the_invalid_name_is_named_whether_it_sorts_before_or_after_an_unreadable_file(self):
        from provost_runtime.acceptance import unmet_state
        orders = {"invalid-first": ["aaa\x00name", str(self.root / "zzz-missing.py")],
                  "unreadable-first": [str(self.root / "aaa-missing.py"), "zzz\x00name"]}
        for name, files in orders.items():
            with self.subTest(name):
                state = unmet_state(self.review(files), None, str(self.root))
                self.assertIn("stale: reviewed files changed since the review", state)
                self.assertIn("invalid file name '%s'" % ("aaa\\x00name" if name == "invalid-first"
                                                          else "zzz\\x00name"), state)
                self.assertIn("missing.py", state)  # the unreadable file is still named


class DigestFailureTests(ReviewFilesCase):  # P2
    def test_any_exception_while_digesting_makes_the_gate_stale_and_names_the_file_in_either_order(self):
        from provost_runtime import acceptance
        real = acceptance.digest
        for exc in (OSError("boom"), TypeError("boom")):
            for order, files in {"odd-first": ["aaa-odd.py", "zzz-fine.py"],
                                 "odd-last": ["aaa-fine.py", "zzz-odd.py"]}.items():
                with self.subTest(type(exc).__name__, order=order):
                    (self.root / "aaa-fine.py").write_text("x", encoding="utf-8")
                    (self.root / "zzz-fine.py").write_text("x", encoding="utf-8")

                    def digest(names, cwd=None):
                        if any("odd" in name for name in names):
                            raise exc
                        return real(names, cwd)
                    with mock.patch("provost_runtime.acceptance.digest", side_effect=digest):
                        state = acceptance.unmet_state(self.review(files), None, str(self.root))
                    self.assertIsNotNone(state)
                    self.assertIn("stale: reviewed files changed since the review", state)
                    self.assertIn("odd.py", state)

    def test_a_digest_failure_holds_the_turn_and_the_other_gates_are_still_judged(self):
        self.acceptance("feature.json", [self.review(["aaa-odd.py"]), gate("other")])
        with mock.patch("provost_runtime.acceptance.digest", side_effect=TypeError("boom")):
            result = self.stop()
        self.assertEqual(result.get("decision"), "block", result)
        self.assertIn("code-review (stale: reviewed files changed since the review", result["reason"])
        self.assertIn("odd.py", result["reason"])
        self.assertIn("other (pending)", result["reason"])

    def test_a_file_that_became_readable_between_the_two_digests_is_still_named_from_the_first_error(self):  # I1
        from provost_runtime import acceptance
        real = acceptance.digest
        for name in ("aaa.py", "zzz.py"):
            (self.root / name).write_text("x", encoding="utf-8")

        def digest(names, cwd=None):
            if len(names) > 1:  # only the whole-list digest fails; each file alone reads fine afterwards
                raise PermissionError(13, "denied", str(self.root / "aaa.py"))
            return real(names, cwd)
        with mock.patch("provost_runtime.acceptance.digest", side_effect=digest):
            state = acceptance.unmet_state(self.review(["aaa.py", "zzz.py"]), None, str(self.root))
        self.assertIn("aaa.py unreadable", state)

    def test_a_file_name_with_a_control_character_never_reaches_the_reason_raw(self):  # nit 3
        from provost_runtime import acceptance
        real = acceptance.digest
        cases = {"TypeError": (TypeError("boom"), "bad\x07name.py",
                               "'bad\\x07name.py' could not be digested (TypeError)"),
                 "OSError without filename": (OSError("boom"), "bad\x07name.py", "'bad\\x07name.py' unreadable")}
        for label, (exc, name, expected) in cases.items():
            with self.subTest(label):
                def digest(names, cwd=None):
                    if any("bad" in entry for entry in names):
                        raise exc
                    return real(names, cwd)
                with mock.patch("provost_runtime.acceptance.digest", side_effect=digest):
                    state = acceptance.unmet_state(self.review([name]), None, str(self.root))
                self.assertIn(expected, state)
                self.assertNotIn("\x07", state)

    def test_a_missing_file_with_a_newline_in_its_name_is_named_escaped(self):  # pre-existing, same lines
        from provost_runtime.acceptance import unmet_state
        state = unmet_state(self.review([str(self.root / "gone\nfile.py")]), None, str(self.root))
        self.assertIn("gone\\nfile.py' unreadable", state)
        self.assertNotIn("\n", state)

    def test_a_digest_failure_that_is_not_the_files_fault_gets_the_report_it_hint(self):  # nit 1
        self.acceptance("feature.json", [self.review(["aaa-odd.py"])])
        with mock.patch("provost_runtime.acceptance.digest", side_effect=TypeError("boom")):
            reason = self.stop()["reason"]
        self.assertIn("aaa-odd.py could not be digested (TypeError)", reason)
        self.assertIn("acceptance checker itself failed", reason)
        self.assertIn("report it as a bug", reason)
        self.assertNotIn("Run each unmet gate's check", reason)

    def test_an_unreadable_file_keeps_the_ordinary_hint(self):  # nit 1
        self.acceptance("feature.json", [self.review([str(self.root / "gone.py")])])
        reason = self.stop()["reason"]
        self.assertIn("gone.py unreadable", reason)
        self.assertIn("Run each unmet gate's check", reason)
        self.assertNotIn("acceptance checker itself failed", reason)

    def test_a_file_name_that_holds_the_digest_failure_wording_does_not_get_the_report_it_hint(self):  # #165
        name = str(self.root / "odd could not be digested (x).py")  # missing: an ordinary stale gate
        self.acceptance("feature.json", [self.review([name])])
        reason = self.stop()["reason"]
        self.assertIn("could not be digested (x).py unreadable", reason)
        self.assertIn("Run each unmet gate's check", reason)
        self.assertNotIn("acceptance checker itself failed", reason)

    def test_the_fallback_reasons_name_no_file_when_the_failure_names_none(self):  # #165 pins, #164 fallback branches
        from provost_runtime import acceptance
        real = acceptance.digest
        for name in ("aaa.py", "zzz.py"):
            (self.root / name).write_text("x", encoding="utf-8")
        for exc, expected in ((ValueError("boom"), "(an invalid file name, now "),
                              (TypeError("boom"), "(a file could not be digested (TypeError), now ")):
            with self.subTest(type(exc).__name__):
                def digest(names, cwd=None):
                    if len(names) > 1:  # only the whole-list digest fails; each file alone reads fine
                        raise exc
                    return real(names, cwd)
                with mock.patch("provost_runtime.acceptance.digest", side_effect=digest):
                    state = acceptance.unmet_state(self.review(["aaa.py", "zzz.py"]), None, str(self.root))
                self.assertIn("stale: reviewed files changed since the review " + expected, state)

    def test_the_no_file_type_error_fallback_is_a_checker_failure_with_the_report_it_hint(self):  # #165 pin
        from provost_runtime import acceptance
        real = acceptance.digest
        for name in ("aaa.py", "zzz.py"):
            (self.root / name).write_text("x", encoding="utf-8")

        def digest(names, cwd=None):
            if len(names) > 1:  # only the whole-list digest fails; each file alone reads fine
                raise TypeError("boom")
            return real(names, cwd)
        with mock.patch("provost_runtime.acceptance.digest", side_effect=digest):
            state = acceptance.unmet_state(self.review(["aaa.py", "zzz.py"]), None, str(self.root))
            self.assertIsInstance(state, acceptance.CheckerFailed)
            self.acceptance("feature.json", [self.review(["aaa.py", "zzz.py"])])
            reason = self.stop()["reason"]
        self.assertIn("a file could not be digested (TypeError)", reason)
        self.assertIn("acceptance checker itself failed", reason)
        self.assertIn("report it as a bug", reason)
        self.assertNotIn("Run each unmet gate's check", reason)


class CheckerFailureHintTests(AcceptanceCase):  # N3
    def test_a_gate_that_could_not_be_judged_gets_a_report_it_hint_not_the_rerun_hint(self):
        with mock.patch("provost_runtime.acceptance.unmet_state", side_effect=RuntimeError("boom")):
            self.acceptance("feature.json", [gate("odd", "pass")])
            reason = self.stop()["reason"]
        self.assertIn("odd (stale: could not be judged, RuntimeError)", reason)
        self.assertIn("acceptance checker itself failed", reason)
        self.assertIn("report it as a bug", reason)
        self.assertNotIn("Run each unmet gate's check", reason)

    def test_a_file_that_could_not_be_read_gets_a_report_it_hint_not_the_fix_the_json_hint(self):
        path = self.acceptance("feature.json", [gate("odd")])
        with mock.patch("provost_runtime.acceptance.load", side_effect=RuntimeError("boom")):
            reason = self.stop()["reason"]
        self.assertIn("%s: could not be read (RuntimeError)" % path, reason)
        self.assertIn("acceptance checker itself failed", reason)
        self.assertIn("report it as a bug", reason)
        self.assertNotIn("fix each to the schema", reason)

    def test_ordinary_problems_beside_a_checker_failure_keep_their_own_hint(self):
        from provost_runtime import acceptance
        self.acceptance("a.json", [gate("plain-pending")])
        self.acceptance("b.json", None, raw="{not json")
        self.acceptance("c.json", [gate("odd", "pass")])
        real = acceptance.unmet_state

        def unmet_state(item, *args):
            if item["id"] == "odd":
                raise RuntimeError("boom")
            return real(item, *args)
        with mock.patch("provost_runtime.acceptance.unmet_state", side_effect=unmet_state):
            reason = self.stop()["reason"]
        self.assertIn("Run each unmet gate's check", reason)
        self.assertIn("fix each to the schema", reason)
        self.assertIn("report it as a bug", reason)
        self.assertIn("plain-pending (pending)", reason)


class NestedTranscriptTests(AcceptanceCase):  # P1
    edit = test_acceptance.AcceptanceStaleTests.edit

    def setUp(self):
        super().setUp()
        self.calls = 0

    def nest(self):
        with open(self.transcript, "ab") as handle:
            handle.write(NESTED)

    def test_session_files_skips_a_deeply_nested_line_like_an_unreadable_one(self):
        from provost_runtime.acceptance import session_files
        self.nest()
        path = self.acceptance("feature.json", [gate("g")])
        event = {"session_id": SESSION, "transcript_path": str(self.transcript), "cwd": str(self.root)}
        self.assertEqual(session_files(event, self.directory), [path])

    def test_last_edit_skips_a_deeply_nested_line_like_an_unreadable_one(self):
        from provost_runtime.acceptance import _when, last_edit
        self.nest()
        at = int(time.time()) - 600
        self.edit(at)
        event = {"transcript_path": str(self.transcript), "cwd": str(self.root)}
        self.assertEqual(last_edit(event), _when(iso(at)))

    def test_a_deeply_nested_line_does_not_end_enforcement(self):
        self.nest()
        self.acceptance("feature.json", [gate("g")])
        self.assertIn("g", self.stop().get("reason", ""))
