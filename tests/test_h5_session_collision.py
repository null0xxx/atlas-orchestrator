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


class TestASecondRequestIsRefusedRatherThanInherited(_Session):
    """Killed by: deleting the guard, or widening it to fire on identical
    re-invocations (which would break resume's idempotence instead)."""

    def test_a_different_request_on_a_finished_run_is_refused(self):
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        with self.assertRaises(ctxstore.StaleRunCollisionError):
            ctxstore.init_run(self.base, self.sid, _packet("review 2", "bbb"))

    def test_the_refusal_names_the_workaround(self):
        """A guard that only says "no" makes the user try again identically. The
        remaining half of H5 has exactly one workaround and the message carries it."""
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        with self.assertRaises(ctxstore.StaleRunCollisionError) as caught:
            ctxstore.init_run(self.base, self.sid, _packet("review 2", "bbb"))
        self.assertIn("Start a new session", str(caught.exception))

    def test_the_finished_run_is_left_exactly_as_it_was(self):
        """Checked before any write. A guard that half-wrote would be worse than
        the defect: it would corrupt a COMPLETED review's record."""
        ctxstore.init_run(self.base, self.sid, _packet("review 1"))
        self.finish()
        before = ctxstore.get_state(self.base, self.sid)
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


class TestTheOrchestratorTurnsTheCollisionIntoAnInstruction(unittest.TestCase):
    """The guard raising is correct; a Python traceback reaching the user is not.

    Both runtimes catch `StaleRunCollisionError` at the `init_run` call site, print
    `SESSION_ALREADY_USED`, exit 3, and carry the directive that the orchestrator
    must stop rather than retry with a different run id. Retrying is the dangerous
    reflex here: any other id runs THIS request against a packet it did not freeze.

    Killed by: removing the try/except from either SKILL, or softening "do not
    retry" — which is the one instruction that keeps a loud refusal from becoming a
    creative workaround.
    """

    SKILLS = (_ROOT / "skills" / "atlas" / "SKILL.md",
              _ROOT / "runtimes" / "opencode" / "skill" / "atlas" / "SKILL.md")

    def test_both_runtimes_catch_it(self):
        for skill in self.SKILLS:
            with self.subTest(runtime=skill.parent.parent.parent.name):
                text = skill.read_text(encoding="utf-8")
                self.assertIn("except ctxstore.StaleRunCollisionError as exc:", text)
                self.assertIn("SESSION_ALREADY_USED", text)

    def test_both_runtimes_forbid_retrying_with_another_run_id(self):
        for skill in self.SKILLS:
            with self.subTest(runtime=skill.parent.parent.parent.name):
                text = skill.read_text(encoding="utf-8")
                self.assertIn("Do not retry, do not pick a different run id", text)

    def test_both_runtimes_tell_the_user_the_remedy(self):
        for skill in self.SKILLS:
            with self.subTest(runtime=skill.parent.parent.parent.name):
                self.assertIn("needs a **new session**",
                              skill.read_text(encoding="utf-8"))


class TestTheLimitationIsClassifiedByAWrittenCriterion(unittest.TestCase):
    """Calling an open defect a "limitation" is the easiest self-deception available
    here, so the criterion is written down and this test holds the classification to
    it. Killed by: deleting §2.8, or dropping H5 from AGENTS.md's open items."""

    def test_the_criterion_exists_and_is_falsifiable(self):
        rules = (_ROOT / "docs" / "engineering-rules.md").read_text(encoding="utf-8")
        self.assertIn("A defect is behaviour that is wrong", rules)
        self.assertIn("is there any input for which the\nsystem produces a wrong "
                      "result", rules)

    def test_h5_is_still_declared_where_a_user_will_meet_it(self):
        agents = (_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("H5 — LIMITATION", agents)
        self.assertIn("start a new session per review", agents)

    def test_the_declining_decision_is_recorded_with_what_would_reverse_it(self):
        plan = (_ROOT / "docs" / "superpowers" / "plans"
                / "2026-09-12-defect-closure-and-gentle-ai-adoption.md"
                ).read_text(encoding="utf-8")
        self.assertIn("Verdict: DO NOT BUILD", plan)
        self.assertIn("What would change it", plan)
