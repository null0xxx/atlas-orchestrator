"""The rename gate must CATCH the defect that actually shipped, not just pass today.

A gate that is green on the current tree proves nothing -- the tree was green
while thirteen live files still said `kimi-atlas` and `hooks/session-resume.sh`
pointed users at a slash command that could not resolve. So the load-bearing
tests here are the NEGATIVE ones: they replay the real v2.0.0 misses and assert
this gate would have blocked them.
"""
from __future__ import annotations

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import check_rename_residue as rr  # noqa: E402


class TestItCatchesTheDefectsThatActuallyShipped(unittest.TestCase):

    def test_it_blocks_the_broken_slash_command_from_session_resume(self):
        """The one miss that was FUNCTIONAL, not cosmetic."""
        text = ('    "Invoke the atlas-resume skill (/kimi-atlas:atlas-resume) now to "\n')
        found = rr.scan_text("hooks/session-resume.sh", text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["kind"], "dead-slash-command")

    def test_it_blocks_the_make_help_banner(self):
        found = rr.scan_text("Makefile", 'print "kimi-atlas targets:"\n')
        self.assertEqual(len(found), 1)

    def test_it_blocks_a_hook_comment(self):
        found = rr.scan_text("hooks/telemetry.sh", "# telemetry.sh - kimi-atlas hook\n")
        self.assertEqual(len(found), 1)

    def test_it_blocks_stale_prose_in_a_test_docstring(self):
        """The subtlest class: current behaviour described under the old name."""
        found = rr.scan_text("tests/test_predcov.py",
                             "Inside a kimi-atlas plugin session hooks/init-env.sh\n")
        self.assertEqual(len(found), 1)

    def test_it_blocks_the_license_holder_line(self):
        found = rr.scan_text("LICENSE", "Copyright (c) 2026 kimi-atlas (null0xxx)\n")
        self.assertEqual(len(found), 1)


class TestHistoricalRecordIsExemptByRule(unittest.TestCase):

    def test_a_dated_plan_is_exempt(self):
        self.assertTrue(rr.is_exempt_file(
            "docs/superpowers/plans/2026-08-20-kimi-to-claude-code-migration-blueprint.md"))

    def test_an_UNDATED_doc_under_the_same_tree_is_NOT_exempt(self):
        """Exemption is by rule, so a new undated doc cannot inherit it."""
        self.assertFalse(rr.is_exempt_file("docs/superpowers/plans/new-thing.md"))

    def test_a_dated_validation_reference_is_exempt(self):
        self.assertTrue(rr.is_exempt_file(
            "references/stage4-dispatch-enforcement-live-validation.md"))

    def test_corpus_fixtures_and_probes_are_exempt(self):
        self.assertTrue(rr.is_exempt_file("tests/corpus/manifest.json"))
        self.assertTrue(rr.is_exempt_file("probe/probe_sessionstart.sh"))

    def test_an_ordinary_live_file_is_never_exempt(self):
        for rel in ("hooks/init-env.sh", "Makefile", "LICENSE", "agents/elite-coder.md",
                    "references/orchestration.md", "tests/test_predcov.py"):
            self.assertFalse(rr.is_exempt_file(rel), rel)


class TestTheLineLevelAdmission(unittest.TestCase):

    def test_a_line_that_says_former_name_is_allowed(self):
        text = "under the plugin's former name the marketplace read null0xxx/kimi-atlas\n"
        self.assertEqual(rr.scan_text("README.md", text), [])

    def test_an_explicit_marker_on_the_same_line_is_allowed(self):
        text = 'x = "kimi-atlas:elite-coder"  # RENAME-RESIDUE-OK: fixture\n'
        self.assertEqual(rr.scan_text("tests/test_x.py", text), [])

    def test_a_marker_on_the_comment_line_directly_above_is_allowed(self):
        text = "# RENAME-RESIDUE-OK: fixture\nx = 'kimi-atlas:elite-coder'\n"
        self.assertEqual(rr.scan_text("tests/test_x.py", text), [])

    def test_a_marker_TWO_lines_above_does_NOT_carry(self):
        """It exempts exactly one following line -- never a block."""
        text = "# RENAME-RESIDUE-OK: fixture\n# something else\nx = 'kimi-atlas'\n"
        self.assertEqual(len(rr.scan_text("tests/test_x.py", text)), 1)

    def test_a_non_comment_line_above_does_not_carry_the_marker(self):
        """Otherwise any string mentioning the marker would silently exempt the next line."""
        text = "msg = 'RENAME-RESIDUE-OK'\nx = 'kimi-atlas'\n"
        self.assertEqual(len(rr.scan_text("tests/test_x.py", text)), 1)


class TestTheLiveTreeIsClean(unittest.TestCase):

    def test_the_repository_itself_has_no_rename_residue(self):
        findings = rr.scan_tree(Path(__file__).resolve().parents[1])
        self.assertEqual(
            findings, [],
            "live rename residue:\n" + "\n".join(
                "  %s:%d %s" % (f["path"], f["line"], f["text"]) for f in findings),
        )


if __name__ == "__main__":
    unittest.main()


class TestTheSelfExemptionCannotRot(unittest.TestCase):
    """A self-exemption whose target is gone protects nothing while looking deliberate.

    This exemption was not foreseen -- it was extracted from a live failure. The
    gate scans `git ls-files`; its own two files were UNTRACKED when `make ci`
    ran, so it could not see them, `ci` went green, they were committed, and the
    next run failed on the checker's own source. A green gate proved nothing
    because its subject was not yet in scope.
    """

    def test_every_self_exempt_path_actually_exists(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(rr.stale_self_exemptions(root), [])

    def test_the_self_exemption_is_narrow(self):
        """Two files, named. It must never grow into a general escape hatch."""
        self.assertEqual(
            rr.SELF_EXEMPT,
            frozenset({"scripts/check_rename_residue.py", "tests/test_rename_residue.py"}),
        )

    def test_the_checkers_own_source_is_exempt_but_a_sibling_script_is_not(self):
        self.assertTrue(rr.is_exempt_file("scripts/check_rename_residue.py"))
        self.assertFalse(rr.is_exempt_file("scripts/check_cc_migration_residue.py"))
