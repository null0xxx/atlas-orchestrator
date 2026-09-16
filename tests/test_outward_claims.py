# tests/test_outward_claims.py — the project may not contradict itself about itself.
#
# Two numbers and one URL, each asserted in several places, each of which drifted.
#
# THE SKILL COUNT, measured on 2026-09-12 against a live payload of 114:
#   * the GitHub About said 115 (outside the tree — no gate can see it, and none did)
#   * README.md said 114 in its badge and its opening line, and 115 nine lines later
#   * references/system-graph.json said 115 skills / 712 files
#   * references/system-map.md said 114, then 115 twice, then "118 dirs" in a sentence
#     whose own parenthetical sums to 117 — three errors in one line
#
# Nothing was lying. Each number was true when written, and the payload lost a skill
# (`email-to-calendar`, removed as OpenClaw-specific). What was missing is the rule
# that a count stated in one place must equal the count stated in another, and that
# both must equal what is on disk.
#
# BOTH NUMBERS ARE MEASURED HERE, NEVER RETYPED. A pin that hard-codes 114 is a
# second place to forget; when the vendored set changes this module follows it.
import json
import pathlib
import re
import subprocess
import sys
import unittest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
from scripts.check_cc_migration_residue import is_historical  # noqa: E402

#: The one homepage, as the plugin manifest states it. Every other statement of it
#: must agree, and the manifest is the source because that is the copy Claude Code
#: actually reads.
_MANIFEST = json.loads((_ROOT / ".claude-plugin" / "plugin.json").read_text())
HOMEPAGE = _MANIFEST["homepage"]


def _vendored_and_total() -> tuple[int, int]:
    manifest = json.loads((_ROOT / "references" / "skills-manifest.json").read_text())
    vendored = len(manifest["skills"])
    total = len([p for p in (_ROOT / "skills").iterdir() if p.is_dir()])
    return vendored, total


_SOURCE_MEMBERS = {item["path"] for package in
                   json.loads((_ROOT / "references/skills-manifest.json").read_text())["skills"]
                   for item in package["files"]}


def _generated_catalogue_member(rel: str) -> bool:
    # Scope exemption to exact manifest-owned payloads, not whole runtimes/.
    # Their adapted bytes/modes are independently checked against a fresh build.
    for host in ("codex", "opencode"):
        prefix = "runtimes/%s/catalogue/" % host
        if rel.startswith(prefix):
            return "skills/" + rel[len(prefix):] in _SOURCE_MEMBERS
    return False


def _live_files() -> list[pathlib.Path]:
    """Tracked files that speak for the project NOW.

    `tests/` is excluded on purpose: a test docstring legitimately quotes arbitrary
    numbers as examples of what a gate ignores, and pinning those would be fighting
    the wrong thing. The historical corpus is excluded by the same rule
    `check-cc-migration` uses, so the two gates cannot disagree about what "live"
    means.
    """
    out = subprocess.run(["git", "ls-files"], cwd=str(_ROOT),
                         capture_output=True, text=True, check=True).stdout.split()
    keep = []
    for rel in out:
        if (is_historical(rel) or rel.startswith(("tests/", "skills/", "Skills/"))
                or _generated_catalogue_member(rel)):
            continue
        path = _ROOT / rel
        if path.is_file() and path.suffix in (".md", ".json", ".py", ".sh", ".txt"):
            keep.append(path)
    return keep


class TestGeneratedCatalogueScope(unittest.TestCase):
    def test_only_manifest_owned_payloads_are_exempt(self):
        self.assertTrue(_generated_catalogue_member("runtimes/codex/catalogue/equity-research/SKILL-tearsheet.md"))
        self.assertFalse(_generated_catalogue_member("runtimes/codex/README.md"))
        self.assertFalse(_generated_catalogue_member("runtimes/codex/catalogue/unowned/README.md"))

    def test_generated_payloads_match_deterministic_build(self):
        import tempfile
        from scripts import catalogue
        with tempfile.TemporaryDirectory() as work:
            for host in ("codex", "opencode"):
                expected = pathlib.Path(work) / host
                catalogue.build(host, expected)
                actual = _ROOT / "runtimes" / host / "catalogue"
                expected_files = {p.relative_to(expected) for p in expected.rglob("*") if p.is_file()}
                actual_files = {p.relative_to(actual) for p in actual.rglob("*") if p.is_file()}
                self.assertEqual(actual_files, expected_files, "generated catalogue member drift")
                self.assertFalse(any(p.is_symlink() for p in actual.rglob("*")), "generated catalogue contains symlinks")
                for relative in expected_files:
                    self.assertEqual((actual / relative).read_bytes(), (expected / relative).read_bytes(), str(relative))
                    self.assertEqual((actual / relative).stat().st_mode, (expected / relative).stat().st_mode, str(relative))


class TestTheSkillCountIsOneNumber(unittest.TestCase):
    """Killed by: restoring any `115 skills` claim to a live file."""

    #: Requires the plural noun, so `13 SKILL heredocs` and `SKILL.md` are not counts.
    COUNT_RE = re.compile(r"\b(\d{2,4})\s+(?:official\s+|vendored\s+|ready-to-use\s+)*skills\b")

    def test_no_live_file_states_a_skill_count_that_is_neither_measured_value(self):
        vendored, total = _vendored_and_total()
        self.assertGreater(vendored, 0, "measured zero vendored skills — the "
                                        "measurement broke, and every assertion "
                                        "below would then accept anything")
        offenders, seen = [], 0
        for path in _live_files():
            text = path.read_text(encoding="utf-8", errors="replace")
            for m in self.COUNT_RE.finditer(text):
                seen += 1
                value = int(m.group(1))
                if value not in (vendored, total):
                    offenders.append("%s:%d: %r"
                                     % (path.relative_to(_ROOT),
                                        text[:m.start()].count("\n") + 1,
                                        m.group(0)))
        self.assertGreater(seen, 0, "no skill-count claim found anywhere — the "
                                    "scan lost its anchor and this test is vacuous")
        self.assertEqual(
            offenders, [],
            "skill count(s) matching neither the measured vendored total (%d) nor "
            "the on-disk directory total (%d):\n  %s"
            % (vendored, total, "\n  ".join(offenders)))

    def test_the_two_measurements_agree_with_the_registry(self):
        """The manifest, the registry and the directory are three independent
        records of the same payload. If they disagree, the number above is not a
        fact about anything."""
        vendored, total = _vendored_and_total()
        registry = json.loads((_ROOT / "references" / "skill-registry.json").read_text())
        self.assertEqual(len(registry["skills"]), vendored,
                         "registry and manifest disagree on the vendored count")
        first_party = len([p for p in (_ROOT / "skills").iterdir()
                           if p.is_dir() and p.name.startswith("atlas")])
        self.assertEqual(vendored + first_party, total,
                         "vendored + first-party does not equal the directory count")


class TestTheHomepageIsOneURL(unittest.TestCase):
    """The site is outward-facing state, stated in four places. Killed by: changing
    it in one of them."""

    def test_the_manifest_states_a_plausible_https_homepage(self):
        self.assertTrue(HOMEPAGE.startswith("https://"),
                        "the homepage must be https — it is handed to users")
        self.assertNotIn(" ", HOMEPAGE)

    def test_the_marketplace_entry_states_the_same_homepage(self):
        market = json.loads(
            (_ROOT / ".claude-plugin" / "marketplace.json").read_text())
        entry = market["plugins"][0]
        self.assertEqual(entry.get("homepage"), HOMEPAGE,
                         "marketplace.json and plugin.json disagree about the "
                         "homepage; a user can be served either")

    def test_the_reader_facing_pages_link_it(self):
        host = HOMEPAGE.split("//", 1)[1].rstrip("/")
        for rel in ("README.md", "docs/overview.md"):
            with self.subTest(page=rel):
                self.assertIn(host, (_ROOT / rel).read_text(encoding="utf-8"),
                              "%s does not link the project homepage" % rel)

    def test_no_live_file_names_a_different_host_for_this_project(self):
        """A second domain would be a second answer to "where is this project?"."""
        host = HOMEPAGE.split("//", 1)[1].rstrip("/")
        stem = host.split(".")[0]
        rogue = re.compile(r"https?://([A-Za-z0-9.-]*%s[A-Za-z0-9.-]*)" % re.escape(stem))
        offenders = []
        for path in _live_files():
            text = path.read_text(encoding="utf-8", errors="replace")
            for m in rogue.finditer(text):
                if m.group(1).rstrip("/") != host:
                    offenders.append("%s: %s" % (path.relative_to(_ROOT), m.group(0)))
        self.assertEqual(offenders, [], "a different host is named for this "
                                        "project:\n  " + "\n  ".join(offenders))


if __name__ == "__main__":
    unittest.main()
