"""Green-stage checkpoint refs that need no git identity and never block a stage (B10).

THE DEFECT (measured, B10 Codex happy on candidate f89a1aa). The SKILL's checkpoint
step told the root to "create the ref first — `git commit --no-verify`, or a recorded
`git stash create`", then carry its sha on the VERIFIED (or REFINE) advance. The root
chose `git commit`; the guest had no git author identity, git exited 128, the heredoc
raised BEFORE `ctxstore.advance(..., "VERIFIED")`, and an all-green run ended
UNVERIFIED (stale-verdict: VERIFIED never recorded). `git stash create` is not the
answer either: it misses untracked files, returns nothing on a clean tree, and how it
names its identity has varied across git versions (2.53 falls back to
``git stash <git@stash>``), so its result is not a deterministic ref.

THE CONTRACT.

* A checkpoint is ROLLBACK SUPPORT ONLY. Failing to make one must never block
  recording the stage: :func:`create` and :func:`updates` return ``None`` on every
  failure and never raise, and the SKILL omits a ``None`` from ``updates=`` — the
  advance still happens. ``rollback_driver`` takes its target sha explicitly and
  ``last_green_stage`` reads an absent map as "no green ref", so a missing checkpoint
  only means there is nothing to roll back to.
* The ref is :func:`scripts.presnap.snapshot` of ``review_root``: a temporary index,
  ``write-tree`` and ``commit-tree`` under presnap's fixed atlas identity
  (``_SNAPSHOT_IDENTITY``, P3). It never writes the user's git config and its
  identity never comes from it; it never moves HEAD, a branch or the index, never
  touches the working tree, captures untracked (not ignored) files too, and works on a
  clean tree. The commit is parented on HEAD, so ``git reset --hard <sha>`` in the
  isolated worktree restores every tracked and captured path; an untracked file
  created AFTER the checkpoint survives the reset, and ignored files were never
  captured.
* The commit is reachable from NO ref (dangling): ``git gc --prune`` past
  ``gc.pruneExpire`` (two weeks by default) may collect it. Far longer than a run, and
  rollback support only -- a collected checkpoint is a missing rollback target, never
  a wrong one (``git reset --hard`` of an absent sha fails, it restores nothing).
* The VERIFIED carrier is the tail of the Step 4+5 block itself: VERIFIED is recorded
  in the process that computed the gate, with that verdict, so its evidence is the
  current pass's by construction (no separate step that could read a stale artifact).
* ``updates=`` REPLACES the whole ``checkpoints`` key (``ctxstore.advance`` does
  ``st.update(updates)``), so :func:`merged` rebuilds the map from the persisted one;
  a bare one-entry map would erase an earlier green ref.

Pure core: :func:`merged`. Thin I/O: :func:`create`, :func:`updates`.
"""
from __future__ import annotations

import pathlib
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import ctxevents, ctxstore, presnap  # noqa: E402
from scripts.difftool import _SHA  # noqa: E402

#: The two checkpoints the machine records, each with one carrier advance: a passing
#: VERIFIED rides the VERIFIED advance; CODED (before a REFINE re-dispatch) rides REFINE.
CHECKPOINT_STAGES: frozenset[str] = frozenset({"VERIFIED", "CODED"})


def merged(checkpoints, stage: str, sha: str) -> dict:
    """The persisted ``checkpoints`` map with ``stage`` set to ``sha`` (PURE).

    Raises ``ValueError`` for a stage that is not a checkpoint stage or a value that is
    not a commit sha -- programmer errors, which :func:`updates` turns into ``None``.
    """
    if stage not in CHECKPOINT_STAGES:
        raise ValueError("not a checkpoint stage: %r" % (stage,))
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise ValueError("not a commit sha: %r" % (sha,))
    out = dict(checkpoints) if isinstance(checkpoints, dict) else {}
    out[stage] = sha
    return out


def create(review_root: str) -> str | None:
    """An unreferenced commit capturing ``review_root``'s tree, or ``None``. Never raises."""
    try:
        sha = presnap.snapshot(str(review_root))
    except Exception:  # noqa: BLE001 -- rollback support must never abort the advance
        return None
    return sha if isinstance(sha, str) and _SHA.fullmatch(sha) else None


def updates(base: str, run_key: str, stage: str) -> dict | None:
    """``{"checkpoints": ...}`` for the carrier advance of ``stage``, or ``None``.

    Reads the run's persisted ``review_root`` (``"."`` when absent) and its current
    ``checkpoints``, creates the ref, and rebuilds the map. ``None`` -- never an
    exception -- when no ref could be made, and the reason is recorded as a
    ``checkpoint_skipped`` event in the run's ``.atlas/<run_id>/hooks.jsonl`` (best effort).
    """
    reason = ""
    try:
        if stage not in CHECKPOINT_STAGES:
            reason = "not a checkpoint stage"
        else:
            st = ctxstore.get_state(base, run_key)
            try:
                root = ctxstore.read_artifact(base, run_key, "review_root")
            except (OSError, ValueError):
                root = ""
            root = (root if isinstance(root, str) else "").strip() or "."
            sha = create(root)
            if sha:
                return {"checkpoints": merged(st.get("checkpoints"), stage, sha)}
            reason = "no git snapshot of review_root %r" % (root,)
    except Exception as exc:  # noqa: BLE001 -- see the module contract
        reason = "%s: %s" % (type(exc).__name__, exc)
    try:
        ctxevents.record(ctxstore.run_dir(base, run_key), "checkpoint_skipped",
                         {"stage": str(stage), "reason": reason})
    except Exception:  # noqa: BLE001
        pass
    return None
