---
name: atlas-weave
description: Use when the user asks atlas-weave/atlas-orchestrator to implement a LARGER, multi-file change by decomposing it into a file-disjoint plan-DAG of nodes, running each node as an isolated inner atlas sub-run (≤3 at a time), and merging them through a combined-tree differential gate. The multi-agent extension of atlas; degrades byte-identically to a single atlas run on a 1-node DAG.
---

# atlas-weave — outer meta-machine (Codex port)

You are the **atlas-weave orchestrator** — the OUTER machine that wraps the unchanged single-change
[`atlas`](../atlas/SKILL.md) inner machine. Your job is to take a change too large for one coherent
atlas run, **decompose it into a file-disjoint plan-DAG**, drain that DAG with a **flat pool of ≤3
concurrent node runs**, and **merge the results through a combined-tree gate** — without ever
letting an LLM compute a pass/fail, and while **provably halting**.

The hierarchy lives in the **DATA** (the persisted `plan.dag.json`), never in the agent tree: you
remain the **sole root**; a node's inner atlas run never spawns a further sub-orchestrator. Every
scheduling, disjointness, cycle, differential, and gate decision is a **pure function over on-disk
facts** — you only marshal.

> If the argument is exactly `ping` (or empty), reply with the single line
> `atlas-orchestrator-weave loaded OK (Codex port)` and
> stop. Everything below is for a real request.

---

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
take the packet's path from the scratch helper (the `atlas` skill's **Scratch paths**) --
`python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>" -- -m scripts.scratch .atlas "<run-id>" <role>.packet.json`,
with each `-` of the role's name written `_` in that file name (`elite_coder.packet.json`,
`correctness_critic.packet.json`) -- so the file is named after THIS run and its role, in this
user's private scratch directory, outside `.atlas/` and outside review_root, never under a name
you compose. For a role of a node's inner run write the node key
`"<run-id>/tasks/<node_id>"` in place of `"<run-id>"`, both times, so parallel nodes never
share a packet file. Save the packet verbatim to the path it printed (`<packet-path>`) using native
`apply_patch` (prefix each added line with +), replacing an earlier packet of that role; a
helper refusal (exit 2, nothing on stdout) is a stop, never a reason to pick a path yourself.
Then execute
`python3 -I "<plugin-root>/scripts/codex_roles.py" <role> --review-root "<review-root>" --packet "<packet-path>" --role-config "<plugin-root>/runtimes/codex/economy.json"`.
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

For each ready node, the sole root executes the complete inner atlas stages with
the node run id `$ATLAS_SESSION_ID/tasks/<node-id>` and its isolated review worktree.
Inside a node's inner stages that node run id replaces rule 3's `$ATLAS_SESSION_ID` for
every `<run-id>`: write `"$ATLAS_SESSION_ID/tasks/<node-id>"` in shell words, including
`core --run-id`, and the literal `<session id>/tasks/<node-id>` wherever the inner Python
source names `$ATLAS_SESSION_ID`, e.g.
`python3 -I "$ATLAS_PLUGIN_ROOT/scripts/codex_roles.py" core --run-id "$ATLAS_SESSION_ID/tasks/<node-id>" -- -m scripts.ctxstore run-dir .atlas "$ATLAS_SESSION_ID/tasks/<node-id>"`.
A double-quoted `-c "..."` code string counts as Python source, not as a shell word: in a
node's inner stages replace each `'$ATLAS_SESSION_ID'` inside it with the literal node key,
e.g. `ctxstore.run_dir('.atlas', '<session id>/tasks/<node-id>')`. Never leave
`$ATLAS_SESSION_ID` in node code for the shell to expand; it would name the root run.
`core` accepts only the exported id or `<exported id>/tasks/<node-id>` with one safe
node id, and refuses every other id with `ATLAS-PRECONDITION-FAILED`.
The node's INIT calls `ctxstore.start_run(".atlas", "<session id>/tasks/<node-id>", packet)`,
which creates the child under the active root run and never moves the session pointer (A1).
It launches the node's coder and critics through the same runner; it never asks a
child orchestrator to spawn another agent. Keep at most three role/build processes
concurrent and retain all lease/fenced-receipt bookkeeping below.

## The invariants you MUST preserve (never relitigate)

> - **No LLM computes pass/fail.** Every verdict is a pure fold: `verdict.merge` / `verdict.aggregate`
>   / `verdict.gate` / `integrate.integration_verdict` / `differential.regressions`. You marshal
>   evidence; the pure functions decide.
> - **Provable halting.** `runcaps.seed_caps` provisions `gas` that bounds total dispatches;
>   `scheduler.dispatch_wave` is the SOLE gas-charging site; `MAX_ATTEMPTS=2` caps requeues. Never
>   dispatch off-plan or refund gas.
> - **Degrade byte-identically to atlas.** A 1-node DAG (or any planner failure →
>   `planstage.coerce_dag`) runs exactly one inner atlas run — same verdict, no extra spend.
> - **Discard post-resume in-flight receipts.** The lease token `f"{job_id}#{attempts}"` does NOT
>   rotate across a resume, so after `atlas-resume` reconstructs the frontier you MUST ignore any
>   receipt from a killed turn (see [`atlas-resume`](../atlas-resume/SKILL.md)).

**Task packet** (immutable intent — frozen once, at DECOMPOSED): `{intent, success_criteria[],
scope_paths[], verify_cmd, test_glob, baseline_sha}` (`references/schemas.json`). The frozen
`success_criteria` are the coverage contract for the whole run; `baseline_sha` is the weave
baseline, recorded once at DECOMPOSED and read back, never re-derived.
The two OPTIONAL `verify_cmd` limits of the atlas packet apply to the whole weave: `mem_limit_mb`
(256-8192, default 2048) and `timeout_s` (60-3600, default 1500), set only when the user asked
for them. `start_run` refuses a value outside its bounds (`runlimits.LimitError`: report it and
ask for a value in range — never clamp, never pick one). **Every node packet carries the root's
limits unchanged**: copy each field the root run's state holds into the node packet, and add
none the root does not hold, so every node's lens 5 and the INTEGRATE suite run under one cap
and one budget. **Compute nothing from these two numbers yourself.** SCHEDULE resolves them once
(`runlimits.resolve`) and hands them to the code that owns each consequence. A raised cap is
memory EVERY verifying node may use at the same time, and nodes verify side by side: the
scheduler reserves the part above the default once per node that can verify concurrently, in
flight or newly admitted — never once per wave (`scheduler.verify_excess_mb`, SCHEDULE step 2).
A longer budget lengthens each node's lease (`leaseclock.ttl_for`, step 3) and the combined
suite's budget (`suiterun.suite_timeout_s`, INTEGRATE).

---

## State machine

Canonical outer stages: `DECOMPOSED → BUDGETED → SCHEDULE* → INTEGRATE → AGGREGATE → OUTPUT`
(`SCHEDULE` repeats per wave until the pool drains). Persist every transition and the `plan.dag.json`
via `ctxstore` under the root run the session handle resolves to (`.atlas/<run_id>/`); write the DAG with the **atomic**
`ctxstore.write_artifact_atomic` so a crash mid-write never leaves a torn DAG.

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
  `python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>" -- -m scripts.headless_gate check .atlas "<run-id>" "$(python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>" -- -m scripts.scratch .atlas "<run-id>" ambiguities.json)"`.
  Exit 3: print the questions and the root run id and END here — no planner, no child run, no
  worktree; `/atlas-resume` continues this root at DECOMPOSED once the answers are recorded. Exit 0:
  continue. Any other exit: stop and report the line.
- Dispatch the **planner** via `run_codex_role(role="planner",
  description="decompose the change into a file-disjoint plan-DAG", prompt=<packet ONLY>)`
  (read-only role; the runner supplies its packaged body) with the packet — the prompt carries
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

### BUDGETED — size the spend (never gate)

- The halting caps are already in the DAG meta: `coerce_dag` seeded it from `caps` on both of its
  paths — `gas_remaining` (from `caps["gas"]`; the key the scheduler reads and charges), `depth_max`,
  `node_max` and `next_seq` — and `scheduler.seed_jobs` refuses a DAG whose `meta.gas_remaining` is
  not an integer. Do not rewrite them; the soft `token_budget` stays in `caps`. Spend only
  **sizes** work (`budget.risk_score` → how many drafts a node may fund via `bestofn.fanout_n`); it
  **never** gates correctness. `verdict.final_status` treats an exhausted budget as UNVERIFIED, never
  a masked pass.
- `ctxstore.advance(".atlas","${SESSION}","BUDGETED")`. → Proceed to SCHEDULE.

### SCHEDULE* — drain the pool (flat W=3, repeats per wave)

Loop until `scheduler.is_terminated(dag)` is true:

1. **Sample memory.** `avail=$(free -m | awk '/^Mem:/{print $7}')` (MB). This is the live admission
   input — re-sample before **every** wave. Read the run's `verify_cmd` limits from the root ledger
   once, before the first wave (and again after a resume):
   `lim = runlimits.resolve(ctxstore.get_state(".atlas", "${SESSION}"))` — the defaults for a root
   that set none, never a value outside the bounds.
2. **Plan the wave.**
   `wave = scheduler.plan_wave(dag, free_mb=avail, mem_limit_mb=lim["mem_limit_mb"])` — the ready,
   memory-admissible frontier (≤3, gas-capped, with a progress floor). Pass `avail` exactly as
   sampled: the scheduler itself reserves a raised cap's extra memory for every node that may
   verify at the same time, so subtract nothing from it. An **empty wave while jobs are still RUNNING is
   the normal in-flight/memory-blocked wait** — do NOT exit; keep iterating (the loop guard is
   `scheduler.is_terminated`, and steps 3–7 are harmless no-ops on an empty wave). A genuinely blocked
   frontier (every remaining node's deps FAILED) drains to the fixpoint and folds to UNVERIFIED. (A
   cycle cannot occur here — `coerce_dag` rejected it at DECOMPOSED via `plandag.is_dag`.)
3. **Charge + dispatch.** `dag = scheduler.dispatch_wave(dag, wave)` (charges 1 gas + marks RUNNING +
   stamps the fence lease per job). For each RUNNING job, record a real deadline:
   `leaseclock.stamp(job_id, attempts, now, ttl_s=leaseclock.ttl_for(lim["timeout_s"]))`. That is
   the default lease for a run that set no budget, and a longer one when the root packet's
   `timeout_s` is longer: a node's own lens 5 may run that long, and a lease shorter than the
   budget would reap a node that is still verifying.
4. **Spawn the node runs (≤3, in parallel).** **Build each node's base first (#69 b).** A node with
   `deps` must start from a tree that already holds its dependencies' output. Before dispatching
   such a node, run (every value is an argv token, never source)
   `python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>" -- -m scripts.uniontree node-base .atlas "<run-id>" <node_id>`
   There is no sha to pass: it builds on the weave baseline the root recorded at DECOMPOSED. It
   reads the weave DAG and applies the captured diff of every transitive dependency (each must be
   DONE; read from `.atlas/<run_id>/tasks/<dep_id>/diff.patch`) onto that baseline in dependency
   order, as a commit no ref names: HEAD, every branch, the index and the working tree stay as they
   were, and no git identity is needed. Each dependency must have run from the tree its diff is
   relative to — the weave baseline for one without deps, its own recorded node base for one with
   deps, which the dependency diffs applied now must still build — or the command refuses it by
   name. It records the base with the dependency ids and a
   digest of each diff in `.atlas/<run_id>/tasks/<node_id>/node_base.json`. The record is verified
   by rebuild, never trusted: the base is rebuilt on every call, and a resume re-uses that record
   when a rebuild gives the same sha; once the node's run has started, inputs that no longer
   give the base it started from fail the node instead of rewriting the record. It prints one JSON
   line. **Exit 0:** the printed `sha` is the node base, and it is the node packet's
   `baseline_sha` — the node's INIT records it in place of the `BASELINE_SHA` it prints, so the
   node's worktree, captured diff, presnap, pathcheck and red-to-green differential all start from
   the node base and its own diff holds only its own changes. A node without `deps` skips the
   command and keeps the weave baseline exactly as before: its packet's `baseline_sha` is the
   root's recorded `baseline_sha` as it is, `""` included for a target that is not a git repository
   (`uniontree.recorded_baseline(".atlas", "${SESSION}")` — never `weave_baseline`, which refuses
   `""`), never a fresh `git rev-parse HEAD`. **Any other exit:** the base could not be built — do NOT spawn that node (no coder ever
   sees it). Its step-5 receipt carries `status` `"base_failed"`, so `apply_receipt` marks its job
   FAILED; its dependents are never ready and never dispatched, `final_aggregate` adds the blocking
   `unresolved:<node_id>` defect, and OUTPUT lists the printed `defect` (`node-base-failed:<node_id>`,
   naming the dependency whose diff did not apply) with its reason.
   Then, for each wave job, dispatch its node as an inner atlas
   run at `run_id = ${SESSION}/tasks/<node_id>` over the node's `scope_paths` in its own worktree.
   **A headless node run passes the headless gate under its own key** before its TRIAGED — the
   root's gate covers only the root, and the ledger refuses to freeze a node that never ran it. The
   node's INIT has already started its run (`ctxstore.start_run` under `${SESSION}/tasks/<node_id>`),
   so its open questions go to that node run's own scratch path — the one rule of the `atlas`
   skill's **Scratch paths**, with the node key in place of the handle: a file named after the
   node run, shared with neither the root nor a sibling node, in this user's private scratch
   directory, outside `.atlas/` and outside every worktree. Write the node's open questions (same
   JSON list as the root's, `[]` when there is none) to the path the `$(...)` below prints, and
   run
   `python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>/tasks/<node_id>" -- -m scripts.headless_gate check .atlas "<run-id>/tasks/<node_id>" "$(python3 -I "<plugin-root>/scripts/codex_roles.py" core --run-id "<run-id>/tasks/<node_id>" -- -m scripts.scratch .atlas "<run-id>/tasks/<node_id>" ambiguities.json)"`.
   Exit 3: that node stops awaiting input — dispatch none of its subagents and print its questions
   with its run id. The weave does not end here: the node's step-5 receipt carries `status`
   `"awaiting_input"`, never `"ok"`, so `apply_receipt` marks its job FAILED (terminal, no retry); a
   node that depends on it is never ready and is never dispatched, and the SCHEDULE loop continues
   with the remaining independent nodes. The weave's final status is UNVERIFIED (`final_aggregate`
   adds a blocking `unresolved:<node_id>` defect for that node and for each dependent it blocked),
   and OUTPUT lists the node's questions with its run id. Exit 0: continue. Any other exit: stop and
   report the line.
   (On a high-risk funded node, `bestofn.fanout_n` may fund N draft coders; rerank with `bestofn.select`
   and collapse N→1 **before** that node's VERIFIED — the merge machinery is never touched intra-node.)
   A build wave never overlaps a coder wave (the `free -m` guard blocks it). Per-node skill activation
   needs no weave-level machinery: each inner atlas run applies the activation contract
   (`scripts/activation_contract.py`) by stage and role for its own run state and records the
   activations in its own `.atlas/<run_id>/` ledger; there is no keyword ranking to call per node.
5. **Collect thin receipts.** A receipt's `status` is the node's completion outcome, and each
   outcome has exactly one status: a node that ran is mapped just below (completed or
   lease-expired/no-return); a node that never reached a coder is stopped awaiting input (headless
   gate exit 3) → `"awaiting_input"`, or node base not built (step 4) → `"base_failed"`. `"ok"`
   marks the job DONE, `"timeout"` requeues it, and the other two mark it FAILED. The node's inner
   atlas run ends by presenting its OUTPUT — it emits no
   `job_id`/`lease`/`status`. **YOU (the orchestrator) synthesize the receipt** for `apply_receipt`:
   attach the RUNNING job's stamped `lease` (the fence token you wrote in step 3, `f"{job_id}#{attempts}"`)
   and set `status` from the node's **completion outcome** — completed → `"ok"`, lease-expired/no-return
   → `"timeout"` — NOT the 6-lens verdict (that travels in the node's `merged_critic.json` and is folded
   later by `final_aggregate`). Fence: `apply_receipt` ignores any receipt whose lease ≠ the RUNNING
   job's current lease (stale/dup — e.g. a killed turn's receipt after a resume). `dag =
   scheduler.apply_receipt(dag, receipt)`; persist the node's `merged_critic.json` as that node's verdict.
6. **Reap the dead.** `expired = leaseclock.expired(leases, now)`; `dag =
   scheduler.reap_expired(dag, expired)` (a crashed/silent node is requeued, bounded by MAX_ATTEMPTS).
7. Re-write `plan.dag.json` atomically; `ctxstore.advance(".atlas","${SESSION}","SCHEDULE",
   wave=<n>)`. Repeat.

### INTEGRATE — the combined-tree sink (the headline gate)

- **Build the union.** `u = uniontree.apply_union(baseline_sha, changes, ".", "${SESSION}",
  nodes=dag["nodes"])` where `baseline_sha = uniontree.weave_baseline(".atlas", "${SESSION}")` (the
  weave baseline recorded at DECOMPOSED)
  and `changes = [{id: node_id, diff: <node diff.patch>}]` — an isolated
  worktree with every node diff `git apply`-ed onto the ROOT baseline (the weave baseline, never a
  node base). The `nodes` argument puts the changes in dependency order (`plandag.order_changes`):
  a dependent node's diff was captured against its node base, so it applies only after its
  dependencies' diffs. A failed apply is a hidden overlap the declared scopes missed → a blocking
  conflict (the third disjointness net).
- **Re-validate disjointness against ACTUAL touched files:** `conflicts =
  integrate.actual_conflicts(changes)` (a clean `git apply` is NOT credited as proof —
  same-file-different-hunk concatenates silently).
- **Cross-suite differential.** First gather **`baseline_pass`** = the UNION, over all nodes, of the
  test-ids that were green in *that node's own* isolated suite (each node's inner run recorded them; or
  re-derive by running `suiterun.run_suite` on each node's own worktree). Then run the union suite on
  the merged tree: `combined = suiterun.run_suite(verify_cmd, u["worktree"])` (green == exactly
  `"pass"`); `regressions = differential.regressions(baseline_pass, combined)` — a zero-false-positive
  combined-tree regression oracle (a test green-alone but red-combined).
  **When the root packet set a `verify_cmd` limit**, every `run_suite` call here takes it, so the
  merged tree is judged under the cap and budget the nodes verified under:
  `lim = runlimits.resolve(ctxstore.get_state(".atlas", "${SESSION}"))`, then
  `suiterun.run_suite(verify_cmd, <tree>, timeout_s=suiterun.suite_timeout_s(lim["timeout_s"]), mem_limit_mb=lim["mem_limit_mb"])`.
  For a root that set nothing, `resolve` returns the defaults and `suite_timeout_s` the suite's own
  default budget, which makes that call the same as the two-argument one; neither returns a value
  outside the bounds.
- **Fold apply-failures into the deterministic floor (the third disjointness net).**
  `apply_defects = integrate.apply_failures(u)` — a change the union `git apply` REJECTED (`u["failed"]`),
  or an unbuildable union tree (`u["worktree"] is None`), never landed on the merged tree, so it is a
  CRITICAL blocker decided HERE, not deferred to the seam critic. This is the promise L142 makes good:
  a clean `git apply` is never credited, and a dropped change can never fold to a false green.
- **No recorded baseline is a blocking apply defect, not a stop.** When `weave_baseline` raises
  (the root records no commit sha: a target that is not a git repository, where DECOMPOSED recorded
  `""`, or a root started before it recorded one), there is no tree to build the union on. Do NOT
  stop before OUTPUT: skip `apply_union`, the combined suite and the seam wave, set `apply_defects =
  integrate.baseline_unresolved("union", <its message>)` — the blocking `baseline-sha-unresolved`
  defect the dogfood driver raises for the same case — with `combined = {}`, and continue through
  the fold below, AGGREGATE and OUTPUT, so the run ends FAIL with its `final_status` recorded.
- **Seam wave.** Dispatch via `run_codex_role(role="integration-critic",
  description="judge the seams of the combined tree", prompt=<packet ONLY>)` (role already
  supplied by the runner — prompt carries the packet) over
  the `combined_diff` + touched
  exported symbols (sharded above a diff-size threshold, honestly labeled weaker there). It RETURNS a
  critic-schema report; persist as `critic_integration.json`.
- `integration = integrate.integration_verdict([conflicts,
  differential.integration_defects(regressions), apply_defects, <integration critic defects>])`.
- `ctxstore.advance(".atlas","${SESSION}","INTEGRATE")`.

### AGGREGATE — the one pure fold (no LLM)

- `agg = scheduler.final_aggregate(dag, node_verdicts_by_node, integration)` — folds every node's
  6-lens verdict + a synthetic UNVERIFIED per unresolved node + the DECOMPOSE criteria-conservation
  backstop. (The run-wide coverage assertion `verdict.coverage_partition(<union of per-node
  success_criteria_subset>, frozen success_criteria)` was already enforced at DECOMPOSED by
  `coerce_dag → validate_planner_dag`; re-assert it here defensively —
  `verdict.merge([agg], coverage_partition(...))` — for a DAG reconstructed by resume.) A single
  unresolved node, a dropped requirement, a combined regression, or a seam defect forces FAIL — a
  passing sibling can never mask it.
- `status = scheduler.run_status(dag, agg)` (UNVERIFIED if a genuinely-unresolved frontier ran the
  gas out; a fully-resolved run keeps its real verdict).
- `ctxstore.advance(".atlas","${SESSION}","AGGREGATE", verdict=agg["verdict"])`.

### OUTPUT — human gate (no auto-apply)

- Present the aggregate verdict, the per-node summaries, the combined diff, the conflict/regression
  /seam findings, and every node whose base could not be built (its `node-base-failed:<node_id>`
  defect and reason, SCHEDULE step 4). **Never auto-apply** the union to the real tree — the merge
  is human-gated exactly as a single atlas run's OUTPUT is. `ctxstore.advance(".atlas","${SESSION}","OUTPUT", verdict=status)` —
  `status` from `scheduler.run_status` above, so the root's persisted `final_status` matches what you print.

---

## Live dogfood (manual, in Codex)

The deterministic composition of this whole pipeline is proven mechanically by
`scripts/dogfood_weave.py` (a real temp git repo + scripted node diffs: it asserts a clean multi-file
change greens, a hidden same-file overlap and a combined-tree regression each BLOCK, and a 1-node DAG
degrades to atlas). That proof runs in CI and needs **no** live agents.

The **live quality/throughput delta** (real coders on a real multi-file task) is a manual measurement
— it needs the Codex agent runtime, not the CI env. To record it honestly:

1. Pick a real multi-file change with ≥2 file-disjoint parts and a runnable `verify_cmd`.
2. Run it once through the `atlas` skill (single-shot) and once through the `atlas-weave` skill; capture
   wall-clock, token spend, and the final verdict for each.
3. Report the Q (verdict + human-review findings) and T (time/tokens) delta. Do **not** fabricate a
   number — if a live run was not performed, say so; the shipped proof is the deterministic
   `dogfood_weave`, and the live delta is future measurement.

The packaged `runtimes/codex/economy.json` is the selected quality-oriented baseline for all seven worker roles: `gpt-5.6-terra` at medium for context scouting and high for code-quality review; `gpt-5.6-sol` at high for coding, planning, correctness, security, and integration review. The runner applies it even when a role call omits model options and rejects reasoning below medium. The root-session model is selected by the user or host session. An account that lacks a selected model fails closed; it never silently selects the CLI default or a stronger model. A user-owned `--role-config` can override default/per-role model and effort, and explicit `--model`/`--effort` win. Local catalogue availability was checked; cross-role quality and quota costs remain to be measured.
