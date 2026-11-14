"""Deterministic diff capture — the single diff source for every lens.

The verification harness must review exactly one, reproducible diff of the
change under review. This module produces it deterministically and, crucially,
**shows brand-new files** — the most common coder output — which a plain
``git diff <baseline> -- <paths>`` omits entirely (untracked files never appear
in a tracked diff) and which, with an empty baseline in a non-git tree, git
would even mis-render as a bogus pairwise ``a/x -> b/y`` rename.

Strategy (per scope path, so multiple paths can never be compared against each
other):

* **git repo, tracked at the baseline** -> ``git diff <baseline> -- <path>``
  (real modification / deletion, restricted to scope).
* **git repo, staged (`git add`-ed) but absent at the baseline** -> discovered
  via ``git diff --cached --name-only`` and rendered via that same
  ``git diff <baseline> -- <path>`` (which natively renders a baseline-absent
  path as a full new-file addition). Neither of the other two channels sees
  this file: it is not "tracked at the baseline" (it postdates it) and it is
  not "untracked" (``git ls-files --others`` excludes indexed paths) — without
  this channel a genuine in-scope change staged mid-run was invisible to
  review.
* **git repo, untracked (new) in scope** -> discovered via
  ``git ls-files --others`` and rendered as a full new-file diff.
* **non-git tree** -> each in-scope file rendered as a full new-file diff via
  ``git diff --no-index /dev/null <file>`` (directories are walked).

All formatting is pinned (``--no-color``/``--no-ext-diff``/``--no-pager``) so the
same tree state always yields byte-identical output, and every failure mode
(no git, non-repo, unresolved baseline, missing file) degrades to "no diff",
never an exception. The working tree and index are never mutated.

Baseline contract (SEC-2 / plan VIP-A2): ``baseline_sha`` reaches git in a
REVISION slot, and **git parses options anywhere before ``--``** — so a value
beginning with ``-`` is an option, not a revision. Measured at ``9b41010``:
``change_paths("--output=<p>", <a git tree>)`` CREATED ``<p>``, and so did
``capture`` through ``_tracked_diff`` (reached with a staged-new file, whole-tree
and concrete scopes alike). Appending a ``--`` after the value does not — it was
measured INERT, because git reads options up to the first ``--``, not past it. Every
sink here therefore refuses anything that is not ``[0-9a-fA-F]{7,40}`` (or
empty) BEFORE any git call (:func:`_validated_baseline`), and passes what
survives after ``--end-of-options`` (:func:`_run_rev`). The empty string stays
valid and means "no baseline": ``scripts/run_negative_gate.py`` captures its
fixtures with it, and refusing it would turn an honest lane red.

Pathspec contract (v1.5.2): ``.``, ``""`` and ``./`` — and any spec reducing to
them after stripping one leading ``./`` and trailing ``/`` — mean THE WHOLE
TREE and are normalized away before reaching git: ``cat-file`` rejects
``<rev>:.`` ("path '.' exists on disk, but not in ...") and ``diff`` /
``ls-files`` are BOTH fatal on the empty-string pathspec, so an un-normalized
whole-tree scope silently hid every tracked modification (and, for ``""``,
even the new files). Concrete paths are probed as ``<rev>:./<path>``, which
resolves CWD-relative — a deliberate change from ``<rev>:<path>``, which
resolves ROOT-relative and silently lost every tracked modification when a run
was launched from a monorepo subdirectory.

Two companion entry points serve the integration layer:

* :func:`capture_full` — the whole-tree evidence capture (``capture`` with a
  whole-tree scope), named so call sites read as intent.
* :func:`change_paths` — the machine-derived list of changed paths. Consumers
  must NEVER parse patch TEXT for paths: patch text is content-spoofable (a
  file whose added content contains a line like ``++ b/evil.py`` fools
  ``+++``-regex extraction, and a pure rename emits no ``+++`` lines at all).

:func:`pre_build_paths` is the acceptance rule for the stamped pre-build list of
:func:`change_paths` that VERIFIED Step 2 persists (#69 de Q2). It also holds the
shared git plumbing other modules build on (``_SHA``, ``_run``,
``_is_git_repo``), including the two pieces every unreferenced-commit writer uses
(#69 b): :func:`git_identity`, a fixed per-component author/committer, and
:func:`temp_index_env`, a private temporary index — ``presnap.snapshot`` and
``uniontree.node_base`` both build their commits through them.
"""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator

#: A baseline sha is 7-40 hex characters and nothing else; anything that could be
#: read by git as an option, a path or a revision expression is refused (SEC-2).
#: ``scripts/corpusbuild.py``'s ``_SHA`` is the same rule, written there because
#: THIS sink was open — one caller defending itself is what let the hole live, so
#: the rule now stands at the sink too. ``tests/test_difftool.py`` pins the two
#: patterns byte-identical so they cannot drift apart.
_SHA = re.compile(r"[0-9a-fA-F]{7,40}")

#: Everything after it is a non-option, whatever it looks like. Needs git >= 2.24
#: (2019-11); :func:`_run_rev` handles an older git explicitly.
_END_OF_OPTIONS = "--end-of-options"


def _run(argv: list[str], cwd: str) -> tuple[str, int]:
    """Run ``git <argv>`` in ``cwd``; return ``(stdout, returncode)``, never raising.

    ``--no-pager`` is prepended so output is never swallowed by a pager. On a
    missing git binary or OS error the return code is a sentinel (127) so callers
    uniformly treat it as "no diff".
    """
    try:
        proc = subprocess.run(
            ["git", "--no-pager", *argv],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except (FileNotFoundError, OSError):
        return "", 127
    return proc.stdout, proc.returncode


def _validated_baseline(baseline_sha: str | None) -> str | None:
    """The baseline exactly as git may receive it, or ``None`` when it is REFUSED.

    Three outcomes, and the difference between the last two is the whole point:

    * ``""`` — no baseline was recorded. Honest and supported: the non-git
      headless lane and ``scripts/run_negative_gate.py`` both pass it, and every
      caller already branches on it (worktree-vs-index). It stays valid.
    * a 7-40 hex sha — the only shape ever handed to git.
    * ``None`` — refused (SEC-2). A refused baseline behaves exactly like an
      UNRESOLVABLE one (the tracked channel contributes nothing) and never like
      an EMPTY one, which would silently substitute *different* evidence
      (worktree-vs-index) for the diff the caller asked for. ``run_negative_gate``
      would not notice the swap; a reviewer would not either.

    ``None`` input is accepted (``git_tree_has_baseline`` is documented to take
    it) and reads as "no baseline", never as a refusal.
    """
    baseline = (baseline_sha or "").strip()
    if not baseline:
        return ""
    return baseline if _SHA.fullmatch(baseline) else None


def _run_rev(head: list[str], rev: str, tail: list[str], cwd: str) -> tuple[str, int]:
    """Run ``git <head> --end-of-options <rev> <tail>`` — ``rev`` can never be an option.

    The terminator goes BEFORE the untrusted value: git parses options anywhere
    up to the first ``--``, so a trailing one is inert (plan §7 measured exactly
    that). It needs git >= 2.24; an older git rejects the terminator itself with
    the usage exit code 129 *before doing any work*, and that one case — and only
    that case — is re-run without it, so an old host keeps producing honest diffs
    instead of silently producing none.

    On such a host the injection is still closed, because
    :func:`_validated_baseline` has already refused everything that is not a hex
    sha and is version-independent: the validator is the lock, this is the
    deadbolt. Every caller validates first, so the fallback can only ever re-run
    a value already proven to be ``[0-9a-fA-F]{7,40}``.
    """
    out, rc = _run([*head, _END_OF_OPTIONS, rev, *tail], cwd)
    if rc == 129:  # git < 2.24: the terminator is itself the unknown option
        out, rc = _run([*head, rev, *tail], cwd)
    return out, rc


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


def _is_git_repo(cwd: str) -> bool:
    """True iff ``cwd`` is inside a git working tree."""
    out, rc = _run(["rev-parse", "--is-inside-work-tree"], cwd)
    return rc == 0 and out.strip() == "true"


def _normalize_pathspec(path: str) -> str:
    """Reduce a scope pathspec: strip ONE leading ``./`` and any trailing ``/``."""
    stripped = path[2:] if path.startswith("./") else path
    return stripped.rstrip("/")


def _is_whole_tree(path: str) -> bool:
    """True iff ``path`` names the whole tree: ``.``, ``""``, ``./`` or an equivalent."""
    return _normalize_pathspec(path) in ("", ".")


def _concrete_pathspecs(scope_paths: list[str]) -> list[str]:
    """Normalized scope paths with whole-tree specs dropped (those mean "no
    restriction" and must become the ABSENCE of a ``--`` pathspec, since git
    rejects ``""`` and ``cat-file`` rejects ``.``)."""
    return [p for p in (_normalize_pathspec(path) for path in scope_paths)
            if p not in ("", ".")]


def _tracked_at(cwd: str, baseline: str, path: str) -> bool:
    """True iff ``path`` exists (as a blob or tree) in the ``baseline`` commit.

    A whole-tree ``path`` probes ``<baseline>:`` — ``<baseline>:.`` is fatal
    ("path '.' exists on disk, but not in ..."). A concrete path probes
    ``<baseline>:./<path>``, which resolves CWD-relative from BOTH the repo
    root and any subdirectory; the old ``<baseline>:<path>`` form resolves
    ROOT-relative, so a run launched from a monorepo subdirectory silently
    lost every tracked modification. That is a deliberate behavior change.

    ``baseline`` is validated HERE, not only by the caller: nothing is tracked
    at a baseline that git may not be shown (SEC-2).
    """
    rev = _validated_baseline(baseline)
    if not rev:  # refused, or no baseline at all
        return False
    if _is_whole_tree(path):
        _, rc = _run_rev(["cat-file", "-e"], f"{rev}:", [], cwd)
    else:
        _, rc = _run_rev(
            ["cat-file", "-e"], f"{rev}:./{_normalize_pathspec(path)}", [], cwd
        )
    return rc == 0


def _tracked_diff(cwd: str, baseline: str, path: str) -> str:
    """Diff a baseline-tracked ``path`` against the working tree (scope-restricted).

    A whole-tree ``path`` diffs via ``-- .``: the empty-string pathspec is fatal
    ("please use . instead"), and a bare no-pathspec ``git diff`` is REPO-wide
    even from a subdirectory — which would leak sibling-tree changes into a
    subdir ``review_root`` while the untracked channel and ``change_paths``
    (``--relative``) stay cwd-scoped. ``-- .`` is byte-identical to no pathspec
    from the repo root and cwd-scoped from a subdirectory, so every channel
    agrees on the same review_root-relative tree.

    ``baseline`` is validated HERE (SEC-2), for both argv shapes. Measured at
    ``9b41010``: the concrete shape wrote an attacker-named file, reached with a
    staged-new file (``_staged_new_in_scope`` selects paths *absent* at the
    baseline, so it hands the value straight here). The whole-tree shape is the
    same statement one branch away — it was reachable only behind
    :func:`_tracked_at`'s ``cat-file`` probe, which happens to reject an
    ``--output=`` value, i.e. that site was covered by an accident of another
    command's option table, not by anything here. The ``--`` these argvs already
    carried is AFTER the value and therefore inert.
    """
    rev = _validated_baseline(baseline)
    if not rev:  # refused, or no baseline at all
        return ""
    head = ["diff", "--no-color", "--no-ext-diff"]
    tail = ["--", "." if _is_whole_tree(path) else path]
    out, rc = _run_rev(head, rev, tail, cwd)
    return out if rc in (0, 1) else ""


def _new_file_diff(cwd: str, rel_path: str) -> str:
    """Full new-file diff for a path that exists on disk (works in or out of a repo).

    ``git diff --no-index /dev/null <file>`` renders the entire file as added
    lines; it exits 1 when the files differ (i.e. there is content) and 0 when
    identical, so both are "real output". ``--`` precedes the path so a file
    named like a flag (``-foo.py``) is not parsed as an option — without it git
    exits 129 and the file is silently dropped from the evidence channel.
    """
    out, rc = _run(
        ["diff", "--no-color", "--no-ext-diff", "--no-index", "/dev/null", "--", rel_path],
        cwd,
    )
    return out if rc in (0, 1) else ""


def _staged_new_in_scope(cwd: str, baseline: str, scope_paths: list[str]) -> list[str]:
    """New files staged into the index (``git add``-ed, not yet committed) that
    did NOT exist at ``baseline`` — the third bucket ``capture`` must cover.

    A file that is staged but did not exist at ``baseline`` falls into NEITHER
    of the other two channels: ``_tracked_at`` is False (``baseline`` predates
    it, so the tracked channel skips it) and ``git ls-files --others`` EXCLUDES
    anything already in the index (so the untracked channel skips it too) — it
    was silently invisible to review, a genuine in-scope change going
    unreviewed.

    Discovered via ``git diff --cached --name-only`` (scope-restricted,
    mirroring :func:`_untracked_in_scope`'s exact pathspec handling), then
    filtered to EXCLUDE anything already tracked at ``baseline`` — a staged
    *modification* to a pre-existing baseline file is already fully covered by
    the primary tracked channel and must not be double-rendered here.
    """
    concrete = _concrete_pathspecs(scope_paths)
    argv = ["diff", "--cached", "--name-only"]
    if concrete:
        argv += ["--", *concrete]
    out, rc = _run(argv, cwd)
    if rc != 0:
        return []
    staged = [line.strip() for line in out.splitlines() if line.strip()]
    return [p for p in staged if not _tracked_at(cwd, baseline, p)]


def _untracked_in_scope(cwd: str, scope_paths: list[str]) -> list[str]:
    """New (untracked, non-ignored) files within scope, per ``git ls-files --others``.

    Whole-tree specs are dropped from the list; if nothing remains the command
    runs with NO ``--`` pathspec (an empty-string pathspec is fatal).
    """
    concrete = _concrete_pathspecs(scope_paths)
    argv = ["ls-files", "--others", "--exclude-standard"]
    if concrete:
        argv += ["--", *concrete]
    out, rc = _run(argv, cwd)
    if rc != 0:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def _walk_scope_files(cwd: str, scope_paths: list[str]) -> list[str]:
    """Existing files under ``scope_paths`` (files as-is, directories walked), cwd-relative."""
    files: list[str] = []
    for path in scope_paths:
        full = os.path.join(cwd, path)
        if os.path.isfile(full):
            files.append(path)
        elif os.path.isdir(full):
            for root, _dirs, names in os.walk(full):
                for name in sorted(names):
                    files.append(os.path.relpath(os.path.join(root, name), cwd))
    return files


def _join(parts: list[str]) -> str:
    """Concatenate non-empty diff fragments, each newline-terminated, in order."""
    out = []
    for text in parts:
        if text.strip():
            out.append(text if text.endswith("\n") else text + "\n")
    return "".join(out)


def capture(baseline_sha: str, scope_paths: list[str], cwd: str) -> str:
    """Return the deterministic diff text for one run's in-scope changes.

    Handles modified tracked files, brand-new (untracked) files, and non-git
    trees uniformly, and never mutates the working tree or index. Returns an
    empty string when there is nothing to show.

    A baseline that is not a hex sha is refused (SEC-2) and contributes nothing,
    exactly as an unresolvable one does — never the no-baseline fallback, which
    would answer with different evidence than the caller asked for.
    """
    baseline = _validated_baseline(baseline_sha)
    parts: list[str] = []

    if _is_git_repo(cwd):
        # 1. Tracked changes vs the baseline (scope-restricted). Passing multiple
        #    paths after `--` inside a repo is safe (no pairwise --no-index).
        if baseline:
            for path in scope_paths:
                if _tracked_at(cwd, baseline, path):
                    parts.append(_tracked_diff(cwd, baseline, path))
            # 1b. Newly-staged (`git add`-ed, not yet committed) files that did
            #     NOT exist at baseline — invisible to both channels above (see
            #     _staged_new_in_scope). `_tracked_diff` (== `git diff
            #     <baseline> -- <path>`) already renders a baseline-absent path
            #     as a full new-file addition: it compares BASELINE'S TREE to
            #     the WORKING TREE (not the index) — the exact same plumbing
            #     channel 1 already uses above — so the rendering stays
            #     byte-consistent with every other channel and reflects the
            #     file's REAL current content (not a possibly-stale staged
            #     snapshot if it was staged and then edited further).
            for rel in _staged_new_in_scope(cwd, baseline, scope_paths):
                parts.append(_tracked_diff(cwd, baseline, rel))
        elif baseline is not None:
            # No baseline: fall back to working-tree-vs-index for tracked files.
            # Whole-tree specs become ``-- .`` (the empty-string pathspec is
            # fatal, and a bare no-pathspec diff is repo-wide from a subdir —
            # see _tracked_diff), keeping every channel review_root-relative.
            concrete = _concrete_pathspecs(scope_paths)
            argv = ["diff", "--no-color", "--no-ext-diff"]
            if concrete:
                argv += ["--", *concrete]
            else:
                argv += ["--", "."]
            out, rc = _run(argv, cwd)
            if rc in (0, 1):
                parts.append(out)
        # 2. New (untracked) files in scope -> full new-file diffs (else invisible).
        for rel in _untracked_in_scope(cwd, scope_paths):
            parts.append(_new_file_diff(cwd, rel))
    else:
        # Non-git tree: render each in-scope file as a new-file diff. Never pass
        # two paths to one `git diff`, which would mis-render them as a rename.
        for rel in _walk_scope_files(cwd, scope_paths):
            parts.append(_new_file_diff(cwd, rel))

    return _join(parts)


def capture_full(baseline_sha: str, cwd: str) -> str:
    """Whole-tree evidence capture: every tracked change vs the baseline plus
    every new (untracked) file — exactly ``capture(baseline_sha, ["."], cwd)``.

    A thin wrapper so call sites that want the whole tree read as intent
    instead of passing a magic scope string.
    """
    return capture(baseline_sha, ["."], cwd)


def git_tree_has_baseline(cwd: str, baseline_sha: str) -> bool:
    """True iff whole-tree change evidence means anything in ``cwd`` (R3 gate).

    Both preconditions: ``cwd`` is inside a git working tree AND ``baseline_sha``
    resolves to a commit there. Outside them, ``capture_full`` / ``change_paths``
    must contribute nothing — on a non-git tree every pre-existing file renders
    as new, and an unresolvable baseline silently degrades the tracked channel.

    A baseline that is not a hex sha is refused before the probe (SEC-2) and
    reports False — it does not resolve to a commit, because it is never allowed
    to be looked up.
    """
    if not _is_git_repo(cwd):
        return False
    baseline = _validated_baseline(baseline_sha)
    if not baseline:
        return False
    _, rc = _run_rev(["cat-file", "-e"], "%s^{commit}" % baseline, [], cwd)
    return rc == 0


def pre_build_paths(artifact, baseline: str) -> list | None:
    """The pre-build path list (``.atlas/<run_id>/full_paths.json``), or None when it may not be used (pure).

    THE one acceptance rule for that artifact (VERIFIED Step 2 writes it, from
    :func:`change_paths`, before the target's build runs; it is read after): honoured only
    as ``{"baseline", "paths"}`` with a ``paths`` list and a ``baseline`` equal to the
    baseline being judged. Anything else is None, and each caller falls back to its own
    degraded path -- the Step 4+5 out-of-scope fold re-derives with :func:`change_paths`,
    the Step-3.4 location check (``quality.changed_paths_from``) drops the list. It lives
    beside the producer of the list it judges.
    """
    if isinstance(artifact, dict) and isinstance(artifact.get("paths"), list) \
            and (artifact.get("baseline") or "") == baseline:
        return artifact["paths"]
    return None


def change_paths(baseline_sha: str, cwd: str) -> list[str]:
    """Machine-derived list of paths changed vs the baseline, review_root-relative.

    The path-list companion to :func:`capture_full`: ``git diff --name-only -z
    --relative <baseline>`` (tracked changes; an empty baseline falls back to
    worktree-vs-index, mirroring :func:`capture`'s no-baseline branch) UNION
    ``git ls-files --others --exclude-standard -z`` (new files), deduplicated
    and sorted deterministically. Both channels are NUL-separated so filenames
    containing newlines parse correctly, and ``--relative`` keeps the diff
    channel CWD-relative like ``ls-files`` — so both lists are
    review_root-relative. A rename yields one entry, the new path.

    Consumers must NEVER parse patch TEXT for paths instead: patch text is
    content-spoofable (a file whose added content contains a line like
    ``++ b/evil.py`` fools ``+++``-regex extraction) and a pure rename emits no
    ``+++`` lines at all.

    Pure of side effects; never raises — a non-git tree or any git failure
    degrades to ``[]`` (same discipline as :func:`_run`).

    This is the site the SEC-2 arbitrary file write was measured at: the
    baseline is refused unless it is a hex sha (a refused one silences the diff
    channel, exactly like an unresolvable sha), it is passed after
    ``--end-of-options``, and the trailing ``--`` ends the revision list — which
    also fixes a silent evidence loss unrelated to any attacker, an untracked
    file whose name happens to equal the baseline sha ("fatal: ambiguous
    argument", measured, which dropped the whole tracked channel).
    """
    if not _is_git_repo(cwd):
        return []
    baseline = _validated_baseline(baseline_sha)
    paths: set[str] = set()
    if baseline is not None:  # a refused baseline silences the diff channel
        argv = ["diff", "--name-only", "-z", "--relative"]
        out, rc = (_run_rev(argv, baseline, ["--"], cwd) if baseline
                   else _run([*argv, "--"], cwd))
        if rc in (0, 1):
            paths.update(field for field in out.split("\0") if field)
    out, rc = _run(["ls-files", "--others", "--exclude-standard", "-z"], cwd)
    if rc == 0:
        paths.update(field for field in out.split("\0") if field)
    return sorted(paths)
