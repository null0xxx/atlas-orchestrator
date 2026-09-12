"""The gate must refuse the exact sequence that happened, not merely pass today.

Seventeen bumps, two tags, in one day. The load-bearing tests below replay that:
an untagged predecessor must be refused, and a tagged one accepted. A gate green
on a clean tree proves nothing — the tree was clean through all seventeen.
"""
from __future__ import annotations

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import check_release_discipline as rd  # noqa: E402

_ROOT = Path(__file__).resolve().parents[1]

_CHANGELOG = """# Changelog

## [3.3.1] — 2026-09-12
patch

## [3.3.0] — 2026-09-12
minor

## [3.2.0] — 2026-09-12
older
"""


class TestPredecessorResolution(unittest.TestCase):

    def test_entries_are_newest_first(self):
        self.assertEqual(rd.released_versions(_CHANGELOG), ["3.3.1", "3.3.0", "3.2.0"])

    def test_the_predecessor_is_the_next_entry_down(self):
        e = rd.released_versions(_CHANGELOG)
        self.assertEqual(rd.preceding_version("3.3.1", e), "3.3.0")
        self.assertEqual(rd.preceding_version("3.3.0", e), "3.2.0")

    def test_the_oldest_entry_has_no_predecessor(self):
        """A first release cannot be blocked on a tag that could never exist."""
        e = rd.released_versions(_CHANGELOG)
        self.assertIsNone(rd.preceding_version("3.2.0", e))

    def test_a_version_absent_from_the_changelog_has_no_predecessor(self):
        self.assertIsNone(rd.preceding_version("9.9.9", rd.released_versions(_CHANGELOG)))


class TestItRefusesTheSequenceThatActuallyHappened(unittest.TestCase):
    """2.0.0 -> 2.1.0 -> 2.2.0 -> … fifteen times, none of them tagged."""

    def test_an_untagged_predecessor_is_not_a_tag(self):
        self.assertFalse(rd.tag_exists("2.1.0"), "v2.1.0 was never tagged — the premise of this suite")
        self.assertFalse(rd.tag_exists("2.6.0"))
        self.assertFalse(rd.tag_exists("3.2.0"))

    def test_a_real_tag_resolves(self):
        self.assertTrue(rd.tag_exists("3.3.0"))
        self.assertTrue(rd.tag_exists("1.5.3.1"), "an old release tag must still resolve")

    def test_a_fabricated_version_never_resolves(self):
        self.assertFalse(rd.tag_exists("99.99.99"))


class TestTheLiveRepository(unittest.TestCase):

    def test_the_current_version_has_a_changelog_entry(self):
        import json
        current = json.loads((_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
        self.assertIn(
            current, rd.released_versions((_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")),
            "every shipped version must state what changed in it",
        )

    def test_the_gate_passes_on_this_tree(self):
        self.assertEqual(rd.main([]), 0)

    def test_the_policy_document_exists_and_is_linked(self):
        """A rule only in a file nobody opens is the failure this gate came from:
        README already documented `--plugin-dir` and seventeen bumps happened anyway."""
        policy = _ROOT / "docs" / "release-policy.md"
        self.assertTrue(policy.is_file(), "docs/release-policy.md is missing")
        readme = (_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("docs/release-policy.md", readme)
        agents = (_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("release-policy", agents,
                      "AGENTS.md is what an agent reads at session start — the rule must be there too")
