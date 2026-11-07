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

