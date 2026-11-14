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

---

