## Live dogfood (manual, in Claude Code)

The deterministic composition of this whole pipeline is proven mechanically by
`scripts/dogfood_weave.py` (a real temp git repo + scripted node diffs: it asserts a clean multi-file
change greens, a hidden same-file overlap and a combined-tree regression each BLOCK, and a 1-node DAG
degrades to atlas). That proof runs in CI and needs **no** live agents.

The **live quality/throughput delta** (real coders on a real multi-file task) is a manual measurement
— it needs the Claude Code agent runtime, not the CI env. To record it honestly:

1. Pick a real multi-file change with ≥2 file-disjoint parts and a runnable `verify_cmd`.
2. Run it once through `/atlas-orchestrator:atlas` (single-shot) and once through `/atlas-orchestrator:atlas-weave`; capture
   wall-clock, token spend, and the final verdict for each.
3. Report the Q (verdict + human-review findings) and T (time/tokens) delta. Do **not** fabricate a
   number — if a live run was not performed, say so; the shipped proof is the deterministic
   `dogfood_weave`, and the live delta is future measurement.
