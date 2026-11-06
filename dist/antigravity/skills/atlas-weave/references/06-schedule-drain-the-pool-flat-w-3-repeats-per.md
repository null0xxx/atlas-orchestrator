### SCHEDULE* — drain the pool (flat W=3, repeats per wave)

Loop until `scheduler.is_terminated(dag)` is true:

1. **Sample memory.** `avail=$(free -m | awk '/^Mem:/{print $7}')` (MB). This is the live admission
   input — re-sample before **every** wave.
2. **Plan the wave.** `wave = scheduler.plan_wave(dag, free_mb=avail)` — the ready, memory-admissible
   frontier (≤3, gas-capped, with a progress floor). An **empty wave while jobs are still RUNNING is
   the normal in-flight/memory-blocked wait** — do NOT exit; keep iterating (the loop guard is
   `scheduler.is_terminated`, and steps 3–7 are harmless no-ops on an empty wave). A genuinely blocked
   frontier (every remaining node's deps FAILED) drains to the fixpoint and folds to UNVERIFIED. (A
   cycle cannot occur here — `coerce_dag` rejected it at DECOMPOSED via `plandag.is_dag`.)
3. **Charge + dispatch.** `dag = scheduler.dispatch_wave(dag, wave)` (charges 1 gas + marks RUNNING +
   stamps the fence lease per job). For each RUNNING job, record a real deadline:
   `leaseclock.stamp(job_id, attempts, now, ttl_s=1800)`.
4. **Spawn the node runs (≤3, in parallel).** For each wave job, dispatch its node as an inner atlas
   run at `run_id = ${SESSION}/tasks/<node_id>` over the node's `scope_paths` in its own worktree.
   (On a high-risk funded node, `bestofn.fanout_n` may fund N draft coders; rerank with `bestofn.select`
   and collapse N→1 **before** that node's VERIFIED — the merge machinery is never touched intra-node.)
   A build wave never overlaps a coder wave (the `free -m` guard blocks it). Per-node skill selection
   needs no weave-level machinery: each inner atlas run already ranks the registry at its own GROUNDED
   stage (`.atlas/<run_id>/skills.json`); a node-level call may reuse `scripts/skillselect.py` with the node's intent.
5. **Collect thin receipts.** The node's inner atlas run ends by presenting its OUTPUT — it emits no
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

