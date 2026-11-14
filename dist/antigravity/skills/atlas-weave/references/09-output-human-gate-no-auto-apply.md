### OUTPUT — human gate (no auto-apply)

- Present the aggregate verdict, the per-node summaries, the combined diff, the conflict/regression
  /seam findings, and every node whose base could not be built (its `node-base-failed:<node_id>`
  defect and reason, SCHEDULE step 4). **Never auto-apply** the union to the real tree — the merge
  is human-gated exactly as a single atlas run's OUTPUT is. `ctxstore.advance(".atlas","${SESSION}","OUTPUT", verdict=status)` —
  `status` from `scheduler.run_status` above, so the root's persisted `final_status` matches what you print.

---

