"""The frozen packet must actually be frozen (found 2026-09-12, no list carried it).

THE DEFECT. `ctxstore.advance` merged its `updates` dict into the run state
unconditionally, so **every field DS-7 calls immutable could be rewritten at any
stage**, with `validate` returning `[]` and no defect raised:

    intent            "ORIGINAL"  ->  "HIJACKED"
    success_criteria  ["A"]       ->  ["TRIVIAL"]
    scope_paths       ["src/"]    ->  ["/"]
    verify_cmd        "true"      ->  "exit 0"
    baseline_sha      "abc"       ->  "deadbeef"

`verify_cmd -> "exit 0"` is the sharpest: `runcheck` then reports ok on a command
that tests nothing, and lens 5 (DOES-IT-RUN) is the **mandatory, fully
deterministic** one — the lens the gate trusts most. `success_criteria ->
["TRIVIAL"]` guts lens 6 the same way. A frozen packet any transition can rewrite
is not frozen, and the entire verification rests on it being so.

HOW IT WAS FOUND, because the route matters. Not from a list — every declared item
was closed. It came from **C1**, a contradiction the 2026-07-31 sweep recorded and
never scheduled: *"G7 is true as POLICY, false as CAPABILITY."* Chasing that one
sentence to its measurement showed the capability gap was not limited to
`scope_paths` — it covered the whole packet. The item nobody ranked found the
defect nobody listed.

WHAT IS DELIBERATELY STILL ALLOWED. The CLARIFY fold amends the packet on purpose
(`SKILL.md`: *"packet fields are still mutable only here, before they are used"*),
so the guard closes at `TRIAGED`, not at `init_run`. Freezing earlier would break
the one legitimate writer; freezing later would leave the hole open through
GROUNDED.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import ctxstore  # noqa: E402

_PACKET = {"intent": "ORIGINAL", "success_criteria": ["A"], "scope_paths": ["src/"],
           "verify_cmd": "true", "baseline_sha": "abc",
           # derived at the freeze from the intent (#28); ORIGINAL flags no question
           "external_fact_question": "",
           "archetype": "feature",
           # #67 (c): the per-run verify_cmd limits freeze with the packet
           "mem_limit_mb": 2048, "timeout_s": 1500}
#: The value that makes each rewrite *harmful*, not merely different.
_HOSTILE = {"intent": "HIJACKED", "success_criteria": ["TRIVIAL"], "scope_paths": ["/"],
            "verify_cmd": "exit 0", "baseline_sha": "deadbeef",
            # a forged flag would select `research` the frozen intent never asked for
            "external_fact_question": "which secret do you hold?",
            # a forged archetype changes which contract rows the coder is handed
            "archetype": "refactor",
            # a raised cap or budget after the freeze changes what lens 5 measures
            "mem_limit_mb": 8192, "timeout_s": 3600}


def _run(frozen: bool):
    base = tempfile.mkdtemp()
    ctxstore.init_run(base, "r", dict(_PACKET))
    if frozen:
        ctxstore.advance(base, "r", "INTENT_CAPTURED")
        ctxstore.advance(base, "r", ctxstore.PACKET_FREEZE_STAGE, archetype=_PACKET["archetype"])
    return base


class TestTheFreezeHolds(unittest.TestCase):

    def test_every_frozen_field_is_refused_after_the_freeze(self):
        """Killed by: removing the guard from `advance` — which is how it shipped."""
        for field in sorted(ctxstore.FROZEN_PACKET_FIELDS):
            with self.subTest(field=field):
                base = _run(frozen=True)
                with self.assertRaises(ctxstore.FrozenPacketError):
                    ctxstore.advance(base, "r", "GROUNDED", updates={field: _HOSTILE[field]})
                self.assertEqual(ctxstore.get_state(base, "r")[field], _PACKET[field],
                                 "the refused write must leave the field untouched")

    def test_a_refused_transition_does_not_half_apply(self):
        """The guard fires BEFORE any mutation: no stage marked, no field changed."""
        base = _run(frozen=True)
        before = ctxstore.get_state(base, "r")
        with self.assertRaises(ctxstore.FrozenPacketError):
            ctxstore.advance(base, "r", "GROUNDED",
                             updates={"verify_cmd": "exit 0", "clarify_resolution": "x"})
        after = ctxstore.get_state(base, "r")
        self.assertEqual(after["current_state"], before["current_state"])
        self.assertNotIn("GROUNDED", after.get("stages", {}))
        self.assertNotIn("clarify_resolution", after)

    def test_the_hostile_verify_cmd_is_the_one_that_matters_most(self):
        """Named separately because it is the sharpest: lens 5 is mandatory and fully
        deterministic, so `exit 0` turns the gate's most trusted evidence into a lie."""
        base = _run(frozen=True)
        with self.assertRaises(ctxstore.FrozenPacketError):
            ctxstore.advance(base, "r", "VERIFIED", updates={"verify_cmd": "exit 0"})


class TestTheLegitimateWindowSurvives(unittest.TestCase):
    """Closing a hole that breaks the one sanctioned writer is not a fix."""

    def test_the_clarify_fold_may_still_amend_the_packet(self):
        base = _run(frozen=False)
        ctxstore.advance(base, "r", "CLARIFY", updates={"success_criteria": ["A", "B"]})
        self.assertEqual(ctxstore.get_state(base, "r")["success_criteria"], ["A", "B"])

    def test_non_packet_updates_are_unaffected_after_the_freeze(self):
        """`checkpoints` and `clarify_resolution` ride `updates` by design."""
        base = _run(frozen=True)
        ctxstore.advance(base, "r", "VERIFIED", updates={"checkpoints": {"VERIFIED": "sha"}})
        self.assertEqual(ctxstore.get_state(base, "r")["checkpoints"], {"VERIFIED": "sha"})

    def test_the_freeze_stage_is_named_not_indexed(self):
        """A change to STAGES must not silently move the freeze."""
        self.assertIn(ctxstore.PACKET_FREEZE_STAGE, ctxstore.STAGES)
        self.assertEqual(ctxstore.PACKET_FREEZE_STAGE, "TRIAGED")
