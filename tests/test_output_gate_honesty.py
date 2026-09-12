"""The gates may only offer what something can actually perform (A3/A4/A9).

Three findings, one property. A consent gate that lists an option nobody
implements is worse than a gate with fewer options: the human picks it, and the
orchestrator — forbidden from improvising — has no defined behaviour.

  A3  "Adjust scope" was offered while `scope_paths` has exactly ONE writer in the
      system, `ctxstore.init_run`. Nothing at any gate can widen it. The branch
      revised the PLAN, so the label promised one thing and did another.
  A4  "Refine further" was offered at OUTPUT while `fsm` has NO outgoing edge from
      OUTPUT at all. And `revert` is offered where `rollback_driver` refuses to act
      (it fires only inside `.atlas/<run_id>/worktree`), on the very lane — interactive
      — where the real tree was touched.
  A9  The host appends a free-text option to EVERY AskUserQuestion, so an answer
      matching none of the offered ones was always reachable and had no arm.

These pins assert the PROPERTY, not the wording, and each is written so the fix
cannot be undone silently.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from scripts import fsm, ctxstore  # noqa: E402

_SKILL = (_ROOT / "skills" / "atlas" / "SKILL.md").read_text(encoding="utf-8")

#: A menu line is where an option is OFFERED: it names `AskUserQuestion` AND lists
#: alternatives separated by " / ". Two distinctions matter and were both learned
#: by getting them wrong here:
#:
#:  * Prose that merely *mentions* the tool ("subagents are dispatched through
#:    `AskUserQuestion`") is not a menu, so requiring " / " is not cosmetic.
#:  * Prose that *names a retired option while explaining why it went* is not an
#:    offer either. This repo records folds rather than absorbing them, so a bare
#:    `count("Refine further") == 0` would forbid its own supersession notes —
#:    a pin that makes the honest record unwritable is not a pin worth having.
_MENU = re.compile(r"^[^\n]*`AskUserQuestion`[^\n]* / [^\n]*$", re.M)


def _menus() -> list[str]:
    """Each menu, as a WINDOW rather than a line.

    A markdown option list wraps: `Apply / Discard — or type anything` ends a line
    and `else to discard` begins the next. A line-scoped assertion reports a missing
    arm that is plainly present two words later — a false RED, which is the one kind
    of failure this project treats as worse than a miss. The window is the match plus
    the text that follows it up to the blank line that ends the paragraph.
    """
    out = []
    for m in _MENU.finditer(_SKILL):
        if m.group(0).lstrip().startswith(">"):
            continue
        rest = _SKILL[m.start():]
        end = rest.find("\n\n")
        window = rest if end < 0 else rest[:end]
        # Collapse the wrap. `Apply / Discard — or type anything\n    else to discard`
        # is one sentence to a reader and three fragments to `in`. Normalising here is
        # the difference between pinning the PROPERTY and pinning the line width.
        out.append(re.sub(r"\s+", " ", window).strip())
    return out


class TestTheMachineCannotDoWhatTheMenusUsedToOffer(unittest.TestCase):
    """The premises. If these change, the prose must be revisited deliberately."""

    def test_output_has_no_outgoing_transition(self):
        stages = [s for s in ctxstore.STAGES]
        out = [s for s in stages if fsm.legal_transition("OUTPUT", s)]
        self.assertEqual(out, [], "OUTPUT gained an edge; `Refine further` may be reconsiderable")

    def test_scope_paths_has_exactly_one_SANCTIONED_writer(self):
        """C1's distinction, and this assertion used to get it wrong.

        It read "exactly one writer" and counted literal assignments in
        ``ctxstore.py``. That measures *how many times the field is spelled in
        init_run*, not *who can change it* — and `advance(..., updates=...)` could
        rewrite it at any stage until v4.1.0 closed that. C1 names the distinction
        exactly: **true as policy, false as capability.**

        So this pins the policy it can actually support (one sanctioned writer) AND
        the guard that now makes the capability match it.
        """
        src = (_ROOT / "scripts" / "ctxstore.py").read_text(encoding="utf-8")
        self.assertEqual(
            src.count('"scope_paths": list('), 1,
            "scope_paths is initialised in more than one place; A3's reasoning rests "
            "on init_run being the only sanctioned writer",
        )
        self.assertIn("scope_paths", ctxstore.FROZEN_PACKET_FIELDS,
                      "the capability guard must cover scope_paths, or 'sanctioned' "
                      "is policy with nothing enforcing it")


class TestNoMenuOffersAnUnperformableOption(unittest.TestCase):

    def test_at_least_one_menu_is_found(self):
        """Guard the guard: an empty sweep must not read as a pass."""
        self.assertGreaterEqual(len(_menus()), 2)

    def test_no_menu_offers_refine_further(self):
        """Killed by: re-adding it to either AskUserQuestion line."""
        offenders = [m[:120] for m in _menus() if "Refine further" in m]
        self.assertEqual(offenders, [], "a menu offers `Refine further`, which OUTPUT cannot do:\n" + "\n".join(offenders))

    def test_no_menu_offers_adjust_scope(self):
        offenders = [m[:120] for m in _menus() if "Adjust scope" in m]
        self.assertEqual(offenders, [], "a menu offers `Adjust scope`; scope_paths has one writer, init_run")


class TestEveryGateHasAnArmForAnUnmatchedAnswer(unittest.TestCase):
    """A9. The host guarantees a free-text option; the gate must define its meaning."""

    def test_each_menu_states_the_unmatched_route(self):
        for menu in _menus():
            self.assertIn(
                "or type anything else to", menu,
                "this gate offers no route for an answer matching none of its options, "
                "and the host appends one to every question:\n  %s" % menu.strip(),
            )

    def test_the_rule_is_stated_and_not_only_the_label(self):
        """A label alone is a hint; the rule is what the orchestrator follows."""
        self.assertIn("unmatched, empty, or dismissed answer is a Cancel", _SKILL)
        self.assertIn("unmatched, empty or dismissed answer is a **Discard**", _SKILL)


class TestTheGateDoesNotOfferToUndoWhatNothingCanUndo(unittest.TestCase):
    """A4's other half: `revert` on the lane where rollback_driver refuses to act."""

    def test_the_skill_names_revert_as_the_humans_action(self):
        self.assertIn("`revert` at this gate is the HUMAN's action, not the tool's", _SKILL)
        self.assertIn(".atlas/<run_id>/worktree", _SKILL)
