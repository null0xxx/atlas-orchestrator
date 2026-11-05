# 0002: Verification Harness God Node Decomposition

`scripts/verdict.py:gate()` evolved into a God Node with 112 afferent connections in the system graph, forcing callers to imperatively sequence five shallow modules (`runcheck.py`, `quality.py`, `floorsynth.py`, `verdict.merge()`, and `verdict.gate()`) and risking false-green omissions when callers skip floor synthesis. We decide to collapse these into a single deep module (`VerificationHarness`) exposing an atomic evaluation seam (`evaluate(worktree, packet) -> VerificationVerdict`), encapsulating all 6 verification lenses, floor defect synthesis, and critic folding behind one interface while preserving backward-compatible pass-through facades in `scripts/verdict.py`.

## Status
accepted

## Considered Options
- **Status Quo (Procedural Coordination)**: Retain 5 separate shallow scripts and add assertions in callers (rejected: leaves the 112-edge God Node intact, reproduces false-green failure modes whenever new callers omit `floorsynth.py`).
- **Configurable Strategy Pipeline**: Expose fine-grained pluggable lens objects and individual runner steps (rejected: expands interface surface area without increasing depth; callers still bear coordination burden).
- **Deep Verification Harness**: Consolidate execution of all 6 lenses behind one high-leverage evaluation seam with thin legacy adapter facades in `verdict.py` (accepted: eliminates caller sequencing errors, achieves strict locality for verification rules, and maintains 100% test pass across existing suites).

## Consequences
- Callers (`atlasrun`, root FSM) interact with a single interface, reducing verification invocation from ~35 lines of orchestration to one atomic call.
- The 112 afferent dependencies on `verdict.gate()` decouple into a single structured contract.
- Existing unit tests inspecting `verdict.gate()` or `verdict.merge()` continue passing via thin backward-compatible facades.
- Testing moves to the deepened interface seam (*replace, don't layer*), evaluating the composite gate against observable verdicts rather than intermediate dictionary state.
