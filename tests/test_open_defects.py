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

    def test_a_series_reads_state_and_marks_done_items_closed(self):
        rows = od.parse_a_series(_A_DOC)
        self.assertEqual([r["id"] for r in rows], ["A1", "A2"])
        self.assertFalse(rows[0]["open"])
        self.assertTrue(rows[1]["open"])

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

    def _lines(self, items):
        return od.render(items)

    def _item(self, i, title="t", open_=True, src="s.md"):
        return {"id": i, "title": title, "open": open_, "source": src}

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
        before = self._lines([self._item("A1", open_=True)])
        after = self._lines([self._item("A1", open_=False)])
        self.assertNotEqual(before, after)

    def test_render_is_stable_regardless_of_input_order(self):
        a, b = self._item("A1"), self._item("A2")
        self.assertEqual(od.render([a, b]), od.render([b, a]))


class TestTheLiveRepository(unittest.TestCase):

    def test_the_declared_population_matches_the_frozen_baseline(self):
        live = od.render(od.collect(_ROOT))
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
