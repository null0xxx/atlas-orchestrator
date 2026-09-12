# tests/test_h5_session_collision.py — H5's silent half, closed; and the pin that
# keeps its remaining half from ever becoming a false green.
#
# H5. One Claude Code session is one `$ATLAS_SESSION_ID`, and the run id IS the
# session id. `ctxstore.init_run` is idempotent by design — the Context Fidelity
# Law forbids overwriting a captured intent — so a SECOND `/atlas` request in the
# same session used to inherit the FIRST one's frozen packet in silence, while the
# orchestrator believed it was reviewing the new request.
#
# WHY THIS WAS NOT A FALSE GREEN, verified rather than assumed (below): the
# resulting `OUTPUT -> INIT` adjacency trips `floorsynth.stale_verdict_defects` and
# the run ends UNVERIFIED. That containment is what made deferring H5 defensible —
# and until this module it existed ONLY as prose inside a `@unittest.skip` message.
# An untested containment is a false green waiting for an unrelated edit.
#
# WHAT IS AND IS NOT CLOSED HERE. Closed: the SILENCE. A colliding request is now
# refused at the only moment it is cheap to act on, instead of burning a whole
# review to reach a CRITICAL whose stated diagnosis is about something else. Still
# open: making a second review WORK, which needs one run per request — the change
# the original challenge showed was large, risky, and capable of making a compacted
# session adopt another session's packet if the re-keying is got wrong. This guard
# re-keys nothing.
import os
import pathlib
import tempfile
import unittest

from scripts import ctxstore, floorsynth, resume

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _packet(intent, baseline="aaa"):
    return {"intent": intent, "success_criteria": ["a"], "scope_paths": ["."],
            "verify_cmd": "true", "baseline_sha": baseline}


class _Session(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = os.path.join(self._tmp.name, ".atlas")
        self.sid = "session-abc"

    def finish(self, run_id=None):
        for stage in ("INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED",
                      "VERIFIED", "OUTPUT"):
            ctxstore.advance(self.base, run_id or self.sid, stage)


class TestASecondRequestGetsItsOwnRun(_Session):
    """H5, closed. Killed by: removing the archive step, which restores inheritance.

    Every earlier design tried to give the SECOND run a different id, and each had
    to reach `$ATLAS_SESSION_ID` at 150 sites across two runtimes -- five of them
    hand-built paths no `ctxstore` change can see. Moving the FIRST run instead
    costs one function and reaches all of them, because request 2 then runs under
    the id every site already writes."""

    def test_the_second_request_runs_its_own_packet(self):
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        ctxstore.init_run(self.base, self.sid, _packet("review 2", "bbb"))
        state = ctxstore.get_state(self.base, self.sid)
        self.assertEqual(state["intent"], "review 2")
        self.assertEqual(state["baseline_sha"], "bbb")
        self.assertEqual(state["current_state"], "INIT")

    def test_the_first_run_is_preserved_whole_not_deleted(self):
        """"Archived" is only reassuring if the evidence survives the move."""
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        ctxstore.write_artifact(self.base, self.sid, "evidence.json", {"run": 1})
        self.finish()
        ctxstore.init_run(self.base, self.sid, _packet("review 2", "bbb"))
        archived = ctxstore.get_state(self.base, self.sid + ".1")
        self.assertEqual(archived["intent"], "review 1")
        self.assertEqual(archived["current_state"], "OUTPUT")
        self.assertEqual(
            ctxstore.read_artifact(self.base, self.sid + ".1", "evidence.json"),
            {"run": 1})

    def test_a_third_request_archives_beside_the_second(self):
        for n, intent in enumerate(("review 1", "review 2", "review 3")):
            ctxstore.init_run(self.base, self.sid, _packet(intent, "sha%d" % n))
            if intent != "review 3":
                self.finish()
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["intent"], "review 3")
        self.assertEqual(ctxstore.get_state(self.base, self.sid + ".1")["intent"],
                         "review 1")
        self.assertEqual(ctxstore.get_state(self.base, self.sid + ".2")["intent"],
                         "review 2")

    def test_the_archive_location_is_reportable(self):
        """The orchestrator has to tell the user WHERE their previous review went,
        and "it is preserved" only reassures if it names the place."""
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        ctxstore.init_run(self.base, self.sid, _packet("review 2", "bbb"))
        self.assertIn((self.sid, self.sid + ".1"), ctxstore.archived_runs())


class TestItFailsClosedWhenItCannotArchive(_Session):
    """If the finished run cannot be moved aside, the ONLY alternative is to
    continue on top of it -- which is the defect. It must refuse instead.

    Killed by: swallowing the OSError, or continuing after it."""

    def test_an_unmovable_run_refuses_rather_than_inherits(self):
        import unittest.mock
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        with unittest.mock.patch("scripts.ctxstore._archive_finished_run",
                                 side_effect=OSError("read-only .atlas")):
            with self.assertRaises(ctxstore.StaleRunCollisionError) as caught:
                ctxstore.init_run(self.base, self.sid, _packet("review 2", "bbb"))
        self.assertIn("could not be archived", str(caught.exception))
        self.assertIn("Start a new session", str(caught.exception))

    def test_the_finished_run_is_untouched_after_a_refusal(self):
        import unittest.mock
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        before = ctxstore.get_state(self.base, self.sid)
        with unittest.mock.patch("scripts.ctxstore._archive_finished_run",
                                 side_effect=OSError("read-only .atlas")):
            with self.assertRaises(ctxstore.StaleRunCollisionError):
                ctxstore.init_run(self.base, self.sid, _packet("review 2", "bbb"))
        self.assertEqual(ctxstore.get_state(self.base, self.sid), before)


class TestIdempotenceIsNotCollateralDamage(_Session):
    """The Context Fidelity Law and the resume path both depend on `init_run`
    being a no-op for a run already in flight. Killed by: firing the guard on a
    non-terminal run, or on an identical packet."""

    def test_re_invocation_mid_run_is_still_silent(self):
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        ctxstore.advance(self.base, self.sid, "INTENT_CAPTURED")
        ctxstore.init_run(self.base, self.sid, _packet("review 2", "bbb"))
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["intent"], "review 1")

    def test_an_identical_retry_after_finishing_is_still_silent(self):
        """That is a retry, not a collision — the same request asked twice."""
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["intent"], "review 1")

    def test_a_fresh_run_id_is_never_affected(self):
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        ctxstore.init_run(self.base, "session-xyz", _packet("review 2", "bbb"))
        self.assertEqual(ctxstore.get_state(self.base, "session-xyz")["intent"],
                         "review 2")


class TestTheTerminalSetHasExactlyOneDefinition(unittest.TestCase):
    """Killed by: retyping the set in `ctxstore`.

    A run that `resume` calls resumable while `ctxstore` calls finished is the H5
    collision wearing a second face — the guard would not fire and resume would
    not adopt, so the request would fall between them."""

    def test_ctxstore_and_resume_share_one_object(self):
        self.assertIs(ctxstore.TERMINAL_RUN_STATES, resume._TERMINAL_RUN_STATES)


class TestTheContainmentThatMakesTheRestDeferrable(_Session):
    """H5's remaining half is safe to defer ONLY because the collision cannot
    produce a green. That claim lived in a skip message and was never executed.
    It is executed here.

    Killed by: `floorsynth.stale_verdict_defects` losing its illegal-adjacency
    condition, or `fsm` gaining an `OUTPUT -> INIT` edge. Either would turn H5
    from a warranted red into a silent false green, and nothing else would notice.
    """

    def test_the_collision_ledger_still_trips_a_blocking_CRITICAL(self):
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        # The shape the orchestrator produces when it starts fresh on a finished
        # run: a second INIT after OUTPUT. Reached directly here because
        # `init_run` now refuses the packet that used to get it here.
        ctxstore.advance(self.base, self.sid, "INIT")
        records = list(ctxstore._iter_log_records(self.base, self.sid))
        defects = floorsynth.stale_verdict_defects(records)
        self.assertEqual([(d["id"], d["severity"]) for d in defects],
                         [("stale-verdict", "CRITICAL")])

    def test_the_illegal_edge_is_still_illegal(self):
        from scripts import fsm
        self.assertFalse(fsm.legal_transition("OUTPUT", "INIT"))


if __name__ == "__main__":
    unittest.main()


class TestBothRuntimesDocumentTheClosedBehaviour(unittest.TestCase):
    """The runtimes must describe what now happens, and must still carry the
    fail-closed instruction for the one case that can still refuse.

    Killed by: dropping the archive description, dropping the `-B` worktree flag,
    or softening "do not retry" on the fail-closed path -- retrying is the
    dangerous reflex there, since any other id runs THIS request against a packet
    it did not freeze."""

    SKILLS = (_ROOT / "skills" / "atlas" / "SKILL.md",
              _ROOT / "runtimes" / "opencode" / "skill" / "atlas" / "SKILL.md")

    def test_both_describe_the_archive(self):
        for skill in self.SKILLS:
            with self.subTest(runtime=skill.parent.parent.parent.name):
                text = skill.read_text(encoding="utf-8")
                self.assertIn("second request in the same session is now supported", text)
                self.assertIn("archives the finished run", text)

    def test_both_keep_the_fail_closed_instruction(self):
        import re
        for skill in self.SKILLS:
            with self.subTest(runtime=skill.parent.parent.parent.name):
                text = skill.read_text(encoding="utf-8")
                # Whitespace-normalised: this instruction sits in prose that wraps,
                # and a line-break is not a change of meaning. Pinning the raw
                # string would make the guard fail on a reflow and pass on a
                # deletion that happened to keep the line short.
                flat = re.sub(r"\s+", " ", text.lower())
                self.assertIn("fail-closed path only", flat)
                self.assertIn("do not retry, do not pick a different run id", flat)

    def test_the_worktree_branch_cannot_collide_with_the_archived_run(self):
        """`-b` aborts when `atlas/<sid>` already exists, which it does after a
        first request in the same session. `-B` resets it -- correct for a scratch
        branch whose run is archived with its evidence."""
        for skill in self.SKILLS:
            with self.subTest(runtime=skill.parent.parent.parent.name):
                text = skill.read_text(encoding="utf-8")
                self.assertIn("git worktree add -B atlas/$ATLAS_SESSION_ID", text)
                self.assertNotIn("git worktree add -b atlas/$ATLAS_SESSION_ID", text)


class TestTheClassificationFoldIsRecorded(unittest.TestCase):
    """H5 was classified a LIMITATION by `docs/engineering-rules.md` §2.8 and
    declined by a 6-lens challenge -- and then closed anyway, an hour later, by a
    design nobody had tried. Both the rule and the fold must stay visible: the rule
    because it is sound, the fold because a classification that ends the search is
    how a real defect becomes permanent.

    Killed by: deleting §2.8, or quietly removing the record that it was superseded
    here."""

    def test_the_criterion_survives(self):
        rules = (_ROOT / "docs" / "engineering-rules.md").read_text(encoding="utf-8")
        self.assertIn("A defect is behaviour that is wrong", rules)

    def test_the_rule_records_that_its_own_example_was_later_closed(self):
        rules = (_ROOT / "docs" / "engineering-rules.md").read_text(encoding="utf-8")
        self.assertIn("classifying it must never end the search", rules)

    def test_the_declining_challenge_records_its_own_supersession(self):
        plan = (_ROOT / "docs" / "superpowers" / "plans"
                / "2026-09-12-defect-closure-and-gentle-ai-adoption.md"
                ).read_text(encoding="utf-8")
        self.assertIn("SUPERSEDED", plan)
