# 0003: Multi-Language Syntax Floor Seam Deepening

`scripts/astlens.py:lint()` exhibits the highest betweenness centrality (0.011) in the system architecture graph, acting as an ad-hoc cross-cutting bridge across 10 unrelated subsystems (core scripts, Gitlab skills, weave scheduler, security scanner, and test suites). Callers are forced to coordinate internal Python AST walking, language dispatch heuristics in `syntaxlens.py`, and native binary runner invocations in `nativefloor.py`. We decide to encapsulate all syntax and AST verification behind a single deep module (`SyntaxFloor`) exposing an atomic evaluation seam (`check(paths, options) -> list[dict]`), fully internalizing multi-language grammar verification (Python, Go, JavaScript/TypeScript, and Bash) while preserving backward-compatible facades in `scripts/astlens.py` and `scripts/syntaxlens.py`.

## Status
accepted

## Considered Options
- **Status Quo (Bridge Leakage)**: Maintain `astlens.lint()` as a public coordination hub calling `syntaxlens` and `nativefloor` (rejected: retains betweenness centrality bottleneck and leaks language-specific parsing options into general callers).
- **Separate Per-Language Lenses**: Split syntax checking into isolated language plugins (rejected: fragments syntax verification into four separate modules and forces callers to inspect file extensions and orchestrate multiple tools).
- **Deep Syntax Floor**: Consolidate Python AST analysis, native binary grammar checking, and advisory linting behind one unified `SyntaxFloor` seam with backward-compatible adapters in `astlens.py` (accepted: achieves strict locality, decouples 10 subsystems from AST details, and keeps all test suites green).

## Consequences
- Callers invoke a single entry point (`SyntaxFloor.check(paths)`) without knowing which language parser, AST visitor, or native binary executes.
- Language dispatch, execution timeouts, and subprocess sandboxing remain strictly internal to the syntax subsystem.
- Betweenness centrality on `astlens.lint()` drops to a clean encapsulated dependency edge.
- All existing tests targeting `astlens.lint()` or `syntaxlens.check()` pass without change via backward-compatible facades.
