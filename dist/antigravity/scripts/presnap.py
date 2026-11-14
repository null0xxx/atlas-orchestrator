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

import contextlib
import hashlib
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator

from scripts import ctxstore
from scripts.difftool import _SHA, _is_git_repo, _run

#: Message on the snapshot commits. Never parsed — a commit is addressed by sha —
#: but it is what a user sees if one ever surfaces in `git fsck` output, so it says
#: where it came from.
_SNAPSHOT_MESSAGE = "atlas: working-tree snapshot (unreferenced; safe to gc)"

def git_identity(component: str) -> dict[str, str]:
    """The fixed author/committer env for one atlas component's unreferenced commits.

    ``atlas-<component>`` / ``atlas-<component>@localhost`` for both roles, so a commit
    that surfaces in `git fsck` names the component that wrote it. `commit-tree`
    refuses to run without an author/committer, and a HOME with no user.name/email —
    the acceptance VM, CI images, fresh containers — is ordinary (P3, B10 diagnosis).
    The commits are unreferenced, so the identity is a label, not a claim.
    """
    name = f"atlas-{component}"
    return {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": f"{name}@localhost",
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": f"{name}@localhost",
    }


#: The fixed identity on the snapshot commits (P3, B10 diagnosis): measured on a HOME
#: with no git identity, `snapshot()` returned None in all four runs without it. It
#: reaches ONLY the git calls `snapshot` makes under `temp_index_env`, never the
#: user's config or the target's build.
_SNAPSHOT_IDENTITY: dict[str, str] = git_identity("presnap")


@contextlib.contextmanager
def temp_index_env(identity: dict[str, str], prefix: str,
                   date: str | None = None) -> Iterator[dict[str, str]]:
    """An environment for git calls that build a commit on a private temporary index.

    Yields ``os.environ`` plus ``GIT_INDEX_FILE`` (``index`` inside a fresh directory
    from `tempfile.mkdtemp`, mode 0700, so no other local user can name or pre-create
    the index or its ``.lock``), ``identity`` and — when ``date`` is given — fixed
    ``GIT_AUTHOR_DATE``/``GIT_COMMITTER_DATE``, which make the same inputs give the same
    commit sha. The env reaches only the calls the caller passes it to, so the user's
    index, config and working tree are never touched. git creates the index itself
    (an existing zero-byte file is not a valid index); the directory and everything
    git left in it are removed on exit, success or failure.
    """
    tmpdir = tempfile.mkdtemp(prefix=prefix)
    env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmpdir, "index"), **identity)
    if date is not None:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    try:
        yield env
    finally:
        # The temp index is ours alone; leaving it behind would leak one directory
        # per call into the system temp directory.
        shutil.rmtree(tmpdir, ignore_errors=True)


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
    with temp_index_env(_SNAPSHOT_IDENTITY, "atlas-presnap-") as env:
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


def recorded_before(base_dir: str, run_id: str) -> tuple[str, dict | None]:
    """CODED's pre-coder record: ``(snapshot sha or "", digest map or None)``.

    The ONE read of ``presnap_before`` / ``presnap_files_before.json`` (P3). Either
    artifact may legitimately be absent — a fresh run before CODED has written
    neither, and the git lane never writes the digest map — and an unreadable or
    non-map record is no record. Both collapse to "no evidence" (``""`` / ``None``),
    which sends Step 2a down the documented original `difftool` path; measured in the
    B10 VM, the unguarded read crashed there with FileNotFoundError instead.
    """
    try:
        sha = ctxstore.read_artifact(base_dir, run_id, "presnap_before")
    except (OSError, ValueError):
        sha = ""
    try:
        files = ctxstore.read_artifact(base_dir, run_id, "presnap_files_before.json")
    except (OSError, ValueError):
        files = None
    return ((sha or "").strip() if isinstance(sha, str) else "",
            files if isinstance(files, dict) else None)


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


# ---------------------------------------------------------------------------
# R4 — the same question where git cannot be asked.
#
# THE MEASURED HOLE. In a NON-git `review_root` (the documented sandbox/fixture
# lane) `difftool.git_tree_has_baseline` is False, so `full_paths_pre_build` is
# `[]`, so `out_of_scope_defects` returns `[]` — and the reviewed diff is
# scope-restricted, so it does not contain the file either. Executed:
#
#     sandbox review_root, scope=["src"], coder writes ./danger.py
#       full_paths_pre_build  -> []
#       out_of_scope_defects  -> []
#       danger.py in diff?    -> False
#       runcheck              -> runs the build in review_root, executing it
#
# A file the coder wrote is EXECUTED and seen by no lens and no predicate. That
# is THE ONE GUARANTEE broken, and it is why R4's "cheap variant" — decoupling
# scope-for-review from scope-for-writing — was disqualified: decoupling widens
# the hole rather than closing it. The answer is not to decouple the two scopes,
# it is to make the WHOLE-TREE change set observable in this lane too.
#
# Digest, not mtime: mtime is forgeable by a touch and equal-mtime edits are
# ordinary. Mode travels with content because a chmod +x on an existing file is a
# real change that content hashing alone would miss.
#
# THE SAME T4-F8 RESIDUAL AS THE GIT FORM, and no more: the coder can rewrite the
# recorded snapshot. Forgery cost rises; no boundary is created. At uid 0 none is
# available without a key store.
# ---------------------------------------------------------------------------

#: The only two directories excluded from the walk, each because it is provably
#: not the coder's work: `.git` is git's own object store, `.atlas` is this run's
#: own ledger. NOTHING else is excluded -- not `node_modules`, not `__pycache__`.
#: A coder that wrote into one of those would be doing something worth a finding,
#: and an exclusion list that grew for convenience would become the blind spot
#: this function exists to remove.
FS_SKIP_DIRS: frozenset[str] = frozenset({".git", ".atlas"})

#: Recorded in place of a digest for a path that could not be read. It is a VALUE,
#: never an omission: a file that vanishes from the map between snapshots reads as
#: a deletion, so silently dropping an unreadable file would report the coder as
#: having deleted it. Two unreadable snapshots of the same path compare equal.
FS_UNREADABLE = "<unreadable>"


def snapshot_files(review_root: str) -> dict[str, str] | None:
    """``{relative path: content-and-mode digest}`` for a tree, or ``None``.

    Works with or without git; the SKILL uses it only where git cannot answer.
    Symlinks are recorded by their TARGET and never followed -- following one
    could leave `review_root` entirely, or loop.
    """
    root = os.path.realpath(review_root)
    if not os.path.isdir(root):
        return None
    digests: dict[str, str] = {}
    try:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in FS_SKIP_DIRS]
            for name in filenames:
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root)
                digests[rel] = _file_digest(full)
    except OSError:
        return None
    return digests


def _file_digest(full: str) -> str:
    """A digest over content and the executable bit, or ``FS_UNREADABLE``."""
    try:
        stat = os.lstat(full)
        if os.path.islink(full):
            return "link:" + hashlib.sha256(
                os.readlink(full).encode("utf-8", "surrogateescape")).hexdigest()
        with open(full, "rb") as handle:
            digest = hashlib.sha256()
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return "%s:%d" % (digest.hexdigest(), stat.st_mode & 0o111)
    except OSError:
        return FS_UNREADABLE


def changed_files_between(before, after) -> list[str] | None:
    """Paths added, removed or altered between two ``snapshot_files`` maps.

    ``None`` when either side is missing, for the same reason as :func:`changed`:
    "no evidence" and "no changes" are different answers and must not collapse.
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    return sorted({rel for rel in set(before) | set(after)
                   if before.get(rel) != after.get(rel)})
