"""A ledger that skipped a mandatory stage must not print a green at OUTPUT.

THE DEFECT (measured, B10 Codex on candidate 1521e71, all four fixtures). The root called
``ctxstore.start_run`` and went straight to ``advance(..., "TRIAGED")``, never recording
``INIT`` or ``INTENT_CAPTURED``. Every adjacent pair of the remaining ledger
(``TRIAGED → GROUNDED → CODED → VERIFIED``) is a legal transition, so none of the three
``stale_verdict_defects`` conditions fired, and the OUTPUT block's ``verdict.missing_stages``
is a REPORTING rung only (``tests/test_output_missing_stage_is_reported_not_written.py``
pins why it may never be "repaired" by ``advance``). The run printed ``✅ VERIFIED``.
The only other reader of ``missing_stages`` is the Claude Code Stop hook
(``scripts/stop_completeness.py``), so on every other host nothing blocked it.

THE FIX pins a fourth condition on the same single ``stale-verdict`` defect: a mandatory
stage that precedes OUTPUT is absent from the ledger. OUTPUT itself is excluded, because the
SKILL evaluates the fold BEFORE its own ``advance(..., "OUTPUT")``.

Every fixture here is truncated exactly where the SKILL calls the fold (no OUTPUT record),
per the H6 lesson recorded in ``tests/test_v1521_regressions.py``.
"""
from __future__ import annotations

import pathlib
import sys
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import floorsynth  # noqa: E402

_HONEST = ["INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED", "VERIFIED"]


def _recs(stages):
    return [{"run_id": "r", "stage": s, "ts": "2026-11-12T11:10:30Z"} for s in stages]


class TestSkippedMandatoryStageBlocks(unittest.TestCase):

    def test_the_measured_codex_ledger_is_blocked(self):
        """Killed by: a fold that only checks adjacency/ordering (the shipped 1521e71 shape)."""
        got = floorsynth.stale_verdict_defects(
            _recs(["TRIAGED", "GROUNDED", "CODED", "VERIFIED"]))
        self.assertEqual([(d["id"], d["severity"]) for d in got],
                         [("stale-verdict", "CRITICAL")])
        self.assertIn("INIT", got[0]["fix"])
        self.assertIn("INTENT_CAPTURED", got[0]["fix"])

    def test_a_skipped_middle_stage_is_blocked(self):
        """GROUNDED skipped: ``TRIAGED → CODED`` is not an fsm edge, so the adjacency reason
        fires too; both are named in the ONE defect, and (d) names the stage.

        Killed by: dropping condition (d) (the GROUNDED name disappears) or emitting two defects.
        """
        got = floorsynth.stale_verdict_defects(
            _recs(["INIT", "INTENT_CAPTURED", "TRIAGED", "CODED", "VERIFIED"]))
        self.assertEqual(len(got), 1)
        self.assertIn("mandatory stage(s) GROUNDED,", got[0]["fix"])
        self.assertIn("not a legal transition", got[0]["fix"])
        # co-firing reasons must not invite the back-fill the shared tail forbids
        self.assertNotIn("reconstruct", got[0]["fix"])
        self.assertNotIn("re-run", got[0]["fix"])

    def test_the_reason_names_only_the_missing_stages(self):
        """Fold M-1: a ledger whose only fault is the absent VERIFIED gets that diagnosis and
        no other -- not the ordering, adjacency or trailing-REFINE reason.

        Killed by: a reason text that lists every mandatory stage, or a shared remedy that
        invites a back-fill.
        """
        got = floorsynth.stale_verdict_defects(
            _recs(["INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED"]))
        self.assertEqual(len(got), 1)
        fix = got[0]["fix"]
        self.assertIn("mandatory stage(s) VERIFIED,", fix)
        for other in ("post-dates the last VERIFIED", "not a legal transition",
                      "a REFINE record post-dates"):
            self.assertNotIn(other, fix)
        self.assertIn("never back-fill a stage record with advance()", fix)


class TestDiagnoseReturnsTheSameBranchesWithoutRemedies(unittest.TestCase):
    """``diagnose=True`` feeds the Claude Stop hook, which judges a FINISHED run: it must name
    exactly the conditions that fire, with no in-loop remedy text.

    Killed by: a reason constant that loses (or gains a second) diagnosis/remedy separator, a
    diagnose path that drops a condition, or one that keeps the remedy half of a reason."""

    _ONLY = {
        "ordering": ["INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED", "VERIFIED", "REFINE", "CODED"],
        "adjacency": ["INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED", "VERIFIED", "CODED", "VERIFIED"],
        "refine": ["INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED", "VERIFIED", "REFINE"],
        "missing": ["TRIAGED", "GROUNDED", "CODED", "VERIFIED"],
    }

    def test_every_reason_has_exactly_one_separator(self):
        for name in ("_STALE_REASON_ORDERING", "_STALE_REASON_ADJACENCY",
                     "_STALE_REASON_REFINE_UNRESOLVED", "_STALE_REASON_MISSING"):
            with self.subTest(reason=name):
                self.assertEqual(getattr(floorsynth, name).count(floorsynth._REASON_SPLIT), 1)

    def test_each_condition_alone_is_named_without_any_remedy(self):
        for cond, seq in self._ONLY.items():
            got = floorsynth.stale_verdict_defects(_recs(seq), diagnose=True)
            with self.subTest(condition=cond):
                self.assertIn(cond, [k for k, _ in got])
                why = dict(got)[cond]
                for remedy in ("re-run", "re-enter CODED and", "identify the", "report the", "ends ⚠️"):
                    self.assertNotIn(remedy, why)

    def test_the_s10_shape_names_ordering_without_its_rerun_remedy(self):
        seq = ["INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED", "VERIFIED", "REFINE", "CODED"]
        got = floorsynth.stale_verdict_defects(_recs(seq), diagnose=True)
        self.assertEqual([k for k, _ in got], ["ordering"])
        self.assertIn("post-dates the last VERIFIED", got[0][1])
        self.assertNotIn("re-run", got[0][1])

    def test_the_codex_shape_names_missing_only(self):
        got = floorsynth.stale_verdict_defects(_recs(["TRIAGED", "GROUNDED", "CODED", "VERIFIED"]), diagnose=True)
        self.assertEqual([k for k, _ in got], ["missing"])
        self.assertIn("INIT, INTENT_CAPTURED", got[0][1])

    def test_an_honest_ledger_has_no_diagnosis(self):
        self.assertEqual(floorsynth.stale_verdict_defects(_recs(_HONEST), diagnose=True), [])


class TestHonestLedgersStaySilent(unittest.TestCase):

    def test_the_honest_single_pass_is_silent_at_the_evaluation_point(self):
        """OUTPUT is not yet recorded when the fold runs; it must never count as missing.

        Killed by: including OUTPUT in the mandatory set condition (d) checks."""
        self.assertEqual(floorsynth.stale_verdict_defects(_recs(_HONEST)), [])

    def test_the_clarify_path_is_silent(self):
        seq = ["INIT", "INTENT_CAPTURED", "CLARIFY", "TRIAGED", "GROUNDED", "CODED", "VERIFIED"]
        self.assertEqual(floorsynth.stale_verdict_defects(_recs(seq)), [])

    def test_the_two_pass_refine_is_silent(self):
        seq = _HONEST + ["REFINE", "CODED", "VERIFIED"]
        self.assertEqual(floorsynth.stale_verdict_defects(_recs(seq)), [])

    def test_a_terminated_honest_run_is_silent(self):
        self.assertEqual(floorsynth.stale_verdict_defects(_recs(_HONEST + ["OUTPUT"])), [])

    def test_a_sanctioned_cancel_is_still_skipped(self):
        """The early return for ``OUTPUT{cancelled}`` precedes every condition; a pre-CODE
        cancel legitimately has no CODED/VERIFIED and must stay silent."""
        recs = _recs(["INIT", "INTENT_CAPTURED", "TRIAGED"])
        recs.append({"run_id": "r", "stage": "OUTPUT", "ts": "t", "cancelled": True})
        self.assertEqual(floorsynth.stale_verdict_defects(recs), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
