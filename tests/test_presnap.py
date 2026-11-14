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
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock

from scripts import ctxstore, presnap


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


class TestTheSharedTemporaryIndex(unittest.TestCase):
    """`temp_index_env` is the one temporary-index setup `snapshot` and
    `uniontree.node_base` share (#69 b). Killed by: a temp index created by NAME in
    the shared temp dir (another local user could pre-create it or its `.lock`), a
    directory left behind on an exception, or a changed presnap identity — the
    checkpoints' snapshot shas depend on those exact strings."""

    def test_presnap_keeps_its_exact_identity(self):
        self.assertEqual(presnap._SNAPSHOT_IDENTITY, {
            "GIT_AUTHOR_NAME": "atlas-presnap",
            "GIT_AUTHOR_EMAIL": "atlas-presnap@localhost",
            "GIT_COMMITTER_NAME": "atlas-presnap",
            "GIT_COMMITTER_EMAIL": "atlas-presnap@localhost",
        })
        self.assertEqual(presnap.git_identity("weave")["GIT_COMMITTER_EMAIL"],
                         "atlas-weave@localhost")

    def test_the_index_lives_in_a_private_directory_removed_on_exit(self):
        ident = presnap.git_identity("t")
        with presnap.temp_index_env(ident, "atlas-t-", date="@0 +0000") as env:
            tmpdir = os.path.dirname(env["GIT_INDEX_FILE"])
            self.assertEqual(os.path.basename(env["GIT_INDEX_FILE"]), "index")
            self.assertTrue(os.path.basename(tmpdir).startswith("atlas-t-"))
            self.assertEqual(os.stat(tmpdir).st_mode & 0o777, 0o700)
            self.assertFalse(os.path.exists(env["GIT_INDEX_FILE"]))  # git creates it
            self.assertEqual(env["GIT_AUTHOR_NAME"], "atlas-t")
            self.assertEqual((env["GIT_AUTHOR_DATE"], env["GIT_COMMITTER_DATE"]),
                             ("@0 +0000", "@0 +0000"))
            with open(env["GIT_INDEX_FILE"] + ".lock", "w", encoding="utf-8"):
                pass  # whatever git leaves behind goes with the directory
        self.assertFalse(os.path.exists(tmpdir))

    def test_the_directory_is_removed_when_the_body_raises(self):
        with self.assertRaises(RuntimeError):
            with presnap.temp_index_env(presnap.git_identity("t"), "atlas-t-") as env:
                tmpdir = os.path.dirname(env["GIT_INDEX_FILE"])
                raise RuntimeError("boom")
        self.assertFalse(os.path.exists(tmpdir))

    def test_without_a_date_the_dates_are_inherited_not_fixed(self):
        with unittest.mock.patch.dict(os.environ, {"GIT_AUTHOR_DATE": "@5 +0000"}):
            with presnap.temp_index_env(presnap.git_identity("t"), "atlas-t-") as env:
                self.assertEqual(env["GIT_AUTHOR_DATE"], "@5 +0000")
                self.assertEqual(env.get("GIT_COMMITTER_DATE"),
                                 os.environ.get("GIT_COMMITTER_DATE"))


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


# ---------------------------------------------------------------------------
# P3 (B10 diagnosis, candidate 23b4197): measured in the acceptance VM, a HOME
# with no git identity made `commit-tree` fail with "Author identity unknown", so
# `snapshot()` returned None and `presnap_before` was empty in all four runs; the
# Step 2a block then read `presnap_files_before.json` unguarded and crashed with
# FileNotFoundError, and the model hand-wrote the artifact instead.
# ---------------------------------------------------------------------------
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _no_identity_env(home):
    """The VM's shape: no user.name/email anywhere git looks, and no guessing."""
    cfg = pathlib.Path(home) / "gitconfig"
    cfg.write_text("[user]\n\tuseConfigOnly = true\n")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_")) and k != "EMAIL"}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=str(cfg))
    return env


def _identityless_repo():
    """A repo with one commit and NO identity in its own config."""
    tmp = tempfile.mkdtemp()
    _git(tmp, "init", "-q", ".")
    pathlib.Path(tmp, "src").mkdir()
    pathlib.Path(tmp, "src", "app.py").write_text("v1\n")
    _git(tmp, "add", "-A")
    _git(tmp, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return tmp


def _skill_bodies(rel):
    bodies, cur = [], None
    for line in (_REPO_ROOT / rel).read_text(encoding="utf-8").splitlines():
        if cur is None:
            if line.rstrip().endswith("<<'PY'"):
                cur = []
        elif line.strip() == "PY":
            bodies.append(textwrap.dedent("\n".join(cur)))
            cur = None
        else:
            cur.append(line)
    return bodies


class TestSnapshotNeedsNoGitIdentity(unittest.TestCase):
    def setUp(self):
        self.tmp = _identityless_repo()
        self.env = _no_identity_env(tempfile.mkdtemp())

    def test_the_fixture_really_has_no_identity(self):
        # vacuity guard: a plain commit-tree fails here, exactly as measured
        tree = subprocess.run(["git", "write-tree"], cwd=self.tmp, env=self.env,
                              capture_output=True, text=True).stdout.strip()
        proc = subprocess.run(["git", "commit-tree", tree, "-m", "x"], cwd=self.tmp,
                              env=self.env, capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)

    def test_snapshot_returns_a_sha_without_a_git_identity(self):
        with unittest.mock.patch.dict(os.environ, self.env, clear=True):
            snap = presnap.snapshot(self.tmp)
        self.assertIsNotNone(snap)
        self.assertRegex(snap, r"^[0-9a-f]{40}$")
        self.assertIn("src/app.py", _git(self.tmp, "ls-tree", "-r", "--name-only", snap).stdout)

    def test_the_identity_never_reaches_the_users_config(self):
        with unittest.mock.patch.dict(os.environ, self.env, clear=True):
            presnap.snapshot(self.tmp)
        self.assertEqual(_git(self.tmp, "config", "--local", "--get", "user.name").stdout, "")
        self.assertEqual(_git(self.tmp, "config", "--local", "--get", "user.email").stdout, "")


class TestRecordedBefore(unittest.TestCase):
    """`recorded_before` is the one tolerant read of CODED's pre-coder record."""

    def setUp(self):
        self.base = os.path.join(tempfile.mkdtemp(), ".atlas")
        ctxstore.init_run(self.base, "RUN", {"intent": "t", "success_criteria": ["c"],
                                             "scope_paths": ["src"], "baseline_sha": "",
                                             "verify_cmd": "true"})

    def test_nothing_recorded_is_empty_sha_and_no_map(self):
        self.assertEqual(presnap.recorded_before(self.base, "RUN"), ("", None))

    def test_a_recorded_sha_and_map_are_returned(self):
        ctxstore.write_artifact(self.base, "RUN", "presnap_before", " %s\n" % ("a" * 40))
        ctxstore.write_artifact(self.base, "RUN", "presnap_files_before.json", {"f": "d"})
        self.assertEqual(presnap.recorded_before(self.base, "RUN"), ("a" * 40, {"f": "d"}))

    def test_an_unparseable_or_non_map_record_is_no_map(self):
        run_dir = pathlib.Path(ctxstore.write_artifact(self.base, "RUN", "probe", "x")).parent
        for raw in ("{not json", "[1, 2]", "null"):
            with self.subTest(raw=raw):
                (run_dir / "presnap_files_before.json").write_text(raw)
                self.assertEqual(presnap.recorded_before(self.base, "RUN"), ("", None))


class TestTheShippedPresnapBlocks(unittest.TestCase):
    """The CODED snapshot block and the Step 2a read, executed as shipped."""

    HOSTS = ("skills/atlas/SKILL.md", "runtimes/codex/skill/atlas/SKILL.md")

    def _coded_block(self, rel):
        (body,) = [b for b in _skill_bodies(rel) if "PRESNAP_BEFORE" in b]
        return body.replace("$ATLAS_SESSION_ID", "RUN")

    def _step2a_fragment(self, rel):
        (body,) = [b for b in _skill_bodies(rel) if "full_paths_pre_build" in b
                   and "det_evidence.json" in b]
        start = body.index('_baseline = (st.get("baseline_sha")')
        end = body.index('try:\n    ctxstore.write_artifact_confined(".atlas", run, "full_paths.json"')
        prelude = ("import json\nfrom scripts import ctxstore, presnap, difftool\n"
                   "run = 'RUN'\nst = ctxstore.get_state('.atlas', run)\nreview_root = '.'\n")
        return prelude + body[start:end] + "\nprint(json.dumps(full_paths_pre_build))\n"

    def _init(self, root, env, baseline=""):
        code = ("from scripts import ctxstore\n"
                "ctxstore.init_run('.atlas', 'RUN', {'intent': 't', 'success_criteria': ['c'], "
                "'scope_paths': ['src'], 'baseline_sha': %r, 'verify_cmd': 'true'})\n" % baseline)
        proc = self._py(root, env, code)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def _py(self, root, env, code):
        return subprocess.run([sys.executable, "-c", code], cwd=root, env=env,
                              capture_output=True, text=True)

    def test_coded_snapshots_a_fresh_run_without_a_git_identity(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                root = _identityless_repo()
                env = dict(_no_identity_env(tempfile.mkdtemp()),
                           PYTHONPATH=str(_REPO_ROOT), PYTHONSAFEPATH="1")
                self._init(root, env)
                # review_root exists before CODED in every run (the block says so)
                self.assertEqual(self._py(root, env, "from scripts import ctxstore\n"
                                          "ctxstore.write_artifact('.atlas', 'RUN', 'review_root', '.')\n"
                                          ).returncode, 0)
                proc = self._py(root, env, self._coded_block(rel))
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertRegex(proc.stdout, r"PRESNAP_BEFORE=[0-9a-f]{40} NEW")

    def _step2a_falls_back(self, rel, seed=None):
        root = _identityless_repo()
        head = _git(root, "rev-parse", "HEAD").stdout.strip()
        env = dict(os.environ, PYTHONPATH=str(_REPO_ROOT), PYTHONSAFEPATH="1")
        self._init(root, env, baseline=head)
        if seed:
            self.assertEqual(self._py(root, env, seed).returncode, 0)
        pathlib.Path(root, "outside.py").write_text("x\n")
        proc = self._py(root, env, self._step2a_fragment(rel))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # the documented original path: difftool against the baseline sees the write
        self.assertIn("outside.py", json.loads(proc.stdout.strip().splitlines()[-1]))

    def test_step2a_without_any_presnap_record_falls_back_and_does_not_crash(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                self._step2a_falls_back(rel)

    def test_step2a_with_only_an_empty_sha_recorded_falls_back_and_does_not_crash(self):
        # the VM's exact shape: presnap_before "" and presnap_files_before.json never written
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                self._step2a_falls_back(rel, seed=(
                    "from scripts import ctxstore\n"
                    "ctxstore.write_artifact('.atlas', 'RUN', 'presnap_before', '')\n"))

    def test_both_blocks_read_the_record_through_the_tolerant_helper(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                for body in (self._coded_block(rel), self._step2a_fragment(rel)):
                    self.assertIn('presnap.recorded_before(".atlas", run)', body)
                    self.assertNotIn('"presnap_files_before.json")', body)
                    self.assertNotIn('read_artifact(".atlas", run, "presnap_before")', body)
