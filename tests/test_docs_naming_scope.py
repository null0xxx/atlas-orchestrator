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
              "SUPPORT.md", "GOVERNANCE.md", "PULL_REQUEST_TEMPLATE.md")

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


def _executed(skill):
    """The Python a runtime EXECUTES for its atlas SKILL: the bodies of the
    ``scripts/atlasrun.py`` steps the SKILL's command lines run, in order (#60 moved
    the heredocs into the driver; each runtime's SKILL names the same steps)."""
    from tests.test_atlasrun import skill_step_bodies
    bodies = skill_step_bodies(skill.read_text(encoding="utf-8"))
    assert len(bodies) >= 10, "the step scan lost its anchor: %d" % len(bodies)
    return "\n".join(bodies)


class TestTheSkillNeverBlocksOnAForeignTarget(unittest.TestCase):
    """Killed by: moving `docs_clean = False` out of the `_owns_convention`
    branch in either runtime — which is precisely how the defect was written."""

    def _step4_region(self, text):
        start = text.index("docs_naming_advisory = []")
        return text[start:start + 700]

    def test_docs_clean_is_only_falsified_under_the_ownership_branch(self):
        for skill in _SKILLS:
            with self.subTest(skill=skill.name, runtime=skill.parent.parent.parent.name):
                text = _executed(skill)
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
                text = _executed(skill)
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
                text = _executed(skill)
                self.assertIn("do NOT rename anything on this", text)


if __name__ == "__main__":
    unittest.main()


_CODERS = (_ROOT / "agents" / "elite-coder.md",
           _ROOT / "runtimes" / "opencode" / "agent" / "elite-coder.md")


class TestTheCoderIsNotToldToRename(unittest.TestCase):
    """R1's residue. Fixing the gate is not fixing the defect while the ROLE FILE
    still carries the instruction — a role file is read by an agent as an order,
    and this one told it to make `docs_clean` true in whatever repo it was editing.

    Killed by: restoring "file names match the repo convention" to either file's
    blocking list.
    """

    def test_neither_coder_is_told_to_match_a_convention_that_is_not_the_targets(self):
        for role in _CODERS:
            with self.subTest(runtime=role.parent.parent.name):
                text = role.read_text(encoding="utf-8")
                self.assertNotIn("file names match the repo convention", text)
                self.assertIn("Do NOT rename an existing file", text)

    def test_the_blocking_tier_no_longer_claims_docs_clean_binds_everywhere(self):
        for role in _CODERS:
            with self.subTest(runtime=role.parent.parent.name):
                text = role.read_text(encoding="utf-8")
                self.assertIn("only when atlas is reviewing its own repository", text)


class TestTheCoderIsToldWhereToSelfVerify(unittest.TestCase):
    """R5. The question as filed was "does a real coder run `verify_cmd` in
    `review_root`?" — to be answered by grepping transcripts. The transcripts were
    never the answer: **the instruction did not exist.** Neither role file named a
    working directory anywhere, so there was nothing to obey or disobey.

    It matters in exactly one lane and matters a lot there. Under SAFE-1 isolation
    `review_root` is `.atlas/<session>/worktree` while the coder's shell starts in
    the parent repo, so an unqualified `verify_cmd` tests an UNMODIFIED tree and
    returns `STATUS: COMPLETE` for work it never saw. The gate itself is sound —
    `runcheck.run(..., cwd=review_root)` — so this is a false self-report, not a
    false green, and it costs refine passes and misleads the human.

    Killed by: dropping the `target` root clause from either file.
    """

    def test_both_runtimes_name_the_root(self):
        for role in _CODERS:
            with self.subTest(runtime=role.parent.parent.name):
                text = role.read_text(encoding="utf-8")
                self.assertIn("from the packet's\n   `target` root", text)
                self.assertIn("not from whatever directory your shell started in",
                              text)

    def test_the_reason_travels_with_the_instruction(self):
        """A bare "run it in `target`" is a rule to be dropped by the next editor.
        The worktree consequence is what makes it keepable."""
        for role in _CODERS:
            with self.subTest(runtime=role.parent.parent.name):
                self.assertIn("unmodified** tree and reports a green",
                              role.read_text(encoding="utf-8"))


class TestSelfVerificationIsNotClaimedToBlock(unittest.TestCase):
    """A5's class, one instance late. The blocking tier carried "Self-verify
    before returning" duplicated VERBATIM from the cannot-block tier — the same
    sentence cannot both stop a change and not stop it. Nothing in `verdict.gate`
    reads the coder's `STATUS`; the item's own last sentence said as much while
    sitting under a heading that said the opposite. The A5 split copied it up
    instead of moving it.

    Killed by: putting a second copy back under the blocking heading."""

    def test_it_appears_exactly_once_and_not_under_the_blocking_heading(self):
        for role in _CODERS:
            with self.subTest(runtime=role.parent.parent.name):
                text = role.read_text(encoding="utf-8")
                self.assertEqual(text.count("**Self-verify before returning.**"), 1)
                blocking = text.split("## ⚠️ MECHANICALLY CHECKED")[0]
                self.assertNotIn("Self-verify before returning", blocking)


class TestTheNonGitLaneNeedsNoFallbackBase(unittest.TestCase):
    """R2. `references/orchestration.md` documented a persistence-base fallback
    for non-git targets — `${ATLAS_PLUGIN_ROOT}/atlas-runs/wd_<sha>/` — that had
    no implementation and no caller, and could not have one: 59 literal `".atlas"`
    arguments in the SKILL and both resume globs address that base directly, so a
    run taking the branch would crash at INIT. It arrived as a Kimi-era decision
    record naming `${KIMI_CODE_HOME}` and was translated into a Conventions
    section as though it described behaviour.

    It was filed as an owner decision — build it or drop it. Measurement dissolved
    the fork instead: there is no problem for it to solve. `.atlas/` is a
    directory, not a git object.

    Killed by: restoring the fallback sentence, or by `ctxstore` growing a git
    dependency in its state path.
    """

    def test_the_full_state_path_runs_in_a_non_git_target(self):
        import subprocess
        from scripts import ctxstore
        with tempfile.TemporaryDirectory() as tmp:
            self.assertNotEqual(
                subprocess.run(["git", "rev-parse", "--is-inside-work-tree"],
                               cwd=tmp, capture_output=True).returncode, 0,
                "fixture is inside a git repo — the case under test is the other one")
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                ctxstore.init_run(".atlas", "sess-r2-nongit-0001", {
                    "intent": "x", "success_criteria": ["y"], "scope_paths": ["."],
                    "verify_cmd": "true", "baseline_sha": ""})
                ctxstore.advance(".atlas", "sess-r2-nongit-0001", "INTENT_CAPTURED")
                state = ctxstore.get_state(".atlas", "sess-r2-nongit-0001")
            finally:
                os.chdir(cwd)
            self.assertEqual(state.get("current_state"), "INTENT_CAPTURED")

    def test_the_withdrawn_fallback_is_recorded_not_erased(self):
        text = (_ROOT / "references" / "orchestration.md").read_text(encoding="utf-8")
        self.assertIn("~~fall back to", text, "the fold must stay visible")
        self.assertIn("withdrawn 2026-09-12 (R2), measured", text)

    def test_the_separate_open_proposal_is_not_swept_up_with_it(self):
        """§5's out-of-review-tree base answers a TRUST-BOUNDARY question, not a
        git-presence one. They share a path shape and nothing else, and the R2
        note's instruction was explicitly not to delete it."""
        text = (_ROOT / "references" / "orchestration.md").read_text(encoding="utf-8")
        self.assertIn("2026-07-27-honest-red-workstream.md", text)
        proposal = (_ROOT / "docs" / "superpowers" / "plans"
                    / "2026-07-27-honest-red-workstream.md").read_text(encoding="utf-8")
        self.assertIn("atlas-runs/wd_<sha256(realpath review_root)[:12]>", proposal)
