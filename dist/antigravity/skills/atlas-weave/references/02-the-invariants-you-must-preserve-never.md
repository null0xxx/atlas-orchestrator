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
and one budget. The scheduler's admission model budgets a build at the default 2048 MB (one
build at a time); when the root raised `mem_limit_mb` above 2048, hand `scheduler.plan_wave` the
sampled free memory less that excess — `free_mb = avail - (mem_limit_mb - 2048)` — at SCHEDULE
step 2, so a wave is admitted only where the raised cap fits.

---

