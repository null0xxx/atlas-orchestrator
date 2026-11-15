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
   `python3 -m scripts.uniontree node-base .atlas "${SESSION}" <node_id>`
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
   so its open questions live in that run's own directory, never in a shared temp path: no coder
   exists yet and a node's coder is confined to its worktree, so the directory is root-owned state.
   Resolve it with
   `python3 -m scripts.ctxstore run-dir .atlas "${SESSION}/tasks/<node_id>"`,
   write the node's open questions (same JSON list as the root's, `[]` when there is none) to the
   file ambiguities.json in that directory (`.atlas/<run_id>/tasks/<node_id>/ambiguities.json`), and
   pass that path (`<node-run-dir>/ambiguities.json`) to
   `python3 -m scripts.headless_gate check .atlas "${SESSION}/tasks/<node_id>" "<node-run-dir>/ambiguities.json"`.
   Exit 3: that node stops awaiting input — dispatch none of its subagents and print its questions
   with its run id. The weave does not end here: the node's step-5 receipt carries `status`
   `"awaiting_input"`, never `"ok"`, so `apply_receipt` marks its job FAILED (terminal, no retry); a
   node that depends on it is never ready and is never dispatched, and the SCHEDULE loop continues
   with the remaining independent nodes. The weave's final status is UNVERIFIED (`final_aggregate`
   adds a blocking `unresolved:<node_id>` defect for that node and for each dependent it blocked),
   and OUTPUT lists the node's questions with its run id. Exit 0: continue. Any other exit: stop and
   report the line.
   **Before EVERY subagent dispatch made for a node run** (its scout, coder and each critic — not
   only the first), declare it for telemetry attribution (A3, #31) so that node's events land in
   the node's own `hooks.jsonl`, never the root's or a sibling's:
   `python3 -m scripts.telemetry_route expect .atlas "${SESSION}" "${SESSION}/tasks/<node_id>" <role>`
   with `<role>` the subagent type you are about to dispatch (e.g. `elite-coder`)
   (with several nodes in flight at once, their events are recorded as unattributed rather than guessed;
   hosts without telemetry hooks -- Codex, OpenCode -- have nothing to attribute and skip this).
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

