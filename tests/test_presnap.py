# tests/test_presnap.py — H2/R3: the coder's own changes, not "what differs from HEAD".
#
# Why this module is adversarial rather than illustrative: `presnap` feeds the
# evidence pipeline that the FROZEN `verdict.gate` reads, and this repository's two
# worst regressions both lived in that pipeline — v1.5.3's silent false green (an
# unresolvable baseline degraded `difftool.capture` to evidence containing none of
# the coder's edits) and S3's manufactured RED. So the tests below are ordered
# around the two ways this module could repeat them:
#
#   * it could HIDE a real change (false green) — the deletion case, the
#     scope case, and `changed() is not []` on git failure;
#   * it could INVENT one (manufactured RED) — the untracked-file case, which is
#     the whole reason the one-snapshot form was rejected.
#
# Full design and the two refuted cheaper forms: §11 of
# docs/superpowers/plans/2026-09-12-defect-closure-and-gentle-ai-adoption.md
import os
import pathlib
import subprocess
import tempfile
import unittest

from scripts import presnap


def _git(cwd, *argv):
    return subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True,
                          check=False)


class _Repo(unittest.TestCase):
    """A target repo shaped like a real one: committed history, staged work,
    unstaged edits and untracked files — i.e. dirty in all three ways at once,
    because H2 is about a tree somebody is actually working in."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        _git(self.tmp, "init", "-q", ".")
        _git(self.tmp, "config", "user.email", "a@b")
        _git(self.tmp, "config", "user.name", "a")
        self.write("src/app.py", "v1\n")
        self.write("tests/test_a.py", "t\n")
        _git(self.tmp, "add", "-A")
        _git(self.tmp, "commit", "-qm", "init")

    def write(self, rel, text):
        p = pathlib.Path(self.tmp) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def dirty_it(self):
        """Exactly the three shapes of pre-existing dirt, all at once."""
        self.write("src/staged.py", "staged\n")
        _git(self.tmp, "add", "src/staged.py")
        self.write("src/app.py", "v2\n")
        self.write("notes.txt", "user notes\n")
        self.write("data.csv", "a,b\n")

    def status(self):
        return _git(self.tmp, "status", "--porcelain").stdout

    def staged(self):
        return _git(self.tmp, "diff", "--cached", "--name-only").stdout


class TestOnlyTheCodersChangesSurvive(_Repo):
    """The H2 killing test. Killed by: using one snapshot as the baseline (the
    untracked files come back as deletions), or by `git stash create` (they never
    enter the snapshot at all, so they come back as additions)."""

    def test_pre_existing_dirt_is_invisible_and_coder_work_is_not(self):
        self.dirty_it()
        before = presnap.snapshot(self.tmp)
        self.write("src/app.py", "v3\n")          # coder modifies
        self.write("src/new.py", "new\n")         # coder adds
        os.unlink(pathlib.Path(self.tmp) / "tests/test_a.py")   # coder deletes
        after = presnap.snapshot(self.tmp)

        self.assertEqual(sorted(presnap.changed(before, after, self.tmp)),
                         ["src/app.py", "src/new.py", "tests/test_a.py"])

    def test_the_out_of_scope_DELETION_is_still_visible(self):
        """A6 measured that hiding this one produces a false green: the deletion
        of an out-of-scope test is invisible to every other lens, because
        `diff.patch` is scope-restricted. A remedy for H2 that lost it would be a
        worse defect than H2."""
        self.dirty_it()
        before = presnap.snapshot(self.tmp)
        os.unlink(pathlib.Path(self.tmp) / "tests/test_a.py")
        after = presnap.snapshot(self.tmp)
        self.assertIn("tests/test_a.py", presnap.changed(before, after, self.tmp))

    def test_an_untracked_file_the_CODER_creates_is_reported(self):
        """The mirror of the case above. Suppressing untracked files wholesale
        would pass every other test here and silently stop reporting the coder's
        own new files."""
        before = presnap.snapshot(self.tmp)
        self.write("scratch.txt", "coder wrote this\n")
        after = presnap.snapshot(self.tmp)
        self.assertEqual(presnap.changed(before, after, self.tmp), ["scratch.txt"])

    def test_an_untouched_dirty_tree_yields_no_change_at_all(self):
        """Two snapshots of the same state must cancel completely — otherwise
        every run would open with phantom findings."""
        self.dirty_it()
        before = presnap.snapshot(self.tmp)
        after = presnap.snapshot(self.tmp)
        self.assertEqual(presnap.changed(before, after, self.tmp), [])


class TestItNeverTouchesTheTreeItIsMeasuring(_Repo):
    """A review tool that mutated the tree under review would be a worse defect
    than the one it fixes. Killed by: dropping `GIT_INDEX_FILE`, which makes
    `git add -A` stage the user's whole working tree."""

    def test_the_users_index_is_byte_identical_afterwards(self):
        self.dirty_it()
        before = self.staged()
        presnap.snapshot(self.tmp)
        presnap.snapshot(self.tmp)
        self.assertEqual(self.staged(), before)

    def test_the_working_tree_is_byte_identical_afterwards(self):
        self.dirty_it()
        before = self.status()
        presnap.snapshot(self.tmp)
        self.assertEqual(self.status(), before)

    def test_no_ref_is_created(self):
        self.dirty_it()
        refs_before = _git(self.tmp, "for-each-ref").stdout
        presnap.snapshot(self.tmp)
        self.assertEqual(_git(self.tmp, "for-each-ref").stdout, refs_before)

    def test_it_leaves_no_temporary_index_behind(self):
        pattern = "atlas-presnap-"
        before = {p for p in os.listdir(tempfile.gettempdir()) if p.startswith(pattern)}
        self.dirty_it()
        presnap.snapshot(self.tmp)
        after = {p for p in os.listdir(tempfile.gettempdir()) if p.startswith(pattern)}
        self.assertEqual(after - before, set())

    def test_excluded_paths_stay_out_of_the_snapshot(self):
        """`.atlas/` is the run's OWN state, written inside the target. The SKILL
        appends it to `.git/info/exclude` BEFORE the first snapshot, and that
        ordering is load-bearing: reversed, every run would snapshot its own
        ledger and report it as coder work."""
        with pathlib.Path(self.tmp, ".git/info/exclude").open("a") as fh:
            fh.write(".atlas/\n")
        self.write(".atlas/sess/state.json", "{}\n")
        snap = presnap.snapshot(self.tmp)
        listing = _git(self.tmp, "ls-tree", "-r", "--name-only", snap).stdout
        self.assertNotIn(".atlas/", listing)


class TestEveryFailureDegradesToTodaysBehaviour(_Repo):
    """`None` means "this module produced no evidence; use the existing difftool
    path". It must never be confused with `[]`, which means "the coder changed
    nothing" — itself a blocking finding via `floorsynth.empty_diff_defect`.
    Collapsing the two would turn a git failure into a silent clean bill."""

    def test_a_non_git_target_returns_None(self):
        self.assertIsNone(presnap.snapshot(tempfile.mkdtemp()))

    def test_a_malformed_sha_is_refused_BEFORE_it_reaches_git(self):
        """Asserting only the `None` would be vacuous: git rejects `not-a-sha` by
        itself, so the test passes with the validation deleted. A killing mutation
        proved exactly that against an earlier version of this test. What is
        pinned is therefore that **git is never invoked** — `--end-of-options`
        already stops `--output=/tmp/pwned` from being read as a flag, and this
        regex is the layer in front of it, so each must be provable alone."""
        import unittest.mock
        for bad in ("", "   ", "not-a-sha", "--output=/tmp/pwned", "0" * 41,
                    "a" * 40 + "\n--upload-pack=x"):
            for call, args in (("changed", (bad, "a" * 40)),
                               ("changed", ("a" * 40, bad)),
                               ("patch", (bad, "a" * 40)),
                               ("patch", ("a" * 40, bad))):
                with self.subTest(sha=bad, call=call, position=args.index(bad)):
                    with unittest.mock.patch("scripts.presnap._run") as spy:
                        result = getattr(presnap, call)(*args, self.tmp)
                    self.assertIsNone(result)
                    spy.assert_not_called()

    def test_an_absent_sha_returns_None_and_NOT_an_empty_list(self):
        """The residual R3 named: an absent sha exits 128 with EMPTY stdout, so a
        caller reading emptiness instead of the return code would call it "no
        changes" — a false green."""
        snap = presnap.snapshot(self.tmp)
        result = presnap.changed("0" * 40, snap, self.tmp)
        self.assertIsNone(result)
        self.assertNotEqual(result, [])

    def test_an_empty_repository_still_snapshots(self):
        """No HEAD is a shape, not a failure: `read-tree --empty` plus a parentless
        `commit-tree` both work, and a first-commit review is a real scenario."""
        fresh = tempfile.mkdtemp()
        _git(fresh, "init", "-q", ".")
        _git(fresh, "config", "user.email", "a@b")
        _git(fresh, "config", "user.name", "a")
        pathlib.Path(fresh, "f.txt").write_text("f\n")
        snap = presnap.snapshot(fresh)
        self.assertIsNotNone(snap)
        self.assertIn("f.txt", _git(fresh, "ls-tree", "-r", "--name-only", snap).stdout)


class TestScoping(_Repo):
    def test_the_patch_can_be_restricted_to_scope_paths(self):
        before = presnap.snapshot(self.tmp)
        self.write("src/app.py", "v9\n")
        self.write("tests/test_a.py", "t9\n")
        after = presnap.snapshot(self.tmp)
        scoped = presnap.patch(before, after, self.tmp, ["src"])
        self.assertIn("src/app.py", scoped)
        self.assertNotIn("tests/test_a.py", scoped)

    def test_an_unscoped_patch_carries_everything(self):
        before = presnap.snapshot(self.tmp)
        self.write("src/app.py", "v9\n")
        self.write("tests/test_a.py", "t9\n")
        after = presnap.snapshot(self.tmp)
        full = presnap.patch(before, after, self.tmp)
        self.assertIn("src/app.py", full)
        self.assertIn("tests/test_a.py", full)


if __name__ == "__main__":
    unittest.main()


class TestTheNonGitLaneIsNoLongerBlind(unittest.TestCase):
    """R4, measured before it was built.

        NON-git review_root, scope=["src"], coder writes ./danger.py
          full_paths_pre_build -> []      (git_tree_has_baseline is False)
          out_of_scope_defects -> []
          danger.py in the reviewed diff? -> False   (the diff is scope-restricted)
          runcheck             -> runs the build in review_root, executing it

    A file the coder wrote, executed and seen by no lens and no predicate. That is
    THE ONE GUARANTEE broken, and it is why R4's proposal — decouple
    scope-for-review from scope-for-writing — was disqualified rather than costed:
    decoupling widens this hole. The remedy keeps the two scopes coupled and makes
    the whole-tree change set observable where git cannot express it.

    Killed by: returning `{}` instead of `None` from `snapshot_files` on failure,
    or collapsing `None` and `[]` in `changed_files_between`.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        pathlib.Path(self.tmp, "src").mkdir()
        pathlib.Path(self.tmp, "src/app.py").write_text("v1\n")
        pathlib.Path(self.tmp, "user-notes.txt").write_text("pre-existing dirt\n")

    def test_an_out_of_scope_write_is_now_visible(self):
        before = presnap.snapshot_files(self.tmp)
        pathlib.Path(self.tmp, "danger.py").write_text("bad\n")
        after = presnap.snapshot_files(self.tmp)
        self.assertIn("danger.py", presnap.changed_files_between(before, after))

    def test_pre_existing_dirt_is_still_invisible(self):
        """The R4 remedy must not reintroduce H2 in the lane where H2 was fixed."""
        before = presnap.snapshot_files(self.tmp)
        after = presnap.snapshot_files(self.tmp)
        self.assertEqual(presnap.changed_files_between(before, after), [])

    def test_a_mode_change_alone_is_a_change(self):
        """`chmod +x` on an existing file is real, and content hashing alone
        misses it — which is why the digest carries the executable bit."""
        target = pathlib.Path(self.tmp, "src/app.py")
        before = presnap.snapshot_files(self.tmp)
        os.chmod(target, 0o755)
        after = presnap.snapshot_files(self.tmp)
        self.assertEqual(presnap.changed_files_between(before, after), ["src/app.py"])

    def test_the_runs_own_ledger_is_excluded_and_nothing_else_is(self):
        pathlib.Path(self.tmp, ".atlas").mkdir()
        pathlib.Path(self.tmp, ".atlas/state.json").write_text("{}\n")
        pathlib.Path(self.tmp, "node_modules").mkdir()
        pathlib.Path(self.tmp, "node_modules/x.js").write_text("x\n")
        snap = presnap.snapshot_files(self.tmp)
        self.assertNotIn(".atlas/state.json", snap)
        self.assertIn("node_modules/x.js", snap,
                      "only .git and .atlas are excluded — a convenience "
                      "exclusion list would become the blind spot this closes")

    def test_a_symlink_is_recorded_by_target_and_never_followed(self):
        outside = tempfile.mkdtemp()
        pathlib.Path(outside, "secret").write_text("secret\n")
        os.symlink(pathlib.Path(outside, "secret"), pathlib.Path(self.tmp, "link"))
        snap = presnap.snapshot_files(self.tmp)
        self.assertTrue(snap["link"].startswith("link:"))

    def test_an_unreadable_file_is_a_VALUE_not_an_omission(self):
        """Dropping it would make the path vanish between snapshots, i.e. report
        the coder as having deleted a file it never touched."""
        blocked = pathlib.Path(self.tmp, "blocked.bin")
        blocked.write_text("x\n")
        os.chmod(blocked, 0o000)
        try:
            # Mode 000 does not stop root, and this suite runs as root inside the
            # plugin's own sandbox. Skipping LOUDLY beats passing vacuously: the
            # assertion below would hold for the wrong reason.
            try:
                with open(blocked, "rb"):
                    self.skipTest("running as a user that mode 000 cannot stop "
                                  "(root?) — this case needs a non-privileged uid")
            except OSError:
                pass
            before = presnap.snapshot_files(self.tmp)
            after = presnap.snapshot_files(self.tmp)
            self.assertIn("blocked.bin", before)
            self.assertEqual(presnap.changed_files_between(before, after), [])
        finally:
            os.chmod(blocked, 0o644)

    def test_a_missing_root_and_a_non_map_both_return_None(self):
        self.assertIsNone(presnap.snapshot_files("/nonexistent/atlas/xyz"))
        self.assertIsNone(presnap.changed_files_between(None, {}))
        self.assertIsNone(presnap.changed_files_between({}, "not a map"))
        self.assertEqual(presnap.changed_files_between({}, {}), [],
                         "two empty trees changed nothing — that is [] and never None")
