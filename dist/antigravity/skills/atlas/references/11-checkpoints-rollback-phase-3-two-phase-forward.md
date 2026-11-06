### Checkpoints & rollback (Phase 3 — two-phase, forward-only)
*(Cross-cutting reference — **not** a `ctxstore.STAGES` member and not a pause: the machine still
flows `REFINE? → OUTPUT` unchanged. This block documents the checkpoint/rollback machinery the
CODED/VERIFIED/REFINE loop uses; it is `git`/ledger plumbing, never a new stage transition.)*
- **Per-stage checkpoints at green stages — carried by an EXISTING `advance`, NEVER a new one.**
  A checkpoint is *state*, not a transition, so it must ride the `updates=` of a stage transition the
  machine already makes. A standalone checkpoint-only `ctxstore.advance(...)` call
  appends a **second ledger record for a stage already recorded**, and a second `CODED` record after
  the red `VERIFIED` is an illegal `VERIFIED → CODED` trajectory that
  `floorsynth.stale_verdict_defects` blocks on — the bookkeeping alone would end an honest 2-pass run
  that fixed everything at ⚠️ UNVERIFIED. There are exactly two checkpoints, and each has one carrier:
  - **A *passing* VERIFIED** → ride the **VERIFIED** advance itself (the call closing Step 4+5, made
    once `provisional_status` is known), and only when that status is `OK`:
    `ctxstore.advance(".atlas","$ATLAS_SESSION_ID","VERIFIED", verdict="<provisional_status>", updates={"checkpoints": dict(ctxstore.get_state(".atlas","$ATLAS_SESSION_ID").get("checkpoints") or {}, VERIFIED="<sha>")})`
  - **CODED, just before a REFINE re-dispatch** → ride the **REFINE** advance (the REFINE? `True`
    branch). A re-dispatch is only *knowable* after `REFINE?=True`, so that transition is the first
    point at which this checkpoint is even decidable:
    `ctxstore.advance(".atlas","$ATLAS_SESSION_ID","REFINE", updates={"checkpoints": dict(ctxstore.get_state(".atlas","$ATLAS_SESSION_ID").get("checkpoints") or {}, CODED="<sha>")})`
    **Never ride CODED's own advance:** it fires *before any lens has run*, so a checkpoint recorded
    there would make `last_green_stage` hand out a "last STABLE" ref for a tree nothing verified.
  `updates` **replaces** the whole top-level key (`ctxstore.advance` does `st.update(updates)`), so
  the map must be rebuilt from the persisted one exactly as shown — passing a bare one-entry map
  **erases every checkpoint recorded earlier**, including a genuinely green
  VERIFIED ref, and silently downgrades what a later rollback restores.
  Create the ref first — `git commit --no-verify`, or a recorded `git stash create`, on the isolated
  run's `atlas/<run_id>` branch — then carry its sha in the `updates=` above.
  `ctxstore.last_green_stage(state)` then names the **last STABLE** ref — the recorded
  `checkpoints` entry furthest along `STAGES` — so a rollback targets *that* ref, never
  `baseline_sha`.
- **Manual rollback (headless worktree only).** Rollback is **never automatic**. When a refine
  budget is spent with a residual CRITICAL/HIGH and you choose to restore the last green ref,
  invoke the driver — `rollback_driver.run_rollback(...)` records `rollback_intent` **before**
  touching the tree, runs the idempotent `git reset --hard <sha>` seam, then records
  `rollback_complete`:
  `python3 -m scripts.rollback_driver --base .atlas --run-id $ATLAS_SESSION_ID --cwd "$(python3 -m scripts.ctxstore run-dir .atlas "$ATLAS_SESSION_ID")/worktree" --target-sha <last_green_sha> --target-stage VERIFIED`
  (with `ATLAS_SANCTIONED_ROLLBACK` set). The driver **refuses** — via `sanctioned_rollback` —
  unless the target is an isolated `.atlas/<run_id>/worktree` *linked* worktree carrying the
  sanction token. On resume, an open `rollback_intent` with no `rollback_complete` re-runs the
  idempotent reset (`rollback_driver.resume_rollback(...)`, CLI `--resume`) — safe to repeat.
  `log.jsonl`/`intent.txt` are never truncated; the refine counter stays monotonic (ROLLBACK
  ledger lines are **not** REFINE lines). A rolled-back run re-enters VERIFIED and terminates
  through OUTPUT as ⚠️ UNVERIFIED.
- **Interactive (real tree): NEVER auto-reset.** The `git reset` mechanism is headless-only. With a
  human present, do not touch their tree — surface the residual change at the OUTPUT gate as
  ⚠️ UNVERIFIED and let the human choose **revert / keep / discard** (see the OUTPUT gate below).

