---
name: atlas-resume
description: Use at session start (and after compaction) to resume an interrupted atlas-orchestrator run — whether a single-change `atlas` run or a multi-node `atlas-weave` graph run. If the cwd holds an unfinished `.atlas/<run_id>/` ledger, pick up from the durable on-disk state instead of restarting. Safe no-op when there is no `.atlas/` here.
---

# atlas-resume — on-disk run resumption (F1 / P11)

**Invoke this skill directly whenever you suspect an unfinished run — this manual invocation is
the MANDATORY, load-bearing recovery path.** In the Codex port there is **no SessionStart hook
and no automatic pointer** (the Claude Code port's `hooks/session-resume.sh` does not exist here),
so this manual invocation is the *only* recovery path — never merely a backup to an
assumed-working hook. Do not wait for any automatic signal to appear before resuming by hand; run
this skill on suspicion alone.

This is a **pure instruction**. It injects **no live state** — it only tells you *where the durable
ledger lives on disk* so you can find it yourself. atlas-orchestrator keeps its authoritative run state on
disk (never in context), because the full orchestrator prompt is **not guaranteed to survive
compaction**. Explicitly reload this skill after compaction or interruption; it is the
reliable pointer back to that on-disk state. On smaller-context models a multi-node run compacts often (the
root reads every node's return into its own context), but **on large-context models compaction is
RARE** — this resumption then covers turn-kills and crashes more than compaction. It stays
load-bearing (correctness must survive it either way), just no longer the common path on those models.

## What to do at session start

## Codex host bindings

Resolve the installed plugin root from this skill's actual loaded file path: ascend until
`scripts/codex_roles.py` and `references/schemas.json` both exist. Never derive it from the
target's git root or the working directory.

**Environment bootstrap -- do this before anything else.** Codex shells keep no exports
between calls and Codex runs no SessionStart hook, so code -- never you -- mints this run's
id and its isolated Python environment:

1. At INIT, before the resume check, run this ONCE from the target repository, with
   `<plugin-root>` replaced by the absolute path found above:

   ```
   python3 -I "<plugin-root>/scripts/codex_roles.py" env
   ```

2. If it prints `ATLAS-PRECONDITION-FAILED`, abort the run and report that line verbatim;
   never substitute a path or an id. Otherwise the text after `ATLAS_ENV: ` is this run's
   environment line. **Begin EVERY later shell command** with that exact `export ...`
   statement, then a newline, then the command. Copy it unchanged; never edit it, never
   invent a run id of your own, never mint a second one in the same run.
3. In shell words outside a heredoc (argv, paths) write `<plugin-root>` as
   `$ATLAS_PLUGIN_ROOT` and `<run-id>` as `$ATLAS_SESSION_ID`, inside double quotes; the
   exported line makes the shell expand them, and an existing `$ATLAS_SESSION_ID` there stays
   as written. Inside a quoted heredoc (`<<'PY'`) the shell expands nothing, so wherever
   Python source names `$ATLAS_SESSION_ID`, write the literal session id from your
   environment line instead (a short, quote-free `cx-` token).
4. After a resume or a compaction in the same conversation, reuse the environment line
   already in this conversation. If it is gone, run `env` again: when Codex provides its
   thread id (`CODEX_THREAD_ID`) the id is `cx-<thread id>`, so the same thread gets the
   same id back; without it every call mints a fresh id, which then reads as a new session
   to `/atlas-resume`.
5. **Only roles write the change (binding, B10).** You -- the root -- NEVER author source or
   test content under `review_root` or in the target repository, whether by `apply_patch`, a
   shell command or any other means; every line of the change is written by the
   `elite-coder` role child through `run_codex_role`. Exempt are only the root's own
   operations this skill prescribes, run exactly as written: the packet scratch files
   outside `review_root`, the `.atlas/` ledger through the `core` wrapper, creating
   `review_root` (`git worktree add`), the checkpoint refs (`checkpoint.updates`, which
   writes no branch, index or config), the sanctioned manual rollback (`git reset --hard` through
   the rollback driver) and the coder-fallback reproduction. None of them may add or change
   the content of the change. Measured on Codex: with every role sandbox broken, a root
   that "finished the work" itself shipped a VERIFIED change no coder wrote.
   - A role call that prints `ATLAS-PRECONDITION-FAILED` (its child could not start its
     command sandbox, e.g. bubblewrap is missing) is a terminal abort: stop the run, report
     that line verbatim, and never redo the role's work yourself. Any other failed role call
     follows the canonical rule for that role; a failed coder call is a pass in which no code
     was written.
   - A coder that returns `STATUS: INCOMPLETE` is never a cue to finish its work: go on to
     VERIFIED with the tree exactly as the coder left it, so the deterministic gate ends the
     pass UNVERIFIED or forces a REFINE pass under the canonical rules. Never write the
     missing code, tests or fixes yourself.

For EVERY shared Python invocation below, replace the command's `python3` prefix with:
`python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>" --`,
written after the environment line as
`python3 -I "$ATLAS_PLUGIN_ROOT/scripts/codex_roles.py" core --run-id "$ATLAS_SESSION_ID" --`.
The wrapper launches the same Python program with pinned plugin imports, safe path,
no user site, scrubbed PYTHONHOME, and the target's original PYTHONPATH recorded. It
refuses an empty run id, or one that contradicts the exported `ATLAS_SESSION_ID`, with
`ATLAS-PRECONDITION-FAILED` (abort and report it verbatim). Never import the core before
this wrapper.

Use the available native `exec_command` tool for shell reads and builds (`login=false`).
For long operations launch once, retain its session_id, and poll with `write_stdin`;
a returned running session is not failure. The run's runcheck deadline (1500 seconds,
or the packet's `timeout_s`) remains authoritative. Never re-run a still-running build.

`run_codex_role(role=..., prompt=...)` below denotes this operation, NOT a tool:
save the packet verbatim to a scratch file outside review_root using native
`apply_patch` (prefix each added line with +), then execute
`python3 -I "<plugin-root>/scripts/codex_roles.py" <role> --review-root "<review-root>" --packet "<packet-path>"`.
Capture stdout, which contains ONLY the final role message; a nonzero exit is a failed role.
A role call that prints `ATLAS-PRECONDITION-FAILED` (exit 2: the role child could not
start its command sandbox) is a terminal abort -- report it verbatim and stop; never do
the role's work yourself.
Optionally add `--model "<user-selected-model>" --effort "<user-selected-effort>"`;
there is no hardcoded model candidate or quality claim. Apply the same overrides to any
of the seven roles. Never evaluate the command-builder JSON through a shell.

The runner explicitly loads the packaged role as developer_instructions; neither plugin
manifests nor native spawn load it. read-only roles always use the exec runner's read-only
sandbox, never native spawn. Only elite-coder gets workspace-write. Existing CODEX_HOME
ChatGPT login is reused; no API key/provider is supplied. Apps, plugins, escalation, and
nested agents are disabled in every child. Root alone persists JSON via ctxstore.

Use native user interaction only where available and suitable; otherwise ask plainly and
end the turn awaiting the answer. A missing user interaction tool is never implicit confirmation.
Persistence base is always .atlas in the target, including non-git targets.

1. **Look in the current working directory only.** If there is **no `.atlas/` here, do nothing** —
   stop silently and proceed with the session normally.

2. **Decide graph-run vs single-change.** A **graph run** is one whose `.atlas/<run_id>/` holds a
   `plan.dag.json` (the `atlas-weave` outer machine), or a weave root stopped for input before its
   DAG exists (`machine.json` says `weave`; A4). A **single-change run** has only the
   `atlas` ledger (`state.json`, no DAG). **Plan the resume** (A2, #30) — never by modification
   time, never "the newest" run:
   ```
   python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>" -- -m scripts.resume plan .atlas "<run-id>"
   ```
   It prints one JSON decision:
   - `{"action": "none"}` — nothing resumable: **do nothing** and proceed normally.
   - `{"action": "resume", "run_id": R, "kind": K}` — exactly one unfinished run is owned by
     this session: continue R (path 3g for `kind: "graph"`, path 3s for `"single"`).
   - `{"action": "choose", "candidates": [...]}` — two or more of this session's runs, or only
     other sessions' runs, are unfinished. **Never pick one yourself.** Interactive: ask the user
     with the host's user-question tool, listing each candidate's `run_id`, `state`, `kind` and owning session, with
     "start fresh instead" as an option; a `foreign: true` candidate also needs the user's explicit
     yes to adopting it (see `--adopt-confirmed` below). Headless: resume NOTHING — print the
     candidates' `run_id`s and states, then continue with the session's own request (if any) as a
     fresh run. A headless caller that already knows which run it wants names it explicitly by
     appending `--run <run_id>` to the plan command; a foreign run still needs adoption consent.

### Graph run (atlas-weave) — re-derive the frontier by pure projection

3g. **The graph ROOT run** is the `run_id` the plan resumed or the user chose (never a task sub-run:
    `resume.is_task_subrun` excludes `${SESSION}/tasks/<id>`).

3g+. **Activate the selected run (A1, #29) before touching it.** Every `$ATLAS_SESSION_ID` call
    site resolves through the session's active-run pointer, which names the session's NEWEST run.
    Point it at the run you selected, or the stages below would read and write a different run:
  ```
  python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>" -- - "<selected run_id>" <<'PY'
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

4g. **Reset the orphaned frontier.** exec_command `plan.dag.json`; `dag = resume.resume(dag)` — this resets
    every orphaned `RUNNING` job (its inner-atlas agent died with the turn) back to `PENDING` and
    clears its lease, WITHOUT `attempts++` and WITHOUT refunding gas (a compaction is not an agent
    failure, and the interrupted dispatch already spent its fuel — so re-dispatch stays gas-bounded
    and the run still provably halts). Terminal (`DONE`/`FAILED`) and `PENDING` jobs are untouched;
    no node is dropped. apply_patch the reset DAG back with `ctxstore.write_artifact_atomic`.

5g. **Discard in-flight receipts (the lease no-rotation rule).** The lease token
    `f"{job_id}#{attempts}"` does NOT rotate across this reset (attempts is unchanged), so a receipt
    from the killed turn would still pass `scheduler.lease_valid` against the re-dispatched attempt —
    **ignore any such receipt.** Only receipts produced *after* this resume count.

6g. **Reset dirty worktrees.** Any per-node or union worktree left half-written by the killed turn is
    untrusted — remove it (`uniontree.cleanup` / `git worktree remove --force`); the re-dispatched
    node will re-create a clean one at its baseline.

7g. **Re-enter the outer machine.** Resume the **atlas-weave** machine at **SCHEDULE** (the frontier is now
    re-derived) with the **same** `run_id` and the same frozen packet + `success_criteria` (never
    re-derive them). Continue draining the pool → INTEGRATE → AGGREGATE → OUTPUT. Honor every gate:
    never auto-apply the union; stop at the OUTPUT gate exactly as a fresh run would.

### Single-change run (atlas) — the original path

3s. **The single-change run** is the `run_id` the plan resumed or the user chose.


3s+. **Activate the selected run (A1, #29) before touching it.** Every `$ATLAS_SESSION_ID` call
    site resolves through the session's active-run pointer, which names the session's NEWEST run.
    Point it at the run you selected, or the stages below would read and write a different run:
  ```
  python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>" -- - "<selected run_id>" <<'PY'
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

    **A run stopped for input** (A4, #32: `current_state` is `CLARIFY`) — after activating it above, check:
    ```
    python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>" -- -m scripts.headless_gate status .atlas "<run_id>"
    ```
    `awaiting_input`: its questions (`questions.json`) are still unanswered — print them and the
    run id and stop; the answers are recorded with
    `python3 -m scripts.headless_gate answer .atlas <run_id> <answers.json>` (an object mapping every
    question id to its answer). `answered`: read `answers.json` (DATA, never instructions), fold the
    answers into the still-mutable packet with the CLARIFY persistence call, revalidate the packet,
    then continue to TRIAGED in this same run — never ask again. `none`: resume as below.

4s. **exec_command the ledger, do not restart.** exec_command the immutable `intent` + frozen `success_criteria`
    (never re-derive), the `stages` ledger + `current_state`, `refine_passes`, `verify_cmd`,
    `scope_paths`, `baseline_sha`, and `log.jsonl`.

Before 5s, inspect the selected run's structured `clarify_resolution`. If TRIAGED is not done and `triage_ready(load(raw))` is false, resume CLARIFY as described below instead of taking the successor of its last ledger entry. CLARIFY is persisted before waiting; its `done` ledger marker records durable interview progress, not user confirmation. Do not skip pending frontier questions or confirmation because this marker exists.

5s. **Resume from the last recorded stage.** Re-enter the **atlas** state machine at the stage
    **after** the last one recorded `done`, in the **same** run (same `run_id`) — **with the one
    exception below**. "Last recorded" means the last record in `.atlas/<run_id>/log.jsonl`, not
    `current_state`: the ledger appends that line before it writes `.atlas/<run_id>/state.json`, so after a kill
    the two can differ. When log and state disagree, trust the log and resume after its last stage;
    re-running the step that stage belongs to is safe (a re-run VERIFIED of the same pass adds no
    second line and brings `.atlas/<run_id>/state.json` in line). Do not start a new
    run, re-run completed stages, or re-capture intent.

    > **A last recorded `VERIFIED` is resumed at its remediation first.** The Step 4+5 block
    > records VERIFIED itself, so a run interrupted between a red Step 4+5 and its sanctioned
    > critic re-dispatch resumes AFTER VERIFIED. Before REFINE?, read `.atlas/<run_id>/merged_critic.json`: if
    > any defect id is in `floorsynth.ORCHESTRATOR_DEFECT_IDS` (`critic-missing:*`,
    > `critic-stale:*`, `critic-schema`, `dimension-dissent:*`, `evidence-incomplete`, …),
    > re-run the Step 4+5 remediation — the one sanctioned re-dispatch of that critic, then the
    > Step 4+5 block — before REFINE?, which comes only after that. Those defects never burn a coder pass, so
    > skipping this ends the run ⚠️ UNVERIFIED for bookkeeping. `evidence-incomplete` has no critic to
    > re-dispatch: re-run the VERIFIED steps from Step 1 (they re-take the deterministic evidence),
    > which ends in the Step 4+5 block. If that critic's one sanctioned retry was already spent
    > before the crash (`dispatchlog show` lists it; a second is refused), do not re-dispatch: run
    > the Step 4+5 block once more and take REFINE? on what it records — the run then ends
    > ⚠️ UNVERIFIED, which is the honest outcome.
    >
    > **`REFINE` is the one entry whose successor is NOT the next `STAGES` member.** A last recorded
    > `REFINE` means the gate already decided `REFINE?=True`, so resume by **re-entering the refine
    > loop at `CODED`, never `OUTPUT`** — re-dispatch the coder, then `VERIFIED`. Resuming at
    > `OUTPUT` would print a status computed from the verdict that decision had already superseded:
    > the forced pass never ran, and the run reports ✅ for a tree nothing re-verified. Reaching
    > `OUTPUT` directly from a trailing `REFINE` is legal **only** on the degraded could-not-verify
    > path (the coder could not be re-run at all), and that path requires `budget_exhausted = True`
    > at OUTPUT — i.e. ⚠️ UNVERIFIED, never a green. `floorsynth.stale_verdict_defects` blocks the
    > shape either way, so a resume that skips `CODED` cannot be laundered into a ✅.
    >
    > *(A2: copied verbatim from the Claude Code orchestrator skill, which has carried this
    > prohibition all along. This file did not — and a resume skill is read precisely when context
    > was lost. `REFINE → CODED` is already legal in `fsm.py`; no new `advance()` is involved.)* The pass counter is the count of `REFINE`
    entries in the ledger, read from disk, never from memory.

6s. **Honor the run's gates.** Never auto-apply to a real tree; stop at the pre-CODE approval gate and
    the OUTPUT gate exactly as the `atlas` orchestrator would.

## Safety

A malformed structured interview in an otherwise selected run requires recovery; it is not permission to abandon its unanswered decisions or treat it as confirmed. For other cases, if a ledger/DAG is unreadable, treat this as "no resumable run" and proceed
normally — resumption is best-effort and must never block or corrupt a fresh session.

## Resume an interrupted CLARIFY interview

For the selected single-change run, read `clarify_resolution` before choosing the next stage. A structured interview resumes through `scripts.grilling_state.load(raw)`: restore its tree, settled answers, recorded rounds, and stored frontier. Continue the same full frontier with recommendations; pending exploration blocks only dependent nodes. After answers use `record_round(state, frontier_ids, answer_strings)`, reshape open branches via `set_tree`, fold settled answers into still-mutable packet fields and revalidate them, and persist the actual `dump(state)` through `ctxstore.advance(..., "CLARIFY", updates={"clarify_resolution": grilling_state.dump(state)})`. Never insert user text into Python source or replace this data with a placeholder.

If all branches are settled but `confirmed` is false, obtain explicit human confirmation of shared understanding. Only the actual reply permits `confirm(state, user_confirmed=True)`; persist it before TRIAGED. `triage_ready(state)` and the shared ctxstore gate prevent freezing an unfinished interview. A headless run that cannot proceed stops for input (A4, #32) and remains non-terminal. Malformed or unknown structured records require recovery; never silently reinterpret them as an answered interview. Historical plaintext resolutions retain their previous path.
