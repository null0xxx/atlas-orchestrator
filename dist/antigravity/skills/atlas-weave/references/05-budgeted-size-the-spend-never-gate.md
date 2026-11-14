### BUDGETED — size the spend (never gate)

- The halting caps are already in the DAG meta: `coerce_dag` seeded it from `caps` on both of its
  paths — `gas_remaining` (from `caps["gas"]`; the key the scheduler reads and charges), `depth_max`,
  `node_max` and `next_seq` — and `scheduler.seed_jobs` refuses a DAG whose `meta.gas_remaining` is
  not an integer. Do not rewrite them; the soft `token_budget` stays in `caps`. Spend only
  **sizes** work (`budget.risk_score` → how many drafts a node may fund via `bestofn.fanout_n`); it
  **never** gates correctness. `verdict.final_status` treats an exhausted budget as UNVERIFIED, never
  a masked pass.
- `ctxstore.advance(".atlas","${SESSION}","BUDGETED")`. → Proceed to SCHEDULE.

