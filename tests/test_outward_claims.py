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
# THE NUMBER IS MEASURED HERE, NEVER RETYPED. Since B9 (#48) removed the vendored
# catalogue, Atlas publishes exactly its first-party skills (`atlas`, `atlas-weave`,
# `atlas-resume`) on every host, so the one true count is the number of skill
# directories on disk -- and every host's shipped skill tree must agree with it.
# A stale "116 skills" / "114 vendored skills" anywhere live is now a false claim.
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

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10}

#: Host skill trees, each of which must hold exactly the measured skills.
_HOST_SKILL_ROOTS = ("runtimes/codex/skill", "runtimes/opencode/skill",
                     "runtimes/antigravity/skill", "dist/antigravity/skills")


def _skill_names(rel: str) -> set[str]:
    return {p.name for p in (_ROOT / rel).iterdir() if (p / "SKILL.md").is_file()}


def _measured_total() -> int:
    return len(_skill_names("skills"))


#: The day B9 (#48) removed the vendored catalogue. Dated design records before it
#: describe that catalogue and are history; later records are judged like live docs.
_B9_DAY = "2026-11-10"
_RECORD_RE = re.compile(r"docs/superpowers/(?:plans|specs)/(\d{4}-\d{2}-\d{2})-[^/]+$")


def _pre_b9_record(rel: str) -> bool:
    match = _RECORD_RE.fullmatch(rel)
    return bool(match) and match.group(1) < _B9_DAY


def _live_files() -> list[pathlib.Path]:
    """Tracked files that speak for the project NOW.

    `tests/` is excluded on purpose: a test docstring legitimately quotes arbitrary
    numbers as examples of what a gate ignores, and pinning those would be fighting
    the wrong thing. The historical corpus is excluded by the same rule
    `check-cc-migration` uses, so the two gates cannot disagree about what "live"
    means. Dated design records under `docs/superpowers/` written BEFORE B9 removed
    the catalogue are history (B9: a gate is scoped rather than history rewritten);
    a record dated on or after that day is live and stays in scope. The pinned
    upstream references are third-party text. Host evidence records
    (`references/host-evidence/`) are MEASUREMENTS of real host inventories,
    including old installs (e.g. a v4.10.0 home listing 161 skills); they report
    what a host showed, never what Atlas claims, and the A11 gate judges them.
    """
    out = subprocess.run(["git", "ls-files"], cwd=str(_ROOT),
                         capture_output=True, text=True, check=True).stdout.split()
    keep = []
    for rel in out:
        if (is_historical(rel) or _pre_b9_record(rel)
                or rel.startswith(("tests/", "references/upstream-skills/",
                                   "references/host-evidence/"))):
            continue
        path = _ROOT / rel
        if path.is_file() and path.suffix in (".md", ".json", ".py", ".sh", ".txt"):
            keep.append(path)
    return keep


class TestHistoryScope(unittest.TestCase):
    """Only design records dated before B9 are out of scope; nothing else under docs/superpowers."""

    def test_a_record_dated_before_b9_is_history(self):
        self.assertTrue(_pre_b9_record("docs/superpowers/plans/2026-09-16-atlas116-catalogue-support.md"))

    def test_a_record_dated_on_or_after_b9_is_live(self):
        for rel in ("docs/superpowers/plans/2026-11-10-next.md", "docs/superpowers/specs/2027-01-01-x.md"):
            with self.subTest(rel=rel):
                self.assertFalse(_pre_b9_record(rel))

    def test_only_the_host_evidence_records_are_measurement_scope(self):
        live = {str(p.relative_to(_ROOT)) for p in _live_files()}
        self.assertFalse(any(r.startswith("references/host-evidence/") for r in live))
        self.assertIn("references/release-host-evidence.md", live)

    def test_an_undated_or_other_file_is_live(self):
        for rel in ("docs/superpowers/README.md", "docs/superpowers/plans/notes.md",
                    "docs/overview.md", "docs/superpowers/plans/2026-09-16-x/inner.md"):
            with self.subTest(rel=rel):
                self.assertFalse(_pre_b9_record(rel))


class TestTheSkillCountIsOneNumber(unittest.TestCase):
    """Killed by: restoring any `116 skills` (or `three skills` gone stale) claim to a live file."""

    #: Requires the plural noun, so `13 SKILL heredocs` and `SKILL.md` are not counts.
    COUNT_RE = re.compile(r"\b(\d{1,4}|%s)\s+(?:official\s+|vendored\s+|ready-to-use\s+|"
                          r"first-party\s+|Atlas\s+|native\s+)*skills\b" % "|".join(_WORDS),
                          re.IGNORECASE)

    def test_no_live_file_states_a_skill_count_other_than_the_measured_one(self):
        total = _measured_total()
        self.assertEqual(total, 3, "the first-party skill set changed: update the claims")
        offenders, seen = [], 0
        for path in _live_files():
            text = path.read_text(encoding="utf-8", errors="replace")
            for m in self.COUNT_RE.finditer(text):
                seen += 1
                token = m.group(1).lower()
                value = _WORDS[token] if token in _WORDS else int(token)
                if value != total:
                    offenders.append("%s:%d: %r"
                                     % (path.relative_to(_ROOT),
                                        text[:m.start()].count("\n") + 1,
                                        m.group(0)))
        self.assertGreater(seen, 0, "no skill-count claim found anywhere -- the "
                                    "scan lost its anchor and this test is vacuous")
        self.assertEqual(offenders, [], "skill count(s) other than the measured %d:\n  %s"
                         % (total, "\n  ".join(offenders)))

    def test_every_host_ships_the_same_skills_as_the_plugin_root(self):
        names = _skill_names("skills")
        self.assertEqual(names, {"atlas", "atlas-weave", "atlas-resume"})
        for rel in _HOST_SKILL_ROOTS:
            with self.subTest(root=rel):
                self.assertEqual(_skill_names(rel), names)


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
