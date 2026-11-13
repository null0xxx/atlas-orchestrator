### Graph run (atlas-weave) — re-derive the frontier by pure projection

3g. **The graph ROOT run** is the `run_id` the plan resumed or the user chose (never a task sub-run:
    `resume.is_task_subrun` excludes `${SESSION}/tasks/<id>`).

3g+. **Activate the selected run (A1, #29) before touching it.** Every `$ATLAS_SESSION_ID` call
    site resolves through the session's active-run pointer, which names the session's NEWEST run.
    Point it at the run you selected, or the stages below would read and write a different run:
  ```
  python3 - "<selected run_id>" <<'PY'
  import sys
  from scripts import ctxstore
  run_id = sys.argv[1]
  try:
      st = ctxstore.get_state(".atlas", run_id)
      owner = ctxstore.run_owner(st, run_id) if isinstance(st, dict) else "?"
      adopt = len(sys.argv) > 2 and sys.argv[2] == "--adopt-confirmed"
      ctxstore.activate_run(".atlas", "$ATLAS_SESSION_ID", run_id, adopt=adopt)
  except PermissionError as exc:
      print("RESUME_NEEDS_ADOPTION: %s" % exc)
      raise SystemExit(4)
  except Exception as exc:
      print("RESUME_REFUSED: %s" % exc)
      raise SystemExit(3)
  print("RESUMING run_id=%s%s" % (run_id, " (adopted from session %s)" % owner if adopt else ""))
  PY
  ```
    On `RESUME_REFUSED`, stop and report the line verbatim — a finished run cannot be resumed, and
    nothing else may be substituted. On `RESUME_NEEDS_ADOPTION` the run belongs to ANOTHER session,
    which may still be driving it: never adopt on your own. Interactive: ask the user, naming the
    run and its owning session; only on an explicit yes, re-run the block with `--adopt-confirmed`
    as the second argument. Headless: stop and report the line.

    **A weave root stopped for input** (A4, #32: `machine.json` says `weave` and `current_state` is
    `CLARIFY`): apply the same awaiting/answered check as in 3s below; once answered, continue this
    root at the weave's DECOMPOSED stage by going straight to its planner bullet — do NOT run
    `start_run`, the machine marker or the gate again (that would mint a new root) — and never as a
    single-change atlas run.

4g. **Reset the orphaned frontier.** Read `plan.dag.json`; `dag = resume.resume(dag)` — this resets
    every orphaned `RUNNING` job (its inner-atlas agent died with the turn) back to `PENDING` and
    clears its lease, WITHOUT `attempts++` and WITHOUT refunding gas (a compaction is not an agent
    failure, and the interrupted dispatch already spent its fuel — so re-dispatch stays gas-bounded
    and the run still provably halts). Terminal (`DONE`/`FAILED`) and `PENDING` jobs are untouched;
    no node is dropped. Write the reset DAG back with `ctxstore.write_artifact_atomic`.

5g. **Discard in-flight receipts (the lease no-rotation rule).** The lease token
    `f"{job_id}#{attempts}"` does NOT rotate across this reset (attempts is unchanged), so a receipt
    from the killed turn would still pass `scheduler.lease_valid` against the re-dispatched attempt —
    **ignore any such receipt.** Only receipts produced *after* this resume count.

6g. **Reset dirty worktrees.** Any per-node or union worktree left half-written by the killed turn is
    untrusted — remove it (`uniontree.cleanup` / `git worktree remove --force`); the re-dispatched
    node will re-create a clean one at its baseline.

7g. **Re-enter the outer machine.** Resume `/atlas-orchestrator:atlas-weave` at **SCHEDULE** (the frontier is now
    re-derived) with the **same** `run_id` and the same frozen packet + `success_criteria` (never
    re-derive them). Continue draining the pool → INTEGRATE → AGGREGATE → OUTPUT. Honor every gate:
    never auto-apply the union; stop at the OUTPUT gate exactly as a fresh run would.

