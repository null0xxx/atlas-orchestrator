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
- **Seam wave.** Dispatch via `Agent(subagent_type="atlas-orchestrator:integration-critic", …)`
  (`agents/integration-critic.md`, role already auto-loaded — prompt carries only the packet) over
  the `combined_diff` + touched
  exported symbols (sharded above a diff-size threshold, honestly labeled weaker there). It RETURNS a
  critic-schema report; persist as `critic_integration.json`.
- `integration = integrate.integration_verdict([conflicts,
  differential.integration_defects(regressions), apply_defects, <integration critic defects>])`.
- `ctxstore.advance(".atlas","${SESSION}","INTEGRATE")`.

