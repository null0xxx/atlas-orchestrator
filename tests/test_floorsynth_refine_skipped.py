"""A run that skipped a refine pass the deterministic rule required must not print a green.

THE DEFECT (measured, B10 Codex, run r-20261112T111554Z-28ebd8ea945e, stream item_27). The
root never ran the SKILL's REFINE? decision block: it wrote its own ``refine_decision
{"refine": false}`` and went to OUTPUT although ``verdict.should_refine`` was True (a CRITICAL
coder-fixable ``runcheck`` defect at 0 passes). Claude Code roots did the same on the failing
fixture. That run ended UNVERIFIED anyway -- a CRITICAL blocks ``final_status`` -- but the V7
rule (any CORRECTNESS/SECURITY defect at ANY severity forces one pass) was enforced by prose
alone: a root that skips a V7-forced pass over a LOW/MEDIUM correctness defect ends VERIFIED.

THE FIX. The REFINE? rule now lives in one pure function, ``floorsynth.refine_required``, which
the REFINE? block calls; and the OUTPUT fold calls ``floorsynth.refine_skipped_defects`` over
the SAME merged critic and the append-only ledger. When the last VERIFIED record is not
followed by a REFINE record and the rule, evaluated at the pass count the ledger shows, still
says "refine", the run gets one blocking orchestrator defect and ends UNVERIFIED.

Every ledger here is truncated where the SKILL calls the fold (no OUTPUT record), per the H6
lesson in ``tests/test_v1521_regressions.py``.
"""
from __future__ import annotations

import pathlib
import sys
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import floorsynth, quality, verdict  # noqa: E402

_PRE = ["INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED"]


def _recs(stages, **last):
    out = [{"run_id": "r", "stage": s, "ts": "2026-11-12T11:10:30Z"} for s in stages]
    if last:
        out[-1].update(last)
    return out


def _merged(*defects):
    return {"dimensions": {}, "verdict": "FAIL" if defects else "OK", "defects": list(defects)}


def _d(did="C1", category="CORRECTNESS", severity="LOW"):
    return {"id": did, "category": category, "severity": severity,
            "location": "a.py:1", "fix": "f"}


_ONE_PASS = _PRE + ["CODED", "VERIFIED"]
_TWO_PASS = _ONE_PASS + ["REFINE", "CODED", "VERIFIED"]
_THREE_PASS = _TWO_PASS + ["REFINE", "CODED", "VERIFIED"]


class TestRefineRequiredIsTheSkillRule(unittest.TestCase):
    """``refine_required`` is the REFINE? decision, moved verbatim out of the heredoc."""

    def test_blocking_coder_defect_refines_under_the_cap(self):
        """Killed by: dropping the ``should_refine`` clause."""
        for passes in (0, 1):
            with self.subTest(passes=passes):
                self.assertTrue(floorsynth.refine_required(
                    _merged(_d(category="CODE-QUALITY", severity="HIGH")), passes))

    def test_the_cap_halts_the_blocking_case(self):
        """Killed by: replacing ``verdict.should_refine`` with a bare blocking test."""
        self.assertFalse(floorsynth.refine_required(
            _merged(_d(category="CODE-QUALITY", severity="CRITICAL")), verdict.MAX_PASSES))

    def test_v7_forces_exactly_one_pass_at_any_severity(self):
        """Killed by: dropping the V7 clause, or its ``passes < 1`` guard."""
        for cat in ("CORRECTNESS", "SECURITY"):
            with self.subTest(category=cat):
                self.assertTrue(floorsynth.refine_required(_merged(_d(category=cat)), 0))
                self.assertFalse(floorsynth.refine_required(_merged(_d(category=cat)), 1))

    def test_a_low_defect_of_another_category_does_not_refine(self):
        """Killed by: a V7 clause that ignores the category."""
        self.assertFalse(floorsynth.refine_required(
            _merged(_d(category="CODE-QUALITY", severity="MEDIUM")), 0))

    def test_orchestrator_ids_never_drive_the_decision(self):
        """The I1 filter: an orchestrator CORRECTNESS/CRITICAL defect burns no coder pass.

        Killed by: dropping the ``ORCHESTRATOR_DEFECT_IDS`` filter (either clause fires).
        """
        merged = _merged(_d("dimension-dissent:correctness", "CORRECTNESS", "CRITICAL"),
                         _d("stale-verdict", "DOES-IT-RUN", "CRITICAL"))
        self.assertFalse(floorsynth.refine_required(merged, 0))

    def test_refine_skipped_is_itself_an_orchestrator_id(self):
        """Killed by: leaving the new id out of the set (it would be handed to the coder,
        and -- were its category ever CORRECTNESS -- drive the very pass it reports)."""
        self.assertIn("refine-skipped", floorsynth.ORCHESTRATOR_DEFECT_IDS)

    def test_a_missing_defect_list_is_no_refine(self):
        self.assertFalse(floorsynth.refine_required({}, 0))


class TestRefineSkippedBlocks(unittest.TestCase):

    def test_the_measured_codex_shape_is_blocked(self):
        """CRITICAL coder-actionable runcheck defect, 0 passes, VERIFIED → OUTPUT.

        Killed by: a fold that is not called, or a function that returns [] unconditionally.
        """
        got = floorsynth.refine_skipped_defects(
            _merged(_d("runcheck", "DOES-IT-RUN", "CRITICAL")), _recs(_ONE_PASS))
        self.assertEqual([(d["id"], d["severity"]) for d in got],
                         [("refine-skipped", "CRITICAL")])
        self.assertTrue(got[0]["fix"].startswith("ORCHESTRATOR ACTION — not a coder task:"))

    def test_the_v7_false_green_is_blocked(self):
        """THE false green: a LOW CORRECTNESS defect is not blocking, so ``final_status``
        alone said OK. Killed by: a check that consults only ``should_refine``."""
        merged = _merged(_d(severity="LOW"))
        self.assertEqual(verdict.final_status(merged, False), "OK")   # the hole, measured
        got = floorsynth.refine_skipped_defects(merged, _recs(_ONE_PASS))
        self.assertEqual(len(got), 1)
        folded = dict(merged, defects=merged["defects"] + got)
        self.assertEqual(verdict.final_status(folded, False), "UNVERIFIED")

    def test_a_second_pass_owed_under_the_cap_is_blocked(self):
        """One REFINE taken, a coder HIGH remains: ``should_refine(…, 1)`` is True.

        Killed by: counting passes as REFINE records + 1, or using MAX_PASSES - 1 as cap.
        """
        got = floorsynth.refine_skipped_defects(
            _merged(_d(category="CODE-QUALITY", severity="HIGH")), _recs(_TWO_PASS))
        self.assertEqual([d["id"] for d in got], ["refine-skipped"])

    def test_the_reason_names_only_the_rule_that_fired(self):
        """Fold M-1: a blocking non-correctness defect names the base rule only; a LOW
        correctness defect names V7 only; a HIGH correctness defect names both.

        Killed by: a reason text that always lists both rules.
        """
        base = floorsynth.refine_skipped_defects(
            _merged(_d(category="CODE-QUALITY", severity="HIGH")), _recs(_ONE_PASS))[0]["fix"]
        v7 = floorsynth.refine_skipped_defects(
            _merged(_d(severity="LOW")), _recs(_ONE_PASS))[0]["fix"]
        both = floorsynth.refine_skipped_defects(
            _merged(_d(severity="HIGH")), _recs(_ONE_PASS))[0]["fix"]
        self.assertIn("CRITICAL/HIGH", base)
        self.assertNotIn("V7", base)
        self.assertIn("V7", v7)
        self.assertNotIn("CRITICAL/HIGH", v7)
        self.assertIn("CRITICAL/HIGH", both)
        self.assertIn("V7", both)
        for fix in (base, v7, both):
            self.assertIn("0 refine pass(es)", fix)

    def test_the_defect_is_schema_valid(self):
        """Its category must be a rubric dimension, or ``enforce_critic_schema`` rejects it."""
        got = floorsynth.refine_skipped_defects(_merged(_d()), _recs(_ONE_PASS))
        merged = verdict.merge([], got)
        self.assertEqual(quality.enforce_critic_schema(merged), [])


class TestDiagnoseMode(unittest.TestCase):
    """``diagnose=True`` for the Claude Stop hook, which judges a FINISHED run: the same
    branches, diagnosis text only -- no remedy, no ORCHESTRATOR ACTION prefix."""

    def test_diagnose_returns_condition_and_diagnosis_from_the_same_branches(self):
        """Killed by: a diagnose mode that ignores which clause fired."""
        got = floorsynth.refine_skipped_defects(
            _merged(_d(severity="HIGH")), _recs(_ONE_PASS), diagnose=True)
        self.assertEqual([k for k, _ in got], ["base", "v7"])
        got = floorsynth.refine_skipped_defects(
            _merged(_d(severity="LOW")), _recs(_ONE_PASS), diagnose=True)
        self.assertEqual([k for k, _ in got], ["v7"])
        self.assertIn("V7", got[0][1])

    def test_diagnosis_carries_no_remedy(self):
        """Killed by: returning the emitted ``fix`` (its remedy is an in-loop instruction)."""
        for _k, why in floorsynth.refine_skipped_defects(
                _merged(_d(severity="HIGH")), _recs(_ONE_PASS), diagnose=True):
            self.assertIn("required a refine pass after the last VERIFIED", why)
            self.assertNotIn("ORCHESTRATOR ACTION", why)
            self.assertNotIn("never decide", why)
            self.assertNotIn("UNVERIFIED", why)

    def test_diagnose_is_silent_where_the_emitter_is(self):
        self.assertEqual(floorsynth.refine_skipped_defects(
            _merged(_d(severity="LOW")), _recs(_TWO_PASS), diagnose=True), [])
        self.assertEqual(floorsynth.refine_skipped_defects(
            _merged(_d(severity="LOW")), _recs(_ONE_PASS + ["OUTPUT"], cancelled=True),
            diagnose=True), [])

    def test_a_finished_ledger_with_its_output_record_still_fires(self):
        """The hook reads the ledger AFTER advance(OUTPUT); the trailing OUTPUT record must not
        hide the skip. Killed by: treating any record after VERIFIED as a taken pass."""
        got = floorsynth.refine_skipped_defects(
            _merged(_d()), _recs(_ONE_PASS + ["OUTPUT"]), diagnose=True)
        self.assertEqual([k for k, _ in got], ["v7"])


class TestHonestRunsAreUnaffected(unittest.TestCase):
    """The vacuity guards: every honest terminal shape is silent."""

    def test_a_clean_run(self):
        self.assertEqual(floorsynth.refine_skipped_defects(_merged(), _recs(_ONE_PASS)), [])

    def test_the_refine_was_taken_and_fixed_everything(self):
        self.assertEqual(floorsynth.refine_skipped_defects(_merged(), _recs(_TWO_PASS)), [])

    def test_v7_satisfied_by_one_pass(self):
        """A LOW correctness defect left after one refine pass is the rule's own outcome.

        Killed by: dropping V7's ``passes < 1`` guard inside the shared rule.
        """
        self.assertEqual(floorsynth.refine_skipped_defects(
            _merged(_d(severity="LOW")), _recs(_TWO_PASS)), [])

    def test_the_cap_reached_with_a_residual_blocking_defect(self):
        """Two passes and still red: UNVERIFIED by ``final_status``, never by this defect.

        Killed by: ignoring MAX_PASSES (the honest capped run would be accused).
        """
        self.assertEqual(floorsynth.refine_skipped_defects(
            _merged(_d(severity="CRITICAL")), _recs(_THREE_PASS)), [])

    def test_the_degraded_could_not_verify_path(self):
        """A REFINE after the last VERIFIED: the pass WAS taken (the coder then timed out).
        ``budget_exhausted`` already ends it UNVERIFIED; accusing it of skipping would be a
        fabricated diagnosis. Killed by: counting passes from the whole ledger without the
        trailing-REFINE early return (should_refine(…, 1) is True on this critic).
        """
        self.assertEqual(floorsynth.refine_skipped_defects(
            _merged(_d(severity="CRITICAL")), _recs(_ONE_PASS + ["REFINE"])), [])

    def test_the_refine_pass_re_entered_coded_without_verifying(self):
        """REFINE → CODED, never re-VERIFIED: the stale-verdict fold owns this shape."""
        self.assertEqual(floorsynth.refine_skipped_defects(
            _merged(_d(severity="CRITICAL")), _recs(_ONE_PASS + ["REFINE", "CODED"])), [])

    def test_only_orchestrator_defects_remain(self):
        """Orchestrator work never burns a coder pass, so skipping one is not a skip."""
        self.assertEqual(floorsynth.refine_skipped_defects(
            _merged(_d("critic-missing:security", "SECURITY", "CRITICAL")),
            _recs(_ONE_PASS)), [])

    def test_a_ledger_that_never_verified(self):
        """No VERIFIED: no REFINE? decision was ever due (stale-verdict names the gap)."""
        self.assertEqual(floorsynth.refine_skipped_defects(
            _merged(_d(severity="CRITICAL")), _recs(_PRE + ["CODED"])), [])
        self.assertEqual(floorsynth.refine_skipped_defects(_merged(_d()), []), [])
        self.assertEqual(floorsynth.refine_skipped_defects(_merged(_d()), None), [])

    def test_a_cancelled_ledger(self):
        """A ledger ending ``OUTPUT{cancelled}`` is a sanctioned exit, as in
        ``stale_verdict_defects``. The SKILL's two producers (pre-CODE cancel, the E-1
        unresolvable-baseline abort) never run the OUTPUT fold, but the Stop hook reads the
        finished ledger, so the guard is live there. This fixture is not one of those two
        producer shapes; it isolates the guard: VERIFIED then a cancelled OUTPUT, with a
        V7-forcing defect that would otherwise fire.

        Killed by: dropping the cancelled early return.
        """
        recs = _recs(_ONE_PASS + ["OUTPUT"], cancelled=True)
        self.assertEqual(floorsynth.refine_skipped_defects(_merged(_d()), recs), [])

    def test_rollback_markers_and_non_dicts_are_ignored(self):
        recs = _recs(_TWO_PASS) + [{"stage": "ROLLBACK"}, "junk"]
        self.assertEqual(floorsynth.refine_skipped_defects(
            _merged(_d(severity="LOW")), recs), [])


if __name__ == "__main__":
    unittest.main()
