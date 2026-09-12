"""Both skills must state the trailing-`REFINE` exception, and state it the same way.

THE DEFECT (A2). `skills/atlas/SKILL.md` has always carried the prohibition: a run
whose last recorded stage is `REFINE` resumes at **`CODED`, never `OUTPUT`**,
because `OUTPUT` would print a status computed from a verdict that decision had
already superseded — the forced pass never ran and the run reports ✅ for a tree
nothing re-verified.

`skills/atlas-resume/SKILL.md` said only *"re-enter at the stage **after** the last
one recorded `done`"*, with no exception. `ctxstore.STAGES` puts `OUTPUT`
immediately after `REFINE`, so following the resume skill literally does the thing
the orchestrator skill explicitly forbids.

**That file is the sessionStart body** — the copy re-injected after a compaction,
which is frequently the orchestrator's only instruction at that moment. Of the two
places this rule could be missing, it was missing from the more dangerous one.

WHY A TEST AND NOT JUST AN EDIT. These are two independently authored statements of
one rule, and they have already drifted once. A pin that only checked `atlas-resume`
would not notice `atlas` changing underneath it, so this asserts **agreement**: the
same normative sentence in both files, and the successor relation it depends on
still true in `STAGES`.
"""
from __future__ import annotations

import unittest
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from scripts import ctxstore, fsm  # noqa: E402

_ATLAS = _ROOT / "skills" / "atlas" / "SKILL.md"
_RESUME = _ROOT / "skills" / "atlas-resume" / "SKILL.md"
#: The opencode port carries its own copies of both skills. A5 established that a
#: pin scoped to one runtime IS the defect: the same sentence was live and wrong in
#: `runtimes/opencode/` while the Claude Code side had been corrected. Measured again
#: here — the trailing-REFINE exception was missing from the opencode resume skill too.
_OC_RESUME = _ROOT / "runtimes" / "opencode" / "skill" / "atlas-resume" / "SKILL.md"

#: The clause that carries the rule. Short enough to survive reflow, specific
#: enough that deleting the rule deletes it.
_NORMATIVE = "at `CODED`, never `OUTPUT`"


class TestTheExceptionIsStatedInBothSkills(unittest.TestCase):

    def test_the_orchestrator_states_it(self):
        self.assertIn(_NORMATIVE, _ATLAS.read_text(encoding="utf-8"))

    def test_every_resume_skill_states_it_too(self):
        """Killed by: deleting the exception from either resume skill — which is how
        it shipped, on BOTH runtimes."""
        for path in (_RESUME, _OC_RESUME):
            self.assertIn(
                _NORMATIVE, path.read_text(encoding="utf-8"),
                "%s is a resume body, read precisely when context was lost. Without "
                "this exception it instructs the resume the orchestrator forbids."
                % path.relative_to(_ROOT),
            )

    def test_both_also_carry_the_reason_not_only_the_rule(self):
        """A rule with its reason stripped is re-derived away by the next author."""
        for path in (_ATLAS, _RESUME, _OC_RESUME):
            text = path.read_text(encoding="utf-8")
            self.assertIn("nothing re-verified", text, path.name)
            self.assertIn("budget_exhausted = True", text, path.name)


class TestThePremiseTheExceptionRestsOn(unittest.TestCase):
    """If these stop holding, the exception is describing a machine that changed."""

    def test_output_really_does_follow_refine_in_STAGES(self):
        stages = list(ctxstore.STAGES)
        self.assertIn("REFINE", stages)
        self.assertEqual(
            stages[stages.index("REFINE") + 1], "OUTPUT",
            "the exception exists because the NEXT member after REFINE is OUTPUT. "
            "If STAGES changed, revisit the prose rather than this assertion.",
        )

    def test_refine_to_coded_is_already_legal_so_no_new_advance_is_implied(self):
        self.assertTrue(
            fsm.legal_transition("REFINE", "CODED"),
            "the remedy resumes at CODED; if that transition were illegal the "
            "exception would require a state-machine change, not prose",
        )
