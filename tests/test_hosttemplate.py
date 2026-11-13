"""Tests for scripts/hosttemplate.py -- the shared-source template seam (B8, #47).

The seam has two pure functions: ``render(template, host)`` selects one host's
text from a template, and ``merge(variants)`` builds the template from per-host
texts. The property that matters is the round trip: rendering a merged template
for each host returns that host's text byte for byte.
"""
from __future__ import annotations

import pathlib
import sys
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import hosttemplate  # noqa: E402

HOSTS = ("claude", "codex", "opencode")


def region(*alternatives: tuple[str, str]) -> str:
    out = []
    for hosts, text in alternatives:
        out.append("<!-- atlas-host: %s -->\n" % hosts)
        out.append(text)
    out.append("<!-- atlas-host-end -->\n")
    return "".join(out)


class TestRender(unittest.TestCase):
    def test_text_without_regions_is_returned_unchanged_for_every_host(self):
        text = "line one\n<!-- an ordinary comment -->\nline three"
        for host in HOSTS:
            self.assertEqual(hosttemplate.render(text, host, HOSTS), text)

    def test_a_region_selects_the_alternative_naming_the_host(self):
        tpl = "a\n" + region(("claude", "C\n"), ("codex opencode", "X\nY\n")) + "z\n"
        self.assertEqual(hosttemplate.render(tpl, "claude", HOSTS), "a\nC\nz\n")
        self.assertEqual(hosttemplate.render(tpl, "codex", HOSTS), "a\nX\nY\nz\n")
        self.assertEqual(hosttemplate.render(tpl, "opencode", HOSTS), "a\nX\nY\nz\n")

    def test_an_empty_alternative_drops_the_lines_for_that_host(self):
        tpl = "a\n" + region(("claude codex", "only\n"), ("opencode", "")) + "z\n"
        self.assertEqual(hosttemplate.render(tpl, "opencode", HOSTS), "a\nz\n")
        self.assertEqual(hosttemplate.render(tpl, "codex", HOSTS), "a\nonly\nz\n")

    def test_bytes_are_exact_including_a_missing_final_newline(self):
        tpl = region(("claude ; noeol", "c\n"), ("codex opencode", "o\n"))
        self.assertEqual(hosttemplate.render(tpl, "claude", HOSTS), "c")
        self.assertEqual(hosttemplate.render(tpl, "codex", HOSTS), "o\n")

    def test_a_noeol_alternative_without_a_line_is_refused(self):
        tpl = region(("claude ; noeol", ""), ("codex opencode", "o\n"))
        with self.assertRaises(hosttemplate.TemplateError):
            hosttemplate.render(tpl, "claude", HOSTS)

    def test_alternatives_may_be_empty_for_several_hosts(self):
        tpl = region(("claude", ""), ("codex", ""), ("opencode", "x\n"))
        self.assertEqual(hosttemplate.render(tpl, "claude", HOSTS), "")

    def test_an_unknown_host_is_refused(self):
        with self.assertRaises(hosttemplate.TemplateError):
            hosttemplate.render("a\n", "antigravity", HOSTS)

    def test_a_region_that_omits_a_host_is_refused(self):
        tpl = region(("claude", "c\n"), ("codex", "x\n"))
        with self.assertRaisesRegex(hosttemplate.TemplateError, "opencode"):
            hosttemplate.render(tpl, "claude", HOSTS)

    def test_a_region_naming_a_host_twice_is_refused(self):
        tpl = region(("claude codex", "c\n"), ("codex opencode", "x\n"))
        with self.assertRaisesRegex(hosttemplate.TemplateError, "codex"):
            hosttemplate.render(tpl, "opencode", HOSTS)

    def test_a_region_naming_an_undeclared_host_is_refused(self):
        tpl = region(("claude codex opencode kimi", "c\n"))
        with self.assertRaisesRegex(hosttemplate.TemplateError, "kimi"):
            hosttemplate.render(tpl, "claude", HOSTS)

    def test_an_unclosed_region_is_refused(self):
        tpl = "<!-- atlas-host: claude codex opencode -->\nc\n"
        with self.assertRaisesRegex(hosttemplate.TemplateError, "unclosed"):
            hosttemplate.render(tpl, "claude", HOSTS)

    def test_an_end_marker_outside_a_region_is_refused(self):
        with self.assertRaises(hosttemplate.TemplateError):
            hosttemplate.render("a\n<!-- atlas-host-end -->\n", "claude", HOSTS)

    def test_a_malformed_marker_is_refused_not_passed_through(self):
        for bad in ("<!-- atlas-host: -->\n", "<!-- atlas-host:claude-->\n",
                    "<!-- atlas-host claude -->\n", "  <!-- atlas-host: claude -->\n"):
            with self.subTest(bad=bad), self.assertRaises(hosttemplate.TemplateError):
                hosttemplate.render(bad + "x\n<!-- atlas-host-end -->\n", "claude", HOSTS)

    def test_errors_name_the_line(self):
        tpl = "a\nb\n<!-- atlas-host: claude -->\nc\n<!-- atlas-host-end -->\n"
        with self.assertRaisesRegex(hosttemplate.TemplateError, "line 3"):
            hosttemplate.render(tpl, "claude", HOSTS)


class TestMerge(unittest.TestCase):
    def assert_round_trip(self, variants: dict[str, str]) -> str:
        tpl = hosttemplate.merge(variants, HOSTS)
        for host, text in variants.items():
            self.assertEqual(hosttemplate.render(tpl, host, HOSTS), text, host)
        return tpl

    def test_identical_variants_merge_to_the_text_itself(self):
        text = "same\ntext\n"
        self.assertEqual(self.assert_round_trip(dict.fromkeys(HOSTS, text)), text)

    def test_differing_lines_become_one_region(self):
        tpl = self.assert_round_trip({"claude": "a\nC\nz\n", "codex": "a\nX\nz\n", "opencode": "a\nX\nz\n"})
        self.assertEqual(tpl.count("<!-- atlas-host-end -->"), 1)
        self.assertIn("<!-- atlas-host: codex opencode -->", tpl)

    def test_insertions_deletions_and_final_newlines_round_trip(self):
        self.assert_round_trip({"claude": "a\nb\nc\nd", "codex": "a\nnew\nb\nd\n", "opencode": "b\nc\n"})

    def test_empty_and_disjoint_variants_round_trip(self):
        self.assert_round_trip({"claude": "", "codex": "x\n", "opencode": "y\nz"})

    def test_merge_needs_exactly_the_declared_hosts(self):
        with self.assertRaises(hosttemplate.TemplateError):
            hosttemplate.merge({"claude": "a\n", "codex": "a\n"}, HOSTS)

    def test_a_variant_containing_marker_text_is_refused(self):
        bad = "x\n<!-- atlas-host-end -->\n"
        with self.assertRaises(hosttemplate.TemplateError):
            hosttemplate.merge({"claude": bad, "codex": "x\n", "opencode": "x\n"}, HOSTS)

    def test_merge_is_deterministic(self):
        v = {"claude": "a\n1\nb\n", "codex": "a\n2\nb\n", "opencode": "a\n3\nb\n"}
        self.assertEqual(hosttemplate.merge(v, HOSTS), hosttemplate.merge(dict(reversed(v.items())), HOSTS))


if __name__ == "__main__":
    unittest.main()
