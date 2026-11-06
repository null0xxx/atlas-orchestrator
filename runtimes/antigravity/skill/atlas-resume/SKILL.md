---
name: atlas-resume
description: Use at session start (and after compaction) to resume an interrupted atlas-orchestrator run — whether a single-change `atlas` run or a multi-node `atlas-weave` graph run. If the cwd holds an unfinished `.atlas/<run_id>/` ledger, pick up from the durable on-disk state instead of restarting. Safe no-op when there is no `.atlas/` here.
---

# atlas-resume — On-Disk Run Resumption (Antigravity Runtime)

Use this skill whenever you suspect an unfinished Atlas run, or when notified by the `SessionStart` hook alert.

Atlas maintains authoritative run state on disk under `.atlas/<run_id>/` (never purely in conversational memory). This skill inspects the durable ledger, determines the exact execution frontier, and resumes the deterministic state machine.

---

## Resumption Procedure

### 1. Environment & Preconditions

When executing script calls, use `run_command` with environment isolation flags:

```bash
python3 -c "import sys; from scripts import resume, ctxstore; print('ok')"
```

Ensure `PYTHONSAFEPATH=1` and `PYTHONNOUSERSITE=1` are set for Python executions.

### 2. Discover Active Runs

Inspect `.atlas/` in the current project workspace:

1. If `.atlas/` does not exist or contains no run directories, stop silently. There is nothing to resume.
2. Read each `.atlas/<run_id>/state.json`. A run is unfinished unless its `current_state` is `OUTPUT` or `DONE`; which one to continue is decided by `python3 -m scripts.resume plan`, never by modification time.
3. Check whether the run is a single-change run or an `atlas-weave` graph run (indicated by the presence of `plan.dag.json`).

### 2b. Activate the selected run before touching it (A1/A2)

Every `$ATLAS_SESSION_ID` call site resolves through the session's active-run pointer, so point it
at the run the plan resumed or the user chose (via `run_command`; the session id comes from the
host bootstrap, ticket A7):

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

On `RESUME_REFUSED`, stop and report the line. On `RESUME_NEEDS_ADOPTION` the run belongs to
another session that may still be driving it: never adopt on your own. Interactive: ask the user
with `ask_question`; only on an explicit yes re-run with `--adopt-confirmed` as the second argument.
Headless: resume nothing.

### 3. Graph Run Resumption (`atlas-weave`)

If `plan.dag.json` exists in `.atlas/<run_id>/`:
1. Identify the graph root with `python3 -m scripts.resume plan .atlas <session id>` (A2, #30): resume only on `action: resume`; on `action: choose` ask the user (headless: resume nothing). Never pick by modification time.
2. Load the DAG and check node status:
   - Nodes marked `DONE` remain settled and are never re-executed.
   - Nodes marked `RUNNING` or `FAILED` are reset to `PENDING` if their worker process has terminated.
3. Compute the unblocked DAG frontier (nodes whose dependencies are all `DONE`).
4. Dispatch `invoke_subagent(TypeName="elite-coder", Role="Elite Coder", ...)` for frontier nodes.
5. Apply successful node diffs using `scripts/integrate.py` and invoke `integration-critic`.

### 4. Single-Change Run Resumption (`atlas`)

If no `plan.dag.json` is present:
1. Identify the run with `python3 -m scripts.resume plan .atlas <session id>` (A2, #30): resume only on `action: resume`; on `action: choose` ask the user (headless: resume nothing). Never pick by modification time.
2. Inspect `current_state` in `state.json`:
   - `INIT` / `INTENT_CAPTURED`: re-read intent from `packet.json` or user prompt, proceed to `TRIAGED`.
   - `TRIAGED`: verify scope and grounding context, proceed to `GROUNDED`.
   - `GROUNDED`: check `context.json`; if absent, dispatch `context-scout`; if present, advance to `CODED`.
   - `CODED`: check if coder completed implementation in worktree. If unfinished, re-dispatch `elite-coder`.
   - `VERIFIED`: execute deterministic gate (`scripts/verdict.py`). If defects exist, advance to `REFINE`.
   - `REFINE`: inspect refine counter (max 3); dispatch targeted refine task to `elite-coder`.
3. Once all verification lenses pass, advance to `OUTPUT` and report final diff and test results to the user.
