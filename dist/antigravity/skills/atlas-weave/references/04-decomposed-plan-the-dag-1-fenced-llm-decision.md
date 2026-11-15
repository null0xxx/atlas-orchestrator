### DECOMPOSED — plan the DAG (1 fenced LLM decision)
- **Record the weave baseline, once (#69 b).** Before `start_run`, run `git rev-parse --verify HEAD`
  in the target and put the printed sha in the packet as `baseline_sha` (`""` when the target is
  not a git repository, as atlas's INIT records it). `start_run` stores it in the root run's state,
  and every later step reads that record back — each node base (SCHEDULE step 4) and INTEGRATE's
  union, through `uniontree.weave_baseline(".atlas", "${SESSION}")`, and a node without deps, which
  takes it as recorded — and never re-derives it: a
  HEAD that moves during the weave (a commit between sessions, then a resume) moves no node's base.
  In a target that is not a git repository `weave_baseline` refuses the recorded `""`, so no node
  base can be built there; a node without deps still starts from the recorded `""` and INTEGRATE
  folds the missing baseline into a blocking apply defect (below).
  A resumed root that records no `baseline_sha` (started before this step existed) cannot build a
  node base and says so; start a new weave rather than supply a sha.

- **Initialize the run + freeze the packet.** `ctxstore.start_run(".atlas","${SESSION}", packet, machine="weave")` —
  this starts a NEW weave root run (A1, #29: never the session's earlier runs, interrupted or not),
  points the session handle at it, and writes `state.json` with the frozen `intent` +
  `success_criteria` (exactly as the inner atlas's INIT does; `write_artifact_atomic`/`advance` below
  assume the run dir + `state.json` already exist). `machine="weave"` keeps the root's ledger on
  its own outer stages: without it `start_run` records the atlas machine's `INIT` and
  `INTENT_CAPTURED`, as it does for every node's inner run.
- **Mark the root as a weave** (A4, #32) right after it starts, so a resume before the DAG exists
  still returns here: `ctxstore.write_artifact(".atlas","${SESSION}","machine.json",{"machine": "weave"})`.
- **Headless stop rule (A4, #32), before the planner or any child run.** A headless weave (no
  human can answer — the same signal as atlas's INIT `invocation_form`) writes its open questions
  as a JSON list `[{"id", "category", "question", "recommendation"}]` (categories as in atlas's
  CLARIFY: scope, acceptance, permission, naming, style, implementation, test-placement; `[]` if
  none) to the root run's scratch path for the question list — the one rule of the `atlas`
  skill's **Scratch paths**: the path is named after the run this `start_run` just minted, never
  after the session handle, and the `$(...)` below prints it — and runs
  `python3 -m scripts.headless_gate check .atlas "${SESSION}" "$(python3 -m scripts.scratch .atlas "${SESSION}" ambiguities.json)"`.
  Exit 3: print the questions and the root run id and END here — no planner, no child run, no
  worktree; `/atlas-resume` continues this root at DECOMPOSED once the answers are recorded. Exit 0:
  continue. Any other exit: stop and report the line.
- Dispatch the **planner** via `Agent(subagent_type="atlas-orchestrator:planner", …)` (`agents/planner.md`,
  read-only) with the packet — the runtime already auto-loaded its role, so the prompt carries
  only the packet; it RETURNS one
  JSON object — a file-disjoint plan-DAG (or a single node) plus per-node risk features. It writes
  nothing; **you** persist it.
- **Coerce, never trust.** `caps = runcaps.seed_caps(packet)` (sizes the run: `gas`/`depth_max`/
  `node_max` bound halting; the soft `token_budget` only sizes spend and never gates — per-node risk
  is applied later at BUDGETED). `dag = planstage.coerce_dag(planner_output, packet, caps)`. `coerce_dag` returns the planner's DAG **only if**
  `planstage.validate_planner_dag` passes (acyclic, file-disjoint scopes, every frozen criterion
  covered); otherwise it **degrades to the 1-node atlas DAG**. A degraded (1-node) DAG means: run the
  inner `atlas` once and you are done — skip straight to OUTPUT with that node's verdict.
- `dag = scheduler.seed_jobs(dag)`; `ctxstore.write_artifact_atomic(".atlas", "${SESSION}",
  "plan.dag.json", dag)`; `ctxstore.advance(".atlas","${SESSION}","DECOMPOSED", nodes=<count>)`.

