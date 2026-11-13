### OUTPUT — human gate (no auto-apply)

- Present the aggregate verdict, the per-node summaries, the combined diff, and the conflict/regression
  /seam findings. **Never auto-apply** the union to the real tree — the merge is human-gated exactly as
  a single atlas run's OUTPUT is. `ctxstore.advance(".atlas","${SESSION}","OUTPUT", verdict=status)` —
  `status` from `scheduler.run_status` above, so the root's persisted `final_status` matches what you print.

---

