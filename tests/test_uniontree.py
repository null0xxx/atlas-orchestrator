"""Unit tests for scripts.uniontree — the union git-apply-on-worktree hand.

Uses a REAL temp git repo (init, commit a baseline, capture sha). This is an I/O
hand, so subprocess+git are exercised for real; every git failure must degrade
SAFE (worktree=None / everything failed), never a false green. Worktrees are torn
down in tearDown.
"""
from __future__ import annotations

import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from scripts import ctxstore, difftool, plandag, uniontree

_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _git(cwd, *args, text=True, check=True):
    return subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True, text=text, check=check,
    )


# Two disjoint new files -> both apply clean.
_DIFF_A = """diff --git a/a.txt b/a.txt
new file mode 100644
index 0000000..0000000
--- /dev/null
+++ b/a.txt
@@ -0,0 +1 @@
+hello a
"""

_DIFF_B = """diff --git a/b.txt b/b.txt
new file mode 100644
index 0000000..0000000
--- /dev/null
+++ b/b.txt
@@ -0,0 +1 @@
+hello b
"""

# Two edits to the SAME baseline file (base.txt) at the same line -> the second
# cannot apply after the first has changed the context.
_DIFF_SAME_1 = """diff --git a/base.txt b/base.txt
--- a/base.txt
+++ b/base.txt
@@ -1,3 +1,3 @@
 line1
-line2
+line2-A
 line3
"""

_DIFF_SAME_2 = """diff --git a/base.txt b/base.txt
--- a/base.txt
+++ b/base.txt
@@ -1,3 +1,3 @@
 line1
-line2
+line2-B
 line3
"""

_GARBAGE = "this is not a valid diff at all\n@@ nope\n"


class _UnionRepo(unittest.TestCase):
    """A temp repo with one baseline commit; union worktrees removed in tearDown."""

    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="uniontree_repo_")
        self.session = "sess1"
        self._worktrees = []
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "t@t")
        _git(self.repo, "config", "user.name", "t")
        with open(os.path.join(self.repo, "base.txt"), "w") as fh:
            fh.write("line1\nline2\nline3\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "baseline")
        self.sha = _git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def tearDown(self):
        for wt in self._worktrees:
            uniontree.cleanup(wt, self.repo, self.session)
        shutil.rmtree(self.repo, ignore_errors=True)

    def _run(self, changes):
        res = uniontree.apply_union(self.sha, changes, self.repo, self.session)
        if res.get("worktree"):
            self._worktrees.append(res["worktree"])
        return res


class UnionTreeTest(_UnionRepo):

    def test_two_disjoint_diffs_apply_clean(self):
        res = self._run([
            {"id": "n1", "diff": _DIFF_A},
            {"id": "n2", "diff": _DIFF_B},
        ])
        self.assertIsNotNone(res["worktree"])
        self.assertEqual(res["failed"], [])
        self.assertEqual(res["applied"], ["n1", "n2"])
        self.assertIn("a.txt", res["combined_diff"])
        self.assertIn("b.txt", res["combined_diff"])

    def test_overlapping_same_file_second_fails(self):
        res = self._run([
            {"id": "first", "diff": _DIFF_SAME_1},
            {"id": "second", "diff": _DIFF_SAME_2},
        ])
        self.assertIsNotNone(res["worktree"])
        self.assertEqual(res["applied"], ["first"])
        failed_ids = [f["id"] for f in res["failed"]]
        self.assertEqual(failed_ids, ["second"])
        for f in res["failed"]:
            self.assertIn("reason", f)

    def test_garbage_diff_fails(self):
        res = self._run([{"id": "junk", "diff": _GARBAGE}])
        self.assertEqual(res["applied"], [])
        self.assertEqual([f["id"] for f in res["failed"]], ["junk"])

    def test_worktree_add_failure_degrades_safe(self):
        res = uniontree.apply_union(
            "0000000000000000000000000000000000000000",
            [{"id": "n1", "diff": _DIFF_A}],
            self.repo, "badsha",
        )
        if res.get("worktree"):
            self._worktrees.append(res["worktree"])
        self.assertIsNone(res["worktree"])
        self.assertEqual(res["applied"], [])
        self.assertEqual([f["id"] for f in res["failed"]], ["n1"])
        self.assertEqual(res["combined_diff"], "")

    def test_no_branch_left_and_rerun_is_idempotent(self):
        # A detached worktree leaves no branch ref, so a second run with the SAME
        # session cannot collide with a leftover branch (the P12 review finding).
        changes = [{"id": "n1", "diff": _DIFF_A}]
        res1 = uniontree.apply_union(self.sha, changes, self.repo, self.session)
        uniontree.cleanup(res1["worktree"], self.repo, self.session)
        branches = _git(self.repo, "branch", "--list", "atlas__*").stdout.strip()
        self.assertEqual(branches, "")  # no dangling branch ref
        # Re-run: must succeed identically, not fail on a branch/worktree collision.
        res2 = self._run(changes)
        self.assertIsNotNone(res2["worktree"])
        self.assertEqual(res2["applied"], ["n1"])
        self.assertEqual(res2["failed"], [])


# ---------------------------------------------------------------------------
# #69 (b): node bases — a dependent weave node starts from its deps' output.
# ---------------------------------------------------------------------------

def _new_file(path: str, *lines: str) -> str:
    """A unified diff creating ``path`` with ``lines``."""
    head = [f"diff --git a/{path} b/{path}", "new file mode 100644", "--- /dev/null",
            f"+++ b/{path}", f"@@ -0,0 +1,{len(lines)} @@"]
    return "\n".join(head + ["+" + ln for ln in lines]) + "\n"


def _edit_line(path: str, old: str, new: str) -> str:
    """A unified diff replacing the one-line file ``path`` (``old`` -> ``new``)."""
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1 +1 @@\n-{old}\n+{new}\n")


#: A creates the package module B imports; B's diff was captured against A's base.
_DEP_A = _new_file("pkg/__init__.py", "") + _new_file("pkg/a.py", "VALUE = 7")
_DEP_B = _new_file("pkg/b.py", "from pkg.a import VALUE", "DOUBLE = VALUE * 2")
_DEP_C = _new_file("pkg/c.py", "from pkg.b import DOUBLE", "QUAD = DOUBLE * 2")
#: Order-sensitive pair: B edits the file A creates, so B applies only after A.
_ORD_A = _new_file("lib.txt", "one")
_ORD_B = _edit_line("lib.txt", "one", "two")

#: Identity variables a developer shell may export; the fixture removes them all.
_IDENTITY_ENV = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE",
                 "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE", "EMAIL")


class _NoIdentityRepo(unittest.TestCase):
    """A real repo with NO git identity reachable: no user.name/email anywhere,
    ``user.useConfigOnly`` so git cannot guess one, HOME and the global config
    pointed away from the developer's, every identity variable removed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nodebase_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        os.mkdir(self.home)
        env = {k: v for k, v in os.environ.items() if k not in _IDENTITY_ENV}
        env.update(HOME=self.home, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = os.path.join(self.tmp, "repo")
        os.mkdir(self.repo)
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.useConfigOnly", "true")
        with open(os.path.join(self.repo, "base.txt"), "w", encoding="utf-8") as fh:
            fh.write("base\n")
        _git(self.repo, "add", "-A")
        # The baseline commit gets a one-off identity on the command line only.
        _git(self.repo, "-c", "user.name=fixture", "-c", "user.email=f@f",
             "commit", "-q", "-m", "baseline")
        self.sha = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self._worktrees: list = []
        self.addCleanup(self._remove_worktrees)

    def _remove_worktrees(self):
        for wt in self._worktrees:
            _git(self.repo, "worktree", "remove", "--force", wt, check=False)
        _git(self.repo, "worktree", "prune", check=False)

    def _observable_state(self) -> tuple:
        """HEAD, every ref, the porcelain status and the index file's bytes."""
        with open(os.path.join(self.repo, ".git", "index"), "rb") as fh:
            index = fh.read()
        return (_git(self.repo, "rev-parse", "HEAD").stdout,
                _git(self.repo, "for-each-ref").stdout,
                _git(self.repo, "status", "--porcelain", "--untracked-files=all").stdout,
                index)

    def _commits(self) -> set:
        out = _git(self.repo, "cat-file", "--batch-all-objects", "--batch-check").stdout
        return {ln.split()[0] for ln in out.splitlines() if ln.split()[1:2] == ["commit"]}

    def _show(self, rev: str, path: str) -> str:
        return _git(self.repo, "show", f"{rev}:{path}").stdout

    def _files(self, rev: str) -> list:
        return _git(self.repo, "ls-tree", "-r", "--name-only", rev).stdout.split()

    def _worktree_at(self, sha: str, name: str) -> str:
        wt = os.path.join(self.tmp, name)
        _git(self.repo, "worktree", "add", "--detach", wt, sha)
        self._worktrees.append(wt)
        return wt


class NodeBaseTest(_NoIdentityRepo):

    def test_fixture_really_has_no_identity(self):
        # Control: without node_base's own identity git refuses to commit here.
        tree = _git(self.repo, "write-tree").stdout.strip()
        proc = _git(self.repo, "commit-tree", tree, "-m", "x", check=False)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)

    def test_tree_is_baseline_plus_diffs_and_the_repo_is_untouched(self):
        before = self._observable_state()
        res = uniontree.node_base(self.repo, self.sha, [
            {"id": "A", "diff": _DEP_A}, {"id": "B", "diff": _DEP_B}])
        self.assertTrue(res["ok"], res)
        self.assertIsNone(res["failed"])
        self.assertEqual(res["deps"], ["A", "B"])
        self.assertRegex(res["sha"], r"\A[0-9a-f]{40}\Z")
        self.assertNotEqual(res["sha"], self.sha)
        self.assertEqual(sorted(self._files(res["sha"])),
                         ["base.txt", "pkg/__init__.py", "pkg/a.py", "pkg/b.py"])
        self.assertEqual(self._show(res["sha"], "pkg/a.py"), "VALUE = 7\n")
        self.assertEqual(self._show(res["sha"], "base.txt"), "base\n")
        self.assertEqual(_git(self.repo, "rev-parse", res["sha"] + "^").stdout.strip(), self.sha)
        # Reachable from no ref; HEAD, branches, index and worktree exactly as before.
        self.assertEqual(_git(self.repo, "for-each-ref", "--contains", res["sha"]).stdout, "")
        self.assertEqual(self._observable_state(), before)

    def test_same_inputs_give_the_same_commit_sha(self):
        deps = [{"id": "A", "diff": _DEP_A}]
        first = uniontree.node_base(self.repo, self.sha, deps)
        second = uniontree.node_base(self.repo, self.sha, deps)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["sha"], second["sha"])
        other = uniontree.node_base(self.repo, self.sha, [{"id": "A", "diff": _ORD_A}])
        self.assertNotEqual(other["sha"], first["sha"])

    def test_empty_dependency_list_returns_the_baseline_with_no_git_call(self):
        with mock.patch.object(uniontree, "_run", side_effect=AssertionError("git ran")):
            for deps in ([], None):
                res = uniontree.node_base(self.repo, self.sha, deps)
                self.assertEqual(res, {"ok": True, "sha": self.sha, "deps": [], "failed": None,
                                       "reused": False})
            short = uniontree.node_base(self.repo, self.sha[:12], [])
        self.assertEqual(short["sha"], self.sha[:12])  # byte-identical, not re-resolved

    def test_a_diff_that_does_not_apply_names_its_dependency_and_creates_no_commit(self):
        commits = self._commits()
        before = self._observable_state()
        scratch = os.path.join(self.tmp, "scratch-tmp")
        os.mkdir(scratch)
        with mock.patch.object(tempfile, "tempdir", scratch):
            res = uniontree.node_base(self.repo, self.sha, [
                {"id": "A", "diff": _DEP_A},
                {"id": "broken", "diff": _edit_line("base.txt", "nope", "x")},
                {"id": "C", "diff": _DEP_C}])
        self.assertFalse(res["ok"])
        self.assertEqual(res["sha"], "")
        self.assertEqual(res["failed"]["id"], "broken")
        self.assertIn("broken", res["failed"]["reason"])
        self.assertIn("base.txt", res["failed"]["reason"])
        self.assertEqual(self._commits(), commits)   # no commit object a step could pick up
        self.assertEqual(os.listdir(scratch), [])     # the temp index is gone
        self.assertEqual(self._observable_state(), before)

    def test_garbage_diff_fails_closed(self):
        res = uniontree.node_base(self.repo, self.sha, [{"id": "junk", "diff": "not a diff\n"}])
        self.assertEqual((res["ok"], res["sha"], res["failed"]["id"]), (False, "", "junk"))

    def test_bad_baseline_repo_or_change_is_a_failure_not_an_exception(self):
        deps = [{"id": "A", "diff": _DEP_A}]
        cases = {
            "not hex": ("--help", self.repo, deps),
            "not a str": (None, self.repo, deps),
            "unknown sha": ("0" * 40, self.repo, deps),
            "not a repo": (self.sha, self.home, deps),
            "id not a str": (self.sha, self.repo, [{"id": 3, "diff": _DEP_A}]),
            "diff not a str": (self.sha, self.repo, [{"id": "A", "diff": b"x"}]),
        }
        for name, (sha, repo, changes) in cases.items():
            with self.subTest(case=name):
                res = uniontree.node_base(repo, sha, changes)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["sha"], "")
                self.assertIn("reason", res["failed"])

    def test_an_empty_dependency_diff_contributes_nothing(self):
        res = uniontree.node_base(self.repo, self.sha, [
            {"id": "noop", "diff": ""}, {"id": "A", "diff": _ORD_A}])
        self.assertTrue(res["ok"], res)
        self.assertEqual(self._files(res["sha"]), ["base.txt", "lib.txt"])

    def test_works_from_a_subdirectory_of_the_repo(self):
        sub = os.path.join(self.repo, "pkgdir")
        os.mkdir(sub)
        res = uniontree.node_base(sub, self.sha, [{"id": "A", "diff": _ORD_A}])
        self.assertTrue(res["ok"], res)
        self.assertIn("lib.txt", self._files(res["sha"]))  # root-relative, not pkgdir/lib.txt

    def test_order_sensitive_diffs_apply_only_in_dependency_order(self):
        good = uniontree.node_base(self.repo, self.sha, [
            {"id": "A", "diff": _ORD_A}, {"id": "B", "diff": _ORD_B}])
        self.assertTrue(good["ok"], good)
        self.assertEqual(self._show(good["sha"], "lib.txt"), "two\n")
        bad = uniontree.node_base(self.repo, self.sha, [
            {"id": "B", "diff": _ORD_B}, {"id": "A", "diff": _ORD_A}])
        self.assertEqual((bad["ok"], bad["failed"]["id"]), (False, "B"))

    def test_transitive_dependencies_are_all_applied(self):
        # A <- B <- C: C's base holds A's and B's output, in topological order.
        nodes = {"C": {"deps": ["B"]}, "B": {"deps": ["A"]}, "A": {"deps": []}}
        diffs = {"A": _DEP_A, "B": _DEP_B}
        order = plandag.transitive_deps(nodes, "C")
        self.assertEqual(order, ["A", "B"])
        res = uniontree.node_base(self.repo, self.sha,
                                  [{"id": d, "diff": diffs[d]} for d in order])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["deps"], ["A", "B"])
        self.assertIn("pkg/a.py", self._files(res["sha"]))
        self.assertIn("pkg/b.py", self._files(res["sha"]))
        wt = self._worktree_at(res["sha"], "wt-c")
        with open(os.path.join(wt, "pkg", "c.py"), "w", encoding="utf-8") as fh:
            fh.write("from pkg.b import DOUBLE\nQUAD = DOUBLE * 2\n")
        proc = subprocess.run([sys.executable, "-c",
                               "import sys, pkg.c; sys.stdout.write(str(pkg.c.QUAD))"],
                              cwd=wt, capture_output=True, text=True, check=False)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "28"), proc.stderr)

    def test_two_node_dependent_flow_end_to_end(self):
        # Node B imports a module node A created. B's worktree comes from its node base,
        # B's captured diff holds only B's scope, and INTEGRATE applies both onto the
        # ROOT baseline in dependency order.
        base = uniontree.node_base(self.repo, self.sha, [{"id": "A", "diff": _DEP_A}])
        self.assertTrue(base["ok"], base)
        wt = self._worktree_at(base["sha"], "wt-b")
        self.assertTrue(os.path.isfile(os.path.join(wt, "pkg", "a.py")))
        with open(os.path.join(wt, "pkg", "b.py"), "w", encoding="utf-8") as fh:
            fh.write("from pkg.a import VALUE\nDOUBLE = VALUE * 2\n")
        proc = subprocess.run([sys.executable, "-c",
                               "import sys, pkg.b; sys.stdout.write(str(pkg.b.DOUBLE))"],
                              cwd=wt, capture_output=True, text=True, check=False)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "14"), proc.stderr)

        b_diff = difftool.capture(base["sha"], ["pkg/b.py"], wt)
        self.assertIn("+++ b/pkg/b.py", b_diff)
        self.assertNotIn("pkg/a.py", b_diff)
        self.assertNotIn("pkg/__init__.py", b_diff)
        whole = difftool.capture_full(base["sha"], wt)
        self.assertNotIn("pkg/a.py", whole)  # A's output is base, not B's change

        nodes = {"B": {"deps": ["A"]}, "A": {"deps": []}}
        changes = [{"id": "B", "diff": b_diff}, {"id": "A", "diff": _DEP_A}]
        u = uniontree.apply_union(self.sha, changes, self.repo, "s-union", nodes=nodes)
        self.addCleanup(uniontree.cleanup, u["worktree"], self.repo, "s-union")
        self.addCleanup(shutil.rmtree, os.path.join(self.repo, ".atlas"), True)
        self.assertEqual((u["applied"], u["failed"]), (["A", "B"], []))
        proc = subprocess.run([sys.executable, "-c",
                               "import sys, pkg.b; sys.stdout.write(str(pkg.b.DOUBLE))"],
                              cwd=u["worktree"], capture_output=True, text=True, check=False)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "14"), proc.stderr)


class ApplyUnionOrderTest(_UnionRepo):
    """``apply_union(..., nodes=...)``: dependency order; byte-identical without deps."""

    def _apply(self, changes, **kw):
        res = uniontree.apply_union(self.sha, changes, self.repo, self.session, **kw)
        if res.get("worktree"):
            self._worktrees.append(res["worktree"])
        return res

    def test_dependent_change_listed_first_is_applied_after_its_dependency(self):
        changes = [{"id": "B", "diff": _ORD_B}, {"id": "A", "diff": _ORD_A}]
        nodes = {"B": {"deps": ["A"]}, "A": {"deps": []}}
        self.assertEqual(self._apply(changes)["failed"][0]["id"], "B")  # list order: fails
        uniontree.cleanup(self._worktrees.pop(), self.repo, self.session)
        res = self._apply(changes, nodes=nodes)
        self.assertEqual((res["applied"], res["failed"]), (["A", "B"], []))
        self.assertIn("+two", res["combined_diff"])

    def test_no_deps_is_byte_identical_to_the_unordered_call(self):
        changes = [{"id": "n2", "diff": _DIFF_B}, {"id": "n1", "diff": _DIFF_A}]
        plain = self._apply(changes)
        uniontree.cleanup(self._worktrees.pop(), self.repo, self.session)
        ordered = self._apply(changes, nodes={"n1": {"deps": []}, "n2": {"deps": []}})
        self.assertEqual(ordered, plain)
        self.assertEqual(ordered["applied"], ["n2", "n1"])

    def test_an_unorderable_dag_fails_every_change(self):
        res = self._apply([{"id": "a", "diff": _DIFF_A}],
                          nodes={"a": {"deps": ["b"]}, "b": {"deps": ["a"]}})
        self.assertIsNone(res["worktree"])
        self.assertEqual([f["id"] for f in res["failed"]], ["a"])
        self.assertIn("cycle", res["failed"][0]["reason"])


class EnsureNodeBaseTest(_NoIdentityRepo):
    """The node-base record in the node's run directory, and its re-use."""

    def setUp(self):
        super().setUp()
        self.base = os.path.join(self.tmp, ".atlas")
        self.root = ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        self.key = "s/tasks/b"
        self.deps = [{"id": "a", "diff": _DEP_A}]
        self.path = pathlib.Path(self.base, self.root, "tasks", "b", uniontree.NODE_BASE_ARTIFACT)

    def _ensure(self, deps=None):
        return uniontree.ensure_node_base(self.base, self.key, self.repo, self.sha,
                                          self.deps if deps is None else deps)

    def _record(self):
        return ctxstore.read_artifact(self.base, self.key, uniontree.NODE_BASE_ARTIFACT)

    def _forge(self, **fields):
        rec = dict(self._record(), **fields)
        ctxstore.write_artifact_confined(self.base, self.key, uniontree.NODE_BASE_ARTIFACT, rec)

    def _start_node(self, baseline_sha):
        ctxstore.start_run(self.base, self.key, {"intent": "b", "baseline_sha": baseline_sha})

    def test_records_the_base_and_its_inputs_in_the_node_run_dir(self):
        res = self._ensure()
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["reused"])
        self.assertTrue(self.path.is_file())
        rec = self._record()
        self.assertEqual(rec["node_base_sha"], res["sha"])
        self.assertEqual(rec["baseline_sha"], self.sha)
        self.assertTrue(rec["ok"])
        self.assertIsNone(rec["failed"])
        self.assertEqual([d["id"] for d in rec["deps"]], ["a"])
        self.assertRegex(rec["deps"][0]["diff_sha256"], r"\A[0-9a-f]{64}\Z")

    def test_second_call_reuses_the_record_after_a_matching_rebuild(self):
        first = self._ensure()
        recorded = self.path.read_bytes()
        with mock.patch.object(uniontree, "node_base", wraps=uniontree.node_base) as spy, \
                mock.patch.object(ctxstore, "write_artifact_confined",
                                  side_effect=AssertionError("record rewritten")):
            again = self._ensure()
        spy.assert_called_once()  # the record is checked against a rebuild, never trusted
        self.assertTrue(again["reused"])
        self.assertEqual((again["ok"], again["sha"], again["deps"]), (True, first["sha"], ["a"]))
        self.assertEqual(self.path.read_bytes(), recorded)

    def test_a_forged_record_with_matching_digests_is_never_reused(self):
        # S1: every input digest matches, and the named commit exists (it is the
        # baseline itself) - but it is not what those inputs build.
        honest = self._ensure()
        self._forge(node_base_sha=self.sha)
        res = self._ensure()
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["reused"])
        self.assertEqual(res["sha"], honest["sha"])
        self.assertEqual(self._record()["node_base_sha"], honest["sha"])

    def test_a_symlinked_record_is_refused_and_its_target_is_untouched(self):
        self._ensure()
        outside = pathlib.Path(self.tmp, "planted.json")
        outside.write_text(self.path.read_text(encoding="utf-8"), encoding="utf-8")
        self.path.unlink()
        self.path.symlink_to(outside)
        planted = outside.read_bytes()
        res = self._ensure()
        self.assertEqual((res["ok"], res["sha"], res["reused"]), (False, "", False))
        self.assertIsNone(res["failed"]["id"])
        self.assertIn("symlink", res["failed"]["reason"])
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(outside.read_bytes(), planted)

    def test_changed_inputs_are_rebuilt_never_reused(self):
        first = self._ensure()
        res = self._ensure([{"id": "a", "diff": _ORD_A}])
        self.assertFalse(res["reused"])
        self.assertNotEqual(res["sha"], first["sha"])
        self.assertEqual(self._record()["node_base_sha"], res["sha"])
        self.assertIn("lib.txt", self._files(res["sha"]))

    def test_a_recorded_commit_that_no_longer_exists_is_rebuilt(self):
        first = self._ensure()
        self._forge(node_base_sha="1" * 40)  # inputs match, object does not exist
        res = self._ensure()
        self.assertFalse(res["reused"])
        self.assertEqual(res["sha"], first["sha"])
        self.assertEqual(self._record()["node_base_sha"], first["sha"])

    def test_a_failure_is_recorded_and_never_reused(self):
        broken = [{"id": "a", "diff": _edit_line("base.txt", "nope", "x")}]
        res = self._ensure(broken)
        self.assertEqual((res["ok"], res["sha"], res["failed"]["id"]), (False, "", "a"))
        rec = self._record()
        self.assertEqual((rec["ok"], rec["node_base_sha"], rec["failed"]["id"]), (False, "", "a"))
        again = self._ensure(broken)
        self.assertFalse(again["ok"])
        self.assertFalse(again["reused"])

    def test_a_started_node_keeps_its_base_when_the_inputs_did_not_change(self):
        first = self._ensure()
        self._start_node(first["sha"])
        again = self._ensure()
        self.assertEqual((again["ok"], again["sha"], again["reused"]), (True, first["sha"], True))

    def test_changed_inputs_after_the_node_started_are_refused_not_overwritten(self):
        # C2: the node's frozen packet baseline_sha names the base it ran from, so the
        # record that audits it must never be rewritten to name another.
        first = self._ensure()
        self._start_node(first["sha"])
        recorded = self.path.read_bytes()
        res = self._ensure([{"id": "a", "diff": _ORD_A}])
        self.assertEqual((res["ok"], res["sha"], res["reused"]), (False, "", False))
        self.assertIsNone(res["failed"]["id"])
        self.assertIn(f"already started from {first['sha']}", res["failed"]["reason"])
        self.assertEqual(self.path.read_bytes(), recorded)
        # A dependency diff that no longer applies is still blamed on that dependency.
        res = self._ensure([{"id": "a", "diff": _edit_line("base.txt", "nope", "x")}])
        self.assertEqual((res["ok"], res["failed"]["id"]), (False, "a"))
        self.assertIn("already started", res["failed"]["reason"])
        self.assertEqual(self.path.read_bytes(), recorded)

    def test_a_node_started_from_a_forged_base_is_refused(self):
        self._ensure()
        self._forge(node_base_sha=self.sha)
        self._start_node(self.sha)
        res = self._ensure()
        self.assertFalse(res["ok"])
        self.assertIn(f"already started from {self.sha}", res["failed"]["reason"])
        self.assertEqual(self._record()["node_base_sha"], self.sha)  # left for the audit

    def test_no_dependencies_writes_nothing(self):
        res = self._ensure([])
        self.assertEqual((res["ok"], res["sha"], res["reused"]), (True, self.sha, False))
        with self.assertRaises(OSError):
            self._record()

    def test_an_unsafe_node_key_is_refused_and_nothing_is_written(self):
        for key in ("s", "s/tasks/../x", "../s/tasks/b", "s/other/b"):
            with self.subTest(key=key):
                res = uniontree.ensure_node_base(self.base, key, self.repo, self.sha, self.deps)
                self.assertFalse(res["ok"])
                self.assertIsNone(res["failed"]["id"])
        self.assertFalse(pathlib.Path(self.base, self.root, "tasks").exists())


class NodeBaseCliTest(_NoIdentityRepo):
    """``python3 -m scripts.uniontree node-base`` — the SKILL's one SCHEDULE command.

    The fixture is a real weave: the root records the baseline, ``a`` (no deps) ran
    from it, ``b`` ran from the node base the command built for it."""

    def setUp(self):
        super().setUp()
        self.base = os.path.join(self.tmp, ".atlas")
        self.root = ctxstore.start_run(
            self.base, "s", {"intent": "weave", "baseline_sha": self.sha}, machine="weave")
        self.dag = {
            "meta": {"gas_remaining": 9},
            "nodes": {"a": {"deps": []}, "b": {"deps": ["a"]}, "c": {"deps": ["b"]},
                      "free": {"deps": []}},
            "jobs": [{"job_id": "a#0", "node_id": "a", "state": "DONE"},
                     {"job_id": "b#0", "node_id": "b", "state": "DONE"},
                     {"job_id": "c#0", "node_id": "c", "state": "PENDING"},
                     {"job_id": "free#0", "node_id": "free", "state": "PENDING"}],
        }
        self._write_dag()
        self._done("a", _DEP_A, self.sha)
        rc, out, _ = self._node_base("b")
        self.assertEqual(rc, 0, out)
        self.b_base = out["sha"]
        self._done("b", _DEP_B, self.b_base)

    def _write_dag(self):
        ctxstore.write_artifact_atomic(self.base, "s", "plan.dag.json", self.dag)

    def _done(self, node, diff, baseline_sha):
        ctxstore.start_run(self.base, f"s/tasks/{node}",
                           {"intent": node, "baseline_sha": baseline_sha})
        ctxstore.write_artifact(self.base, f"s/tasks/{node}", "diff.patch", diff)

    def _set_baseline(self, node, sha):
        path = pathlib.Path(ctxstore.run_dir(self.base, f"s/tasks/{node}"), "state.json")
        state = json.loads(path.read_text(encoding="utf-8"))
        state["baseline_sha"] = sha
        path.write_text(json.dumps(state), encoding="utf-8")

    def _main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = uniontree.main(list(args))
        return rc, out.getvalue(), err.getvalue()

    def _node_base(self, node, session="s"):
        rc, out, err = self._main("node-base", self.base, session, node, self.repo)
        self.assertEqual(out.count("\n"), 1, out)
        return rc, json.loads(out), err

    def _move_head(self, *files):
        """Commit on top of the baseline: HEAD moves after the weave recorded it."""
        for rel, text in files:
            path = pathlib.Path(self.repo, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "-c", "user.name=fixture", "-c", "user.email=f@f",
             "commit", "-q", "-m", "moved")
        head = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.assertNotEqual(head, self.sha)
        return head

    def test_builds_the_transitive_base_and_prints_one_json_line(self):
        rc, out, _ = self._node_base("c")
        self.assertEqual(rc, 0, out)
        self.assertEqual((out["ok"], out["deps"], out["reused"], out["failed"], out["defect"]),
                         (True, ["a", "b"], False, None, None))
        self.assertEqual((out["node_id"], out["baseline_sha"]), ("c", self.sha))
        self.assertIn("pkg/b.py", self._files(out["sha"]))
        rec = pathlib.Path(ctxstore.run_dir(self.base, "s/tasks/c"), uniontree.NODE_BASE_ARTIFACT)
        self.assertEqual(json.loads(rec.read_text(encoding="utf-8"))["node_base_sha"], out["sha"])
        rc, again, _ = self._node_base("c")
        self.assertEqual((rc, again["sha"], again["reused"]), (0, out["sha"], True))

    def test_the_commit_names_the_weave_not_presnap(self):
        _rc, out, _ = self._node_base("c")
        who = _git(self.repo, "log", "-1", "--format=%an <%ae>|%cn <%ce>", out["sha"]).stdout
        self.assertEqual(who.strip(), "atlas-weave <atlas-weave@localhost>|"
                                      "atlas-weave <atlas-weave@localhost>")

    def test_a_node_without_deps_gets_the_weave_baseline_and_no_record(self):
        rc, out, _ = self._node_base("free")
        self.assertEqual((rc, out["ok"], out["sha"], out["deps"]), (0, True, self.sha, []))
        self.assertFalse(pathlib.Path(ctxstore.run_dir(self.base, "s/tasks/free"),
                                      uniontree.NODE_BASE_ARTIFACT).exists())

    def test_the_base_comes_from_the_recorded_baseline_after_head_moves(self):
        # C1: a commit lands between a's run and c's base build (e.g. between sessions,
        # then a resume) and it even touches a's file. The base is still the RECORDED
        # weave baseline plus a's and b's diffs - never the new HEAD.
        head = self._move_head(("pkg/a.py", "VALUE = 99\n"), ("other.txt", "x\n"))
        for node, deps in (("free", []), ("c", ["a", "b"])):
            with self.subTest(node=node):
                rc, out, _ = self._node_base(node)
                self.assertEqual((rc, out["ok"], out["deps"]), (0, True, deps), out)
                self.assertEqual(out["baseline_sha"], self.sha)
                self.assertNotEqual(out["sha"], head)
        self.assertEqual(_git(self.repo, "rev-parse", out["sha"] + "^").stdout.strip(), self.sha)
        self.assertEqual(self._show(out["sha"], "pkg/a.py"), "VALUE = 7\n")
        self.assertNotIn("other.txt", self._files(out["sha"]))

    def test_a_dependency_that_ran_from_another_baseline_fails_with_its_name(self):
        head = self._move_head(("other.txt", "x\n"))
        self._set_baseline("a", head)  # a's diff was captured against HEAD, not the record
        rc, out, _ = self._node_base("c")
        self.assertEqual((rc, out["ok"], out["sha"], out["failed"]["id"]), (1, False, "", "a"))
        self.assertIn(f"dependency a ran from baseline '{head}'", out["failed"]["reason"])
        self.assertIn("the weave baseline", out["failed"]["reason"])
        self.assertEqual(out["defect"]["id"], "node-base-failed:c")
        self.assertFalse(pathlib.Path(ctxstore.run_dir(self.base, "s/tasks/c"),
                                      uniontree.NODE_BASE_ARTIFACT).exists())

    def test_a_dependency_with_deps_must_have_run_from_its_own_node_base(self):
        self._set_baseline("b", self.sha)  # the weave baseline, not b's node base
        rc, out, _ = self._node_base("c")
        self.assertEqual((rc, out["failed"]["id"]), (1, "b"))
        self.assertIn(f"not its recorded node base {self.b_base}", out["failed"]["reason"])
        self._set_baseline("b", self.b_base)
        os.unlink(pathlib.Path(ctxstore.run_dir(self.base, "s/tasks/b"),
                               uniontree.NODE_BASE_ARTIFACT))
        rc, out, _ = self._node_base("c")
        self.assertEqual((rc, out["failed"]["id"]), (1, "b"))
        self.assertIn("node base record of dependency b", out["failed"]["reason"])

    def test_a_dependency_whose_own_base_no_longer_matches_the_diffs_applied_now_fails(self):
        # #69 b C1: a's diff.patch is rewritten after b's base was built from it (a reaped
        # first attempt of a writing late). b's record and state still agree with each
        # other, but b's diff was verified against baseline + a(old): c's base must not
        # become baseline + a(new) + b.
        ctxstore.write_artifact(self.base, "s/tasks/a", "diff.patch",
                                _new_file("pkg/__init__.py", "") + _new_file("pkg/a.py", "VALUE = 8"))
        rc, out, _ = self._node_base("c")
        self.assertEqual((rc, out["ok"], out["sha"], out["failed"]["id"]), (1, False, "", "b"))
        self.assertIn(f"dependency b's recorded node base {self.b_base}", out["failed"]["reason"])
        self.assertIn("verified by rebuild", out["failed"]["reason"])
        self.assertEqual(out["defect"]["id"], "node-base-failed:c")
        self.assertFalse(pathlib.Path(ctxstore.run_dir(self.base, "s/tasks/c"),
                                      uniontree.NODE_BASE_ARTIFACT).exists())

    def test_a_dependency_with_deps_is_checked_against_a_rebuild_on_the_honest_chain(self):
        with mock.patch.object(uniontree, "node_base", wraps=uniontree.node_base) as spy:
            rc, out, _ = self._node_base("c")
        self.assertEqual((rc, out["ok"], out["deps"]), (0, True, ["a", "b"]), out)
        # b's expected base (baseline + a) is rebuilt from the diff applied now, then c's
        self.assertEqual([[ch["id"] for ch in call.args[2]] for call in spy.call_args_list],
                         [["a"], ["a", "b"]])
        self.assertEqual(spy.call_args_list[0].args[1], self.sha)

    def test_a_root_without_a_recorded_baseline_fails_and_never_guesses(self):
        old = ctxstore.start_run(self.base, "old", {"intent": "weave"}, machine="weave")
        ctxstore.write_artifact_atomic(self.base, "old", "plan.dag.json", self.dag)
        with mock.patch.object(uniontree, "_run", side_effect=AssertionError("git ran")):
            rc, out, _ = self._node_base("free", session="old")
        self.assertEqual((rc, out["ok"], out["sha"], out["baseline_sha"]), (1, False, "", ""))
        self.assertIsNone(out["failed"]["id"])
        self.assertIn("records no baseline_sha", out["failed"]["reason"])
        self.assertEqual(out["defect"]["id"], "node-base-failed:free")
        with self.assertRaisesRegex(ValueError, "never built on a re-derived HEAD"):
            uniontree.weave_baseline(self.base, "old")
        self.assertEqual(uniontree.weave_baseline(self.base, "s"), self.sha)
        self.assertNotEqual(old, self.root)

    def test_a_dependency_that_does_not_apply_fails_with_a_named_defect(self):
        ctxstore.write_artifact(self.base, "s/tasks/b", "diff.patch",
                                _edit_line("base.txt", "nope", "x"))
        rc, out, _ = self._node_base("c")
        self.assertEqual(rc, 1)
        self.assertEqual((out["ok"], out["sha"], out["failed"]["id"]), (False, "", "b"))
        self.assertEqual(out["defect"]["id"], "node-base-failed:c")
        self.assertEqual((out["defect"]["category"], out["defect"]["severity"]),
                         ("CORRECTNESS", "CRITICAL"))
        self.assertIn("dependency b", out["defect"]["fix"])

    def test_a_dependency_that_is_not_done_is_refused(self):
        self.dag["jobs"][1]["state"] = "FAILED"
        self._write_dag()
        rc, out, _ = self._node_base("c")
        self.assertEqual((rc, out["failed"]["id"]), (1, "b"))
        self.assertIn("not DONE", out["failed"]["reason"])

    def test_a_missing_or_symlinked_dependency_diff_is_refused(self):
        diff = pathlib.Path(ctxstore.run_dir(self.base, "s/tasks/a"), "diff.patch")
        planted = pathlib.Path(self.tmp, "planted.patch")
        planted.write_text(_DEP_A, encoding="utf-8")
        diff.unlink()
        diff.symlink_to(planted)
        rc, out, _ = self._node_base("c")
        self.assertEqual((rc, out["failed"]["id"]), (1, "a"))
        self.assertIn("symlink", out["failed"]["reason"])
        diff.unlink()
        rc, out, _ = self._node_base("c")
        self.assertEqual((rc, out["failed"]["id"]), (1, "a"))
        self.assertIn("diff.patch", out["failed"]["reason"])
        if hasattr(os, "mkfifo"):  # a planted FIFO is refused, never waited on
            os.mkfifo(diff)
            rc, out, _ = self._node_base("c")
            self.assertEqual((rc, out["failed"]["id"]), (1, "a"))
            self.assertIn("not a regular file", out["failed"]["reason"])

    def test_unknown_or_unsafe_node_and_missing_state_or_dag_fail(self):
        for node in ("ghost", "../x", "$(id)"):
            with self.subTest(node=node):
                rc, out, _ = self._node_base(node)
                self.assertEqual((rc, out["ok"], out["failed"]["id"]), (1, False, None))
        rc, out, _ = self._main("node-base", os.path.join(self.tmp, "nobase"), "s", "c", self.repo)
        self.assertEqual(rc, 1)
        self.assertIn("weave root run's state", json.loads(out)["failed"]["reason"])
        os.unlink(pathlib.Path(ctxstore.run_dir(self.base, "s"), "plan.dag.json"))
        rc, out, _ = self._node_base("c")
        self.assertEqual(rc, 1)
        self.assertIn("plan.dag.json", out["failed"]["reason"])

    def test_usage_errors_exit_2(self):
        for argv in ([], ["node-base"], ["node-base", "a", "b"], ["other", "1", "2", "3"],
                     ["node-base", "a", "b", "c", "d", "e"]):
            with self.subTest(argv=argv):
                rc, out, err = self._main(*argv)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("usage: uniontree node-base", err)


class WeaveSkillWiresNodeBases(unittest.TestCase):
    """#69 (b): the rendered atlas-weave SKILL records the weave baseline once and
    builds every node base and the union on it, on every host."""

    CLAUDE_LIKE = 'python3 -m scripts.uniontree node-base .atlas "${SESSION}" <node_id>`'
    HOSTS = {
        "skills/atlas-weave/SKILL.md": CLAUDE_LIKE,
        "runtimes/opencode/skill/atlas-weave/SKILL.md": CLAUDE_LIKE,
        "runtimes/codex/skill/atlas-weave/SKILL.md": (
            'core --run-id "<run-id>" -- -m scripts.uniontree node-base .atlas "<run-id>" '
            '<node_id>`'),
        "dist/antigravity/skills/atlas-weave/references/"
        "06-schedule-drain-the-pool-flat-w-3-repeats-per.md": CLAUDE_LIKE,
    }
    SKILLS = ("skills/atlas-weave/SKILL.md", "runtimes/opencode/skill/atlas-weave/SKILL.md",
              "runtimes/codex/skill/atlas-weave/SKILL.md")
    WEAVE_BASELINE = 'uniontree.weave_baseline(".atlas", "${SESSION}")'
    RECORDED_BASELINE = 'uniontree.recorded_baseline(".atlas", "${SESSION}")'

    @staticmethod
    def _flat(rel: str) -> str:
        return " ".join((_ROOT / rel).read_text(encoding="utf-8").split())

    @staticmethod
    def _between(text: str, start: str, end: str) -> str:
        return text[text.index(start):text.index(end)]

    def test_schedule_builds_the_node_base_before_the_node_is_dispatched(self):
        for rel, cmd in self.HOSTS.items():
            with self.subTest(skill=rel):
                text = (_ROOT / rel).read_text(encoding="utf-8")
                step4 = self._between(text, "4. **Spawn the node runs",
                                      "5. **Collect thin receipts")
                flat = " ".join(step4.split())
                self.assertIn(cmd, step4)
                self.assertNotIn("<baseline_sha>", step4)  # no free sha to pass (C1)
                self.assertLess(step4.index(cmd),
                                step4.index("dispatch its node as an inner atlas"))
                for pin in (
                        "A node with `deps` must start from a tree that already holds its "
                        "dependencies' output",
                        "There is no sha to pass: it builds on the weave baseline the root "
                        "recorded at DECOMPOSED",
                        "Each dependency must have run from the tree its diff is relative to",
                        "or the command refuses it by name",
                        "The record is verified by rebuild, never trusted: the base is rebuilt "
                        "on every call, and a resume re-uses that record when a rebuild gives "
                        "the same sha",
                        "its own recorded node base for one with deps, which the dependency "
                        "diffs applied now must still build",
                        "fail the node instead of rewriting the record",
                        "it is the node packet's `baseline_sha`",
                        "A node without `deps` skips the command and keeps the weave baseline "
                        "exactly as before: its packet's `baseline_sha` is the root's recorded "
                        "`baseline_sha` as it is, `\"\"` included for a target that is not a git "
                        f"repository (`{self.RECORDED_BASELINE}` — never `weave_baseline`, which "
                        "refuses `\"\"`), never a fresh `git rev-parse HEAD`",
                        "do NOT spawn that node",
                        '`status` `"base_failed"`, so `apply_receipt` marks its job FAILED',
                        "its dependents are never ready and never dispatched",
                        "`node-base-failed:<node_id>`",
                        "`.atlas/<run_id>/tasks/<node_id>/node_base.json`"):
                    self.assertIn(pin, flat)
                self.assertNotRegex(step4, r"[`](node_base\.json|diff\.patch)")
                # C2: the no-deps node never calls the function that refuses `""`
                no_deps = flat[flat.index("A node without `deps` skips the command"):]
                no_deps = no_deps[:no_deps.index("**Any other exit:**")]
                self.assertNotIn(self.WEAVE_BASELINE, no_deps)

    def test_decomposed_records_the_weave_baseline_once_before_start_run(self):
        for rel in self.SKILLS:
            with self.subTest(skill=rel):
                text = self._flat(rel)
                dec = self._between(text, "### DECOMPOSED", "### BUDGETED")
                record = dec.index("Before `start_run`, run `git rev-parse --verify HEAD` in the "
                                   "target and put the printed sha in the packet as `baseline_sha`")
                self.assertLess(record, dec.index('ctxstore.start_run(".atlas","${SESSION}", '
                                                  'packet, machine="weave")'))
                self.assertIn(self.WEAVE_BASELINE, dec)
                self.assertIn("never re-derives it", dec)
                self.assertIn("start a new weave rather than supply a sha", dec)
                self.assertIn("verify_cmd, test_glob, baseline_sha}", text)

    def test_receipt_mapping_names_every_outcome_exactly_once(self):
        for rel in self.SKILLS:
            with self.subTest(skill=rel):
                step5 = self._between(self._flat(rel), "5. **Collect thin receipts",
                                      "6. **Reap the dead")
                for outcome in ('completed → `"ok"`', 'lease-expired/no-return → `"timeout"`',
                                'stopped awaiting input (headless gate exit 3) → '
                                '`"awaiting_input"`',
                                'node base not built (step 4) → `"base_failed"`'):
                    self.assertEqual(step5.count(outcome), 1, outcome)

    def test_integrate_applies_onto_the_recorded_root_baseline_in_dependency_order(self):
        for rel in self.SKILLS:
            with self.subTest(skill=rel):
                integrate = self._between(self._flat(rel), "### INTEGRATE", "### AGGREGATE")
                self.assertIn('uniontree.apply_union(baseline_sha, changes, ".", "${SESSION}", '
                              'nodes=dag["nodes"])', integrate)
                self.assertIn(f"where `baseline_sha = {self.WEAVE_BASELINE}`", integrate)
                self.assertIn("onto the ROOT baseline (the weave baseline, never a node base)",
                              integrate)
                self.assertIn("`plandag.order_changes`", integrate)

    def test_integrate_folds_a_missing_baseline_into_a_blocking_apply_defect(self):
        # #69 b C2: a non-git target records `""`, which weave_baseline refuses; INTEGRATE
        # must fold that into the floor and reach OUTPUT, never stop before it.
        for rel in self.SKILLS:
            with self.subTest(skill=rel):
                integrate = self._between(self._flat(rel), "### INTEGRATE", "### AGGREGATE")
                self.assertNotIn("stop and report", integrate)
                for pin in ("**No recorded baseline is a blocking apply defect, not a stop.**",
                            "Do NOT stop before OUTPUT",
                            '`apply_defects = integrate.baseline_unresolved("union", <its '
                            'message>)` — the blocking `baseline-sha-unresolved` defect',
                            "so the run ends FAIL with its `final_status` recorded"):
                    self.assertIn(pin, integrate)
                self.assertLess(integrate.index("baseline_unresolved"),
                                integrate.index("integrate.integration_verdict("))
                dec = self._between(self._flat(rel), "### DECOMPOSED", "### BUDGETED")
                self.assertIn("a node without deps still starts from the recorded `\"\"`", dec)

    def test_the_skill_names_the_defect_id_the_code_raises(self):
        from scripts import integrate as integrate_mod
        self.assertEqual(integrate_mod.baseline_unresolved("union")[0]["id"],
                         "baseline-sha-unresolved")
        self.assertEqual(integrate_mod.BASELINE_UNRESOLVED_ID, "baseline-sha-unresolved")

    def test_the_antigravity_runtime_skill_builds_bases_on_the_recorded_baseline(self):
        text = self._flat("runtimes/antigravity/skill/atlas-weave/SKILL.md")
        self.assertIn("run `git rev-parse --verify HEAD` once, here, and record it", text)
        cmd = "`python3 -m scripts.uniontree node-base .atlas <run_id> <node_id>`"
        self.assertLess(text.index(cmd),
                        text.index("create an isolated worktree branch and dispatch:"))
        self.assertIn('`uniontree.apply_union(..., nodes=dag["nodes"])`, which applies them onto '
                      "the recorded weave baseline in dependency order", text)
        self.assertIn("The base record is verified by rebuild on every call", text)
        self.assertIn('uses the recorded weave baseline as it is, `""` included', text)
        self.assertIn('integrate.baseline_unresolved("union", <reason>)', text)


if __name__ == "__main__":
    unittest.main()
