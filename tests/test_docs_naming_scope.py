# tests/test_docs_naming_scope.py — R1: a naming convention may only block the
# repository that declares it.
#
# THE DEFECT, measured before the fix. `SKILL.md` ran this project's own
# `check_artifact_naming` over every `.md` the coder touched IN THE TARGET REPO,
# and one finding set `docs_clean = False` → `floorsynth.synth_docs` → a blocking
# CRITICAL → UNVERIFIED. Against an ordinary repository that meant:
#
#     CONTRIBUTING.md      → must be all lowercase; must be kebab-case
#     docs/api_reference.md → must be kebab-case
#     docs/notes.md        → generic filename not allowed
#
# None of those is a defect in someone else's repo. Worse, `synth_docs`'s `fix`
# string reaches the REFINE loop as a TRUSTED instruction to an autonomous coder,
# so the gate was telling it to rename the user's files — and GitHub surfaces
# CONTRIBUTING.md / SECURITY.md / CODE_OF_CONDUCT.md only at those exact
# uppercase names, so obeying it DISABLES those features. A gate must never ask
# for damage.
#
# `verdict.gate` is FROZEN and keeps its `docs_clean` condition untouched. What
# changed is the question `docs_clean` answers. Full 6-lens challenge, held before
# the build: docs/superpowers/plans/2026-09-12-defect-closure-and-gentle-ai-adoption.md §10.
#
# Lens 4 of that challenge made one condition binding: BOTH arms must be pinned,
# or the fix installs the A7 vacuous pin this programme exists to remove. That is
# what this module is.
import os
import pathlib
import re
import tempfile
import unittest

from scripts import check_artifact_naming as can

_ROOT = pathlib.Path(__file__).resolve().parent.parent

# Both runtimes. They are deliberately not identical files, so a blanket parity
# test is impossible — but this invariant must hold in each, and a fix that lands
# in one runtime only is a divergence this project has already paid for.
_SKILLS = (_ROOT / "skills" / "atlas" / "SKILL.md",
           _ROOT / "runtimes" / "opencode" / "skill" / "atlas" / "SKILL.md")


class TestTheConventionOnlyBindsItsOwner(unittest.TestCase):
    """Killed by: `return True` in `convention_is_owned_by`, which restores the
    defect exactly — every foreign target judged by this repo's convention."""

    def setUp(self):
        self._saved = os.environ.get("ATLAS_PLUGIN_ROOT")

    def tearDown(self):
        if self._saved is None:
            os.environ.pop("ATLAS_PLUGIN_ROOT", None)
        else:
            os.environ["ATLAS_PLUGIN_ROOT"] = self._saved

    def test_this_repo_owns_it(self):
        os.environ["ATLAS_PLUGIN_ROOT"] = str(_ROOT)
        self.assertTrue(can.convention_is_owned_by(str(_ROOT)))

    def test_a_symlinked_path_to_this_repo_still_owns_it(self):
        # Real-path comparison, not string comparison: opencode reaches this repo
        # through symlinks, so a textual match would call self-review foreign.
        os.environ["ATLAS_PLUGIN_ROOT"] = str(_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            link = pathlib.Path(tmp) / "plugin"
            link.symlink_to(_ROOT)
            self.assertTrue(can.convention_is_owned_by(str(link)))

    def test_a_foreign_target_does_not(self):
        os.environ["ATLAS_PLUGIN_ROOT"] = str(_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(can.convention_is_owned_by(tmp))

    def test_an_unset_root_fails_SAFE_not_open(self):
        """A false `False` costs enforcement here; a false `True` manufactures a
        CRITICAL on honest work in someone else's repo. Not symmetric."""
        os.environ.pop("ATLAS_PLUGIN_ROOT", None)
        self.assertFalse(can.convention_is_owned_by(str(_ROOT)))

    def test_an_unresolvable_review_root_fails_SAFE(self):
        """`os.path.realpath` raises TypeError on a non-path. The predicate must
        answer "not owned", not propagate — an exception here would abort the
        whole Step-4 evidence block and lose every other lens with it."""
        os.environ["ATLAS_PLUGIN_ROOT"] = str(_ROOT)
        self.assertFalse(can.convention_is_owned_by(None))

    def test_a_root_that_does_not_exist_fails_SAFE(self):
        os.environ["ATLAS_PLUGIN_ROOT"] = "/nonexistent/atlas/plugin/root"
        self.assertFalse(can.convention_is_owned_by(str(_ROOT)))


class TestGitHubHealthFilesAreNeverAFinding(unittest.TestCase):
    """Killed by: removing any name from `EXCLUSION_SET`.

    These are not a style preference. GitHub surfaces each file only at this
    exact uppercase name, so a rename silently disables the security-reporting
    link, the contributing banner or the code-of-conduct notice. This holds even
    in THIS repo, whose `make check-strict` would otherwise reject a correctly
    named SECURITY.md if one were ever added."""

    HEALTH = ("CONTRIBUTING.md", "SECURITY.md", "CODE_OF_CONDUCT.md",
              "SUPPORT.md", "GOVERNANCE.md")

    def test_each_is_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for name in self.HEALTH:
                with self.subTest(name=name):
                    (root / name).write_text("# x\n")
                    errs, _ = can.check_file(root, name)
                    self.assertEqual(errs, [], f"{name} is GitHub-mandated")

    def test_the_rules_still_bite_on_a_name_nothing_mandates(self):
        """The exclusions must not be a blanket amnesty — without this, deleting
        every rule would pass the test above."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "API_Reference.md").write_text("# x\n")
            errs, _ = can.check_file(root, "API_Reference.md")
            self.assertNotEqual(errs, [])


class TestTheSkillNeverBlocksOnAForeignTarget(unittest.TestCase):
    """Killed by: moving `docs_clean = False` out of the `_owns_convention`
    branch in either runtime — which is precisely how the defect was written."""

    def _step4_region(self, text):
        start = text.index("docs_naming_advisory = []")
        return text[start:start + 700]

    def test_docs_clean_is_only_falsified_under_the_ownership_branch(self):
        for skill in _SKILLS:
            with self.subTest(skill=skill.name, runtime=skill.parent.parent.parent.name):
                text = skill.read_text(encoding="utf-8")
                self.assertIn("_owns_convention = check_artifact_naming."
                              "convention_is_owned_by(review_root)", text)
                region = self._step4_region(text)
                for match in re.finditer(r"^(\s*)docs_clean = False\s*$",
                                         region, flags=re.M):
                    preceding = region[:match.start()]
                    self.assertRegex(
                        preceding.rstrip().splitlines()[-1],
                        r"^\s*if _owns_convention:\s*$",
                        "`docs_clean = False` is reachable without owning the "
                        "convention — that is the R1 defect restored")
                self.assertEqual(
                    text.count("docs_clean = False"), 1,
                    "a second falsification site would need its own proof")

    def test_the_foreign_arm_reaches_the_advisory_channel_and_nothing_else(self):
        for skill in _SKILLS:
            with self.subTest(runtime=skill.parent.parent.parent.name):
                text = skill.read_text(encoding="utf-8")
                self.assertIn("docs_naming_advisory.extend(errs)", text)
                self.assertIn('"docs_naming_advisory": docs_naming_advisory', text)
                # The P3 firewall: target-controlled paths are untrusted text and
                # must never reach the model unwrapped.
                self.assertIn('safewrap.wrap_untrusted("docs-naming-advisory"', text)

    def test_the_advisory_tells_the_reader_not_to_rename(self):
        """The blocking version's remedy was "rename these files". The advisory
        must not read as that instruction wearing a softer word."""
        for skill in _SKILLS:
            with self.subTest(runtime=skill.parent.parent.parent.name):
                text = skill.read_text(encoding="utf-8")
                self.assertIn("do NOT rename anything on this", text)


if __name__ == "__main__":
    unittest.main()
