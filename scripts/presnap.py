"""H2 — snapshot the coder's *own* changes instead of guessing them from HEAD.

THE DEFECT. `difftool` answers "what differs from `baseline_sha`?", where
`baseline_sha` is the target's git HEAD at INIT. In a clean tree that is the same
question as "what did the coder change?". In a tree the user was working in, it is
not: every file they had modified, staged or left untracked differs from HEAD too,
and `floorsynth.out_of_scope_defects` attributes all of it to the coder. Measured
live in `docs/superpowers/plans/2026-07-27-honest-red-workstream.md` §3 — four
ordinary dirty paths produced **3 blocking HIGH** and an `UNVERIFIED` run on a tree
where nobody did anything wrong.

THE REMEDY, and the two cheaper ones that were measured and rejected first (the
full challenge is §11 of the 2026-09-12 defect-closure plan):

* `git stash create` -- captures modified TRACKED files and **not untracked ones**.
  H2's measured case is untracked files, so it does not address the defect at all.
* one snapshot used as the diff BASELINE -- `git diff <snapshot>` reports every
  untracked file in the snapshot as a DELETION, because they exist in the snapshot
  commit and are untracked in the worktree. It manufactures new findings.
* **two snapshots and `git diff-tree` between them** -- what this module does.
  Untracked files appear on both sides, so they cancel; the coder's additions,
  modifications and DELETIONS all survive, including the out-of-scope deletion
  that A6 proved is the one this predicate must never miss.

HOW A SNAPSHOT IS TAKEN. A **temporary index**: `GIT_INDEX_FILE=<temp> git
read-tree HEAD`, then `git add -A .`, then `write-tree` and `commit-tree`. The
user's real index is never opened and their working tree is never touched --
verified by test, because a review tool that mutated the tree under review would
be a far worse defect than the one it fixes. Objects land unreferenced in
`.git/objects`, where `git gc` keeps them for two weeks by default: far longer
than a run, and nothing to clean up.

RETURN-CODE DISCIPLINE, inherited from `difftool` and load-bearing here. Every
step is judged by its exit status, NEVER by the shape of its output. `git stash
create` on a clean tree exits 0 with empty stdout, and `git rev-parse` of an absent
sha exits 128 with empty stdout: a caller that read emptiness as "nothing changed"
would call both of those a clean tree and return a FALSE GREEN. Any failure at any
step returns ``None``, and ``None`` means the caller uses the existing `difftool`
path unchanged -- this module can only ever *narrow* a finding set, never
substitute different evidence for it.

WHAT THIS DOES NOT DO (T4-F8, unchanged and stated rather than implied). The coder
runs at uid 0 with `Bash`, so it can write into `.git/objects` and into the
`.atlas/` record naming the snapshot. This raises forgery from "edit a JSON file"
to "forge a git object graph and the record that names it". That is a cost
increase, not a boundary, and no boundary is available at uid 0 without a key
store. The H2 plan's residual stands.
"""
from __future__ import annotations

import os
import subprocess
import tempfile

from scripts.difftool import _SHA, _is_git_repo, _run

#: Message on the snapshot commits. Never parsed — a commit is addressed by sha —
#: but it is what a user sees if one ever surfaces in `git fsck` output, so it says
#: where it came from.
_SNAPSHOT_MESSAGE = "atlas: working-tree snapshot (unreferenced; safe to gc)"


def _head(cwd: str) -> str | None:
    """The resolved HEAD sha, or ``None`` when there is no commit yet.

    An empty repository is a supported target: `read-tree --empty` and a parentless
    `commit-tree` both work, so "no HEAD" is a shape, not a failure.
    """
    out, rc = _run(["rev-parse", "--verify", "--quiet", "HEAD"], cwd)
    if rc != 0:
        return None
    sha = out.strip()
    return sha if _SHA.fullmatch(sha) else None


def snapshot(review_root: str) -> str | None:
    """A commit sha capturing ``review_root``'s complete working state, or ``None``.

    ``None`` on anything unexpected — not a git repo, a git failure at any step, a
    sha that does not look like one. The caller falls back to the existing
    `difftool` path, which is exactly today's behaviour.
    """
    if not _is_git_repo(review_root):
        return None

    head = _head(review_root)
    index_fd, index_path = tempfile.mkstemp(prefix="atlas-presnap-", suffix=".index")
    os.close(index_fd)
    # mkstemp created the file; git wants to create it itself, and an existing
    # zero-byte file is not a valid index.
    os.unlink(index_path)
    env = dict(os.environ, GIT_INDEX_FILE=index_path)
    try:
        seed = ["read-tree", head] if head else ["read-tree", "--empty"]
        for argv in (seed, ["add", "-A", "."]):
            if _run_with_index(argv, review_root, env)[1] != 0:
                return None

        out, rc = _run_with_index(["write-tree"], review_root, env)
        if rc != 0:
            return None
        tree = out.strip()
        if not _SHA.fullmatch(tree):
            return None

        argv = ["commit-tree", tree, "-m", _SNAPSHOT_MESSAGE]
        if head:
            argv[2:2] = ["-p", head]
        out, rc = _run_with_index(argv, review_root, env)
        if rc != 0:
            return None
        commit = out.strip()
        return commit if _SHA.fullmatch(commit) else None
    finally:
        # The temp index is ours alone; leaving it behind would leak one file per
        # run into the system temp directory.
        try:
            os.unlink(index_path)
        except OSError:
            pass


def _run_with_index(argv: list[str], cwd: str, env: dict) -> tuple[str, int]:
    """`difftool._run` with a caller-supplied environment.

    Kept as a thin wrapper rather than a second implementation: `_run`'s
    `--no-pager`, its `text=True` decoding and its 127 sentinel for a missing git
    binary are all hardening this module must not fork.
    """
    try:
        proc = subprocess.run(
            ["git", "--no-pager", *argv],
            cwd=cwd, env=env, capture_output=True, text=True, check=False,
        )
    except (FileNotFoundError, OSError):
        return "", 127
    return proc.stdout, proc.returncode


def changed(before: str, after: str, review_root: str) -> list[str] | None:
    """Paths that differ between two snapshots, or ``None`` if git refused.

    ``None`` and ``[]`` are different answers and must stay so: ``[]`` means the
    coder changed nothing, which is itself a blocking finding
    (`floorsynth.empty_diff_defect`), while ``None`` means this module produced no
    evidence and the caller must use the existing path. Collapsing them would turn
    a git failure into a silent "the coder changed nothing".
    """
    if not (_SHA.fullmatch(before or "") and _SHA.fullmatch(after or "")):
        return None
    out, rc = _run(["diff-tree", "-r", "--name-only", "--no-commit-id",
                    "--end-of-options", before, after], review_root)
    if rc != 0:
        return None
    return [line for line in out.splitlines() if line.strip()]


def patch(before: str, after: str, review_root: str, scope_paths=None) -> str | None:
    """The unified diff between two snapshots, or ``None`` if git refused."""
    if not (_SHA.fullmatch(before or "") and _SHA.fullmatch(after or "")):
        return None
    argv = ["diff-tree", "-r", "-p", "--no-commit-id",
            "--end-of-options", before, after]
    if scope_paths:
        argv += ["--", *scope_paths]
    out, rc = _run(argv, review_root)
    return out if rc == 0 else None
