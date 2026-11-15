"""VERIFIED wiring: astlens defects must fold into the deterministic floor and gate.

Tests the *contract* the SKILL's VERIFIED prose encodes — an astlens blocking
DOES-IT-RUN defect, merged as a script defect, drives verdict.gate to UNVERIFIED —
plus a prose pin that the SKILL floor and det_evidence actually name astlens.
"""
import pathlib
import unittest

from scripts import astlens, quality, verdict

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_SKILL = _ROOT / "skills" / "atlas" / "SKILL.md"


def _green_runcheck():
    return {"ok": True, "returncode": 0, "test_count": 3, "new_tests_collected": True}


def _gate_results(rc, script_defects):
    return {"runcheck": rc, "schema_errors": [], "lint_defects": [],
            "reqcoverage_defects": [], "pathcheck_defects": [], "docs_clean": True}


class TestAstlensGateWiring(unittest.TestCase):
    def test_syntax_error_forces_unverified(self):
        defects = astlens.lint({"broken.py": "def f(:\n"})
        self.assertTrue(defects)
        merged = verdict.merge([], defects)
        self.assertEqual(quality.enforce_critic_schema(merged), [])  # canonical shape
        rc = _green_runcheck()
        self.assertEqual(verdict.gate(merged, _gate_results(rc, defects)), "UNVERIFIED")

    def test_clean_change_stays_ok(self):
        defects = astlens.lint({"ok.py": "import os\nprint(os.getcwd())\n"})
        self.assertEqual(defects, [])
        merged = verdict.merge([], defects)
        rc = _green_runcheck()
        self.assertEqual(verdict.gate(merged, _gate_results(rc, defects)), "OK")


class TestSkillProsePin(unittest.TestCase):
    def test_verified_floor_names_astlens(self):
        from tests.test_atlasrun import step_commands, step_source
        text = _SKILL.read_text(encoding="utf-8")
        self.assertIn("astlens", text)
        # #60: the evidence key is written by the `det-lenses` step the SKILL runs
        self.assertIn("det-lenses", [s for s, _line in step_commands(text)])
        self.assertIn('"astlens_defects": astlens_defects', step_source("det-lenses"))
        # VP-4 (A7): this was `assertNotIn("astlens.*type-check", text)` — a REGEX
        # handed to a LITERAL substring check, so only the 19-character string
        # `astlens.*type-check` could ever fail it. It pinned nothing: rewriting the
        # SKILL to call astlens a type-check passed green. A negative assertion over
        # an open set cannot work here; anchor the POSITIVE phrasing instead, which
        # occurs exactly once.
        anchor = "`astlens.lint` Python syntax/parse floor"
        self.assertEqual(
            text.count(anchor), 1,
            "the SKILL must present astlens as a syntax/parse floor, in exactly one "
            "place, so this anchor stays load-bearing. Killed by: syntax/parse -> "
            "type-check, which the old assertNotIn allowed.",
        )


if __name__ == "__main__":
    unittest.main()
