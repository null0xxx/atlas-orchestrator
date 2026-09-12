"""The ratchet must CATCH growth, not merely agree with today's tree.

A baseline that matches the current repository proves nothing -- the repository
matched its own prose before this existed too. The load-bearing tests here are the
ones that feed the checker a GROWN, SHRUNK and DRIFTED population and assert it
notices, plus the parser tests that pin the exact double-counting bug the first
version shipped.
"""
from __future__ import annotations

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import check_open_defects as od  # noqa: E402

_ROOT = Path(__file__).resolve().parents[1]

_A_DOC = """
## STATUS

| | Unit | State |
|---|---|---|
| ✅ | **A1** — first thing | **DONE** `abc1234` |
| ☐ | **A2** — second thing | ready |

---

## A1 — first thing
"""

_D_DOC = """
| ID | Location | Defect | Minimal fix |
|----|----------|--------|-------------|
| D1 | `scripts/x.py:1` | A defect | the fix |
| D2 | `scripts/y.py:2` | Another defect | another fix |

## Execution plan

| Step | Files touched | Fix | Regression test | Risk note |
|------|---------------|-----|-----------------|-----------|
| D1 | `scripts/x.py` | the same fix again | a test | a risk |
| D2 | `scripts/y.py` | again | a test | a risk |
"""


class TestParsingIsExact(unittest.TestCase):

    def test_a_series_reads_the_declared_ids_in_order(self):
        rows = od.parse_a_series(_A_DOC)
        self.assertEqual([r["id"] for r in rows], ["A1", "A2"])

    def test_a_second_table_keyed_by_the_same_ids_does_NOT_leak_in(self):
        """The exact bug the first version shipped: D items counted twice.

        That document carries a registry table AND an execution-plan table keyed
        by the same ids. Matching on row shape alone reported 23 items where 16
        exist. A ratchet that miscounts is decoration.
        """
        rows = od.parse_d_series(_D_DOC)
        self.assertEqual([r["id"] for r in rows], ["D1", "D2"])
        self.assertEqual(rows[0]["title"], "A defect")   # registry column, not the plan's

    def test_binding_is_to_the_header_so_a_renamed_header_yields_nothing(self):
        """Fail-loud: losing the header must under-count to ZERO, which `collect`
        turns into a hard error, rather than silently dropping a few rows."""
        self.assertEqual(od.parse_d_series(_D_DOC.replace("| ID |", "| Id# |")), [])


class TestTheRatchetNoticesChange(unittest.TestCase):

    def _lines(self, items, states=None):
        return od.render(items, states)

    def _item(self, i, title="t", src="s.md"):
        return {"id": i, "title": title, "source": src}

    def test_growth_is_visible(self):
        frozen = self._lines([self._item("A1")])
        live = self._lines([self._item("A1"), self._item("A2")])
        self.assertEqual([l for l in live if l not in frozen], [l for l in live if "A2" in l])

    def test_an_item_vanishing_is_visible(self):
        frozen = self._lines([self._item("A1"), self._item("A2")])
        live = self._lines([self._item("A1")])
        self.assertTrue([l for l in frozen if l not in live])

    def test_a_title_drifting_under_the_same_id_is_visible(self):
        """Identity is id + title: renaming an item silently is also drift."""
        frozen = self._lines([self._item("A1", title="old")])
        live = self._lines([self._item("A1", title="new")])
        self.assertTrue([l for l in live if l not in frozen])

    def test_closing_an_item_changes_its_line(self):
        """Fixing something must move the baseline, so the diff shows the count drop."""
        item = self._item("A1")
        before = self._lines([item])
        after = self._lines([item], {od.identity(item): "closed"})
        self.assertNotEqual(before, after)

    def test_a_bare_closed_is_refused(self):
        """The 6-lens challenge measured this: `sed s/open/closed/` over the frozen
        baseline printed "0 still open", exit 0, whole suite green. A terminal state
        one `sed` away is not a proof."""
        self.assertIsNotNone(od.verify_closure("closed", "A1"))

    def test_a_closure_sha_that_does_not_resolve_is_refused(self):
        self.assertIsNotNone(od.verify_closure("closed:deadbee", "A1"))

    def test_a_resolving_sha_whose_message_never_names_the_item_is_refused(self):
        """A receipt must say what it closed, or it is not a receipt."""
        import subprocess
        head = subprocess.run(["git", "-C", str(_ROOT), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        self.assertIsNotNone(od.verify_closure("closed:" + head[:12], "ZZ99"))

    def test_open_needs_no_receipt(self):
        self.assertIsNone(od.verify_closure("open", "A1"))

    def test_state_survives_regeneration_so_a_dated_doc_is_never_edited(self):
        """The dated plan owns identity; the baseline owns state. Both invariants hold:
        the historical record stays untouched and the ratchet still counts down."""
        item = self._item("A1")
        frozen = self._lines([item], {od.identity(item): "closed"})
        recovered = od.baseline_states(frozen)
        self.assertEqual(self._lines([item], recovered), frozen)

    def test_a_newly_declared_item_defaults_to_open(self):
        new = self._item("A9")
        self.assertIn("\topen\t", self._lines([new], {})[0])

    def test_render_is_stable_regardless_of_input_order(self):
        a, b = self._item("A1"), self._item("A2")
        self.assertEqual(od.render([a, b]), od.render([b, a]))


class TestTheLiveRepository(unittest.TestCase):

    def test_the_declared_population_matches_the_frozen_baseline(self):
        frozen_lines = [l for l in od.BASELINE.read_text(encoding="utf-8").splitlines()
                        if l.strip() and not l.startswith("#")]
        live = od.render(od.collect(_ROOT), od.baseline_states(frozen_lines))
        frozen = [l for l in od.BASELINE.read_text(encoding="utf-8").splitlines()
                  if l.strip() and not l.startswith("#")]
        self.assertEqual(
            sorted(live), sorted(frozen),
            "open-defect population drifted from .open-defects-baseline.txt — run "
            "ATLAS_OPEN_DEFECTS_UPDATE=1 python3 scripts/check_open_defects.py only "
            "if the change was intended",
        )

    def test_every_registry_still_parses_above_its_declared_minimum(self):
        """`collect` raises on shape drift; this makes that reachable in CI."""
        self.assertGreaterEqual(len(od.collect(_ROOT)), sum(m for _, m in od.REGISTRIES.values()))

    def test_ids_are_unique(self):
        ids = [i["id"] for i in od.collect(_ROOT)]
        self.assertEqual(len(ids), len(set(ids)), "duplicate ids mean a table is counted twice")


if __name__ == "__main__":
    unittest.main()
