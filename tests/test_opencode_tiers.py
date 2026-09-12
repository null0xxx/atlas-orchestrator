"""The opencode tier selector's decisions are pure, so they are pinned here.

The point of `scripts/opencode_tiers.py` is that the operator no longer guesses
which of ~150 models can hold an atlas role. That only holds if the *eligibility*
half is a genuine correctness gate rather than a preference -- so the tests below
pin the gate (toolcall / status / context / output) separately from the ranking,
and pin that cost never influences the high-judgment tier.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import opencode_tiers as ot  # noqa: E402


def model(pid="p", mid="m", toolcall=True, reasoning=False, interleaved=False,
          context=200_000, output=32_000, cost_in=0.0, cost_out=0.0, status="active"):
    return {
        "id": mid, "providerID": pid, "status": status,
        "capabilities": {"toolcall": toolcall, "reasoning": reasoning,
                         "interleaved": interleaved},
        "limit": {"context": context, "output": output},
        "cost": {"input": cost_in, "output": cost_out},
    }


class TestEligibilityIsACorrectnessGate(unittest.TestCase):

    def test_a_model_without_toolcall_is_never_eligible(self):
        """It cannot read, run, or return structured output -- it cannot do the job."""
        self.assertEqual(ot.eligible([model(toolcall=False)]), [])

    def test_an_inactive_model_is_never_eligible(self):
        self.assertEqual(ot.eligible([model(status="deprecated")]), [])

    def test_a_context_below_the_floor_is_never_eligible(self):
        self.assertEqual(ot.eligible([model(context=ot.MIN_CONTEXT - 1)]), [])

    def test_an_output_cap_below_the_floor_is_never_eligible(self):
        """A tiny output cap truncates a diff, so the coder silently ships less."""
        self.assertEqual(ot.eligible([model(output=ot.MIN_OUTPUT - 1)]), [])

    def test_a_capable_active_roomy_model_is_eligible(self):
        self.assertEqual(len(ot.eligible([model()])), 1)


class TestStrongRanking(unittest.TestCase):

    def test_reasoning_outranks_a_bigger_context(self):
        big = model(mid="big", reasoning=False, context=1_000_000)
        think = model(mid="think", reasoning=True, context=200_000)
        self.assertEqual(ot.rank_strong([big, think])[0]["id"], "think")

    def test_interleaved_breaks_a_reasoning_tie(self):
        plain = model(mid="plain", reasoning=True, interleaved=False)
        inter = model(mid="inter", reasoning=True, interleaved=True)
        self.assertEqual(ot.rank_strong([plain, inter])[0]["id"], "inter")

    def test_cost_never_influences_the_strong_tier(self):
        """Picking a cheaper judgment model is the exact inversion this policy fixes."""
        pricey = model(mid="pricey", reasoning=True, cost_in=99.0, cost_out=99.0)
        cheap = model(mid="cheap", reasoning=True, cost_in=0.0, cost_out=0.0,
                      context=100_000)
        # pricey has the larger context, so it must win despite costing more.
        self.assertEqual(ot.rank_strong([cheap, pricey])[0]["id"], "pricey")

    def test_the_order_is_total_so_ties_do_not_depend_on_input_order(self):
        a, b = model(pid="z", mid="m"), model(pid="a", mid="m")
        self.assertEqual([m["providerID"] for m in ot.rank_strong([a, b])],
                         [m["providerID"] for m in ot.rank_strong([b, a])])


class TestFastRanking(unittest.TestCase):

    def test_the_cheapest_eligible_model_wins(self):
        cheap = model(mid="cheap", cost_in=0.1, cost_out=0.1)
        dear = model(mid="dear", cost_in=5.0, cost_out=5.0)
        self.assertEqual(ot.rank_fast([dear, cheap])[0]["id"], "cheap")

    def test_an_ineligible_model_is_not_rescued_by_being_free(self):
        free_but_useless = model(mid="free", toolcall=False, cost_in=0.0)
        usable = model(mid="usable", cost_in=9.0)
        self.assertEqual([m["id"] for m in ot.rank_fast([free_but_useless, usable])],
                         ["usable"])


class TestAssign(unittest.TestCase):

    def test_every_role_in_the_policy_gets_a_model(self):
        tiers, _ = ot.assign([model(mid="a", reasoning=True),
                              model(mid="b", cost_in=0.0, cost_out=0.0)])
        for role in ot.STRONG_ROLES + ot.FAST_ROLES:
            self.assertIn(role, tiers)

    def test_the_write_capable_role_gets_the_strong_pick(self):
        tiers, report = ot.assign([model(mid="strong", reasoning=True, cost_in=9.0),
                                   model(mid="cheap", cost_in=0.0)])
        self.assertEqual(tiers["elite-coder"], report["strong_pick"])
        self.assertEqual(tiers["planner"], report["strong_pick"])

    def test_the_mechanical_role_gets_a_different_cheaper_pick(self):
        tiers, report = ot.assign([model(mid="strong", reasoning=True, cost_in=9.0),
                                   model(mid="cheap", cost_in=0.0)])
        self.assertEqual(tiers["context-scout"], report["fast_pick"])
        self.assertNotEqual(report["fast_pick"], report["strong_pick"])
        self.assertFalse(report["degraded"])

    def test_one_eligible_model_degrades_LOUDLY_not_silently(self):
        """A collapsed tier must be visible, or the operator cannot tell it collapsed."""
        tiers, report = ot.assign([model(mid="only", reasoning=True)])
        self.assertTrue(report["degraded"])
        self.assertEqual(set(tiers.values()), {report["strong_pick"]})

    def test_no_eligible_model_returns_no_tiers_rather_than_a_bad_one(self):
        tiers, report = ot.assign([model(toolcall=False), model(context=1)])
        self.assertEqual(tiers, {})
        self.assertEqual(report["eligible_count"], 0)
        self.assertEqual(report["rejected_count"], 2)


class TestParseAndApply(unittest.TestCase):

    def test_parse_survives_the_bare_id_lines_between_objects(self):
        raw = 'p/one\n{"id":"one","providerID":"p"}\np/two\n{"id":"two","providerID":"p"}\n'
        self.assertEqual([m["id"] for m in ot.parse_models_verbose(raw)], ["one", "two"])

    def test_parse_ignores_non_model_json(self):
        raw = '{"unrelated": 1}\n{"id":"real","providerID":"p"}'
        self.assertEqual([m["id"] for m in ot.parse_models_verbose(raw)], ["real"])

    def test_apply_preserves_unrelated_config_and_other_agents(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump({"$schema": "x", "mcp": {"keep": True},
                       "agent": {"someone-else": {"model": "untouched"}}}, fh)
            path = fh.name
        ot.apply_to_config(path, {"elite-coder": "p/strong"})
        cfg = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(cfg["$schema"], "x")
        self.assertEqual(cfg["mcp"], {"keep": True})
        self.assertEqual(cfg["agent"]["someone-else"]["model"], "untouched")
        self.assertEqual(cfg["agent"]["elite-coder"]["model"], "p/strong")


if __name__ == "__main__":
    unittest.main()


class TestFastTierDoesNotTrustCostAlone(unittest.TestCase):
    """Regression: cost==0 means BOTH 'free' and 'not reported'.

    Measured on a live install: 79 of 110 eligible models reported cost 0, so a
    cost-first sort fell through to the alphabetical tie-break and handed the
    MECHANICAL role a premium reasoning model. `capabilities.reasoning` is
    populated for every model, so it carries the decision instead.
    """

    def test_a_non_reasoning_model_beats_a_reasoning_one_when_both_report_zero_cost(self):
        premium = model(pid="a", mid="premium", reasoning=True, cost_in=0.0, cost_out=0.0)
        plain = model(pid="z", mid="plain", reasoning=False, cost_in=0.0, cost_out=0.0)
        # `premium` sorts first alphabetically -- only the reasoning term can beat it.
        self.assertEqual(ot.rank_fast([premium, plain])[0]["id"], "plain")

    def test_cost_still_decides_between_two_non_reasoning_models(self):
        cheap = model(mid="cheap", reasoning=False, cost_in=0.0, cost_out=0.0)
        dear = model(mid="dear", reasoning=False, cost_in=3.0, cost_out=3.0)
        self.assertEqual(ot.rank_fast([dear, cheap])[0]["id"], "cheap")

    def test_the_scout_does_not_get_a_reasoning_model_when_a_plain_one_exists(self):
        tiers, _ = ot.assign([model(pid="a", mid="think", reasoning=True),
                              model(pid="z", mid="plain", reasoning=False)])
        self.assertEqual(tiers["context-scout"], "z/plain")
        self.assertEqual(tiers["elite-coder"], "a/think")
