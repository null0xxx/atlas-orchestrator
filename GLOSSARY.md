# Atlas Orchestrator

The autonomous multi-agent software engineering framework providing deterministic verification, multi-lens consensus, and multi-host runtime support across Antigravity, Claude Code, Codex, and OpenCode.

## Language

**6-Lens Verification Gate**:
The deterministic pass/fail evaluation pipeline computed by `scripts/verdict.py` covering correctness, quality, security, paths, AST integrity, and adversarial critic consensus.
_Avoid_: LLM grading, subjective review, probabilistic gate

**Trusted Boundary**:
An intentional, declared boundary (such as `scripts/suiterun.py:88` `shell=True`) where operator-supplied input is executed by design and is isolated from untrusted input sinks.
_Avoid_: Unsafe shell, shell injection vulnerability, unescaped exec

**Manifest Anchor**:
A cryptographic SHA-256 integrity hash committed in `references/skills-manifest.json` that asserts on-disk skill packages match their verified source bytes.
_Avoid_: Dynamic fetch, unverified package, loose dependency

**Ghost Node**:
An obsolete architectural node in `references/system-graph.json` whose file path has been deleted from the working tree.
_Avoid_: Dangling pointer, orphan link, dead module

**Progressive Disclosure**:
The Antigravity and Atlas customization loading mechanism where only metadata is injected initially, pulling full instructions only when activated.
_Avoid_: Full-prompt preloading, unconditional context injection

**Verification Harness**:
The deep module encapsulating all 6 verification lenses, floor synthesis, and critic folding behind a single evaluation seam (`VerificationGate.evaluate()`).
_Avoid_: Ad-hoc gate coordination, multi-script manual folding, fragmented verification pipeline

**Syntax Floor**:
The deep module encapsulating multi-language AST parsing, grammar verification (Python, Go, JS/TS, Bash), and native binary sandboxing behind a single atomic seam (`SyntaxFloor.check()`).
_Avoid_: Fragmented astlens walk, leaking syntax runners, unencapsulated native execution

**Run Ledger**:
The deep module encapsulating state transitions, atomic JSON persistence, monotonic event sourcing, and SAFE-2 untrusted input wrapping behind an atomic transition seam (`RunLedger.transition()`).
_Avoid_: Ad-hoc file mutations, scattered ctxstore calls, raw disk JSON tampering

**Run**:
One `/atlas` or `/atlas-weave` request's state, ledger and artifacts under `.atlas/<run_id>/`. A new request always starts a new run (`ctxstore.start_run`); an interrupted run is continued only by `/atlas-resume`.
_Avoid_: Session (a session owns runs; it is not one)

**Session Handle**:
The host session id (`$ATLAS_SESSION_ID`) used as a run key. The Run Ledger resolves it, and `<handle>/tasks/<id>` weave child keys, through the session's Active-Run Pointer; without a valid pointer the key is read literally (legacy runs whose id equals the session id).
_Avoid_: Run id

**Active-Run Pointer**:
`.atlas/sessions/<session_id>.json`, naming the run the session's current request started. Target-repository data, therefore untrusted: honoured only as a regular file naming a valid run id whose directory is real and holds `state.json`.
_Avoid_: Symlinked run directory, newest-by-mtime selection

**Run Owner**:
The session recorded as `owner_session_id` in a run's `state.json`; a legacy run with no owner recorded owns itself.

**Final Status**:
`state.json` `final_status`, written at OUTPUT: `VERIFIED` when `verdict.final_status()` returned `OK`, otherwise `UNVERIFIED`. Distinct from the `VERIFIED` stage name.

**Plugin-Root Receipt**:
`$XDG_DATA_HOME/atlas-orchestrator/plugin-roots.json` (default `~/.local/share/...`), mapping a host to the absolute Atlas plugin root it installed. The ONLY trust anchor for which `scripts/` Atlas imports on hosts without a plugin-root variable: read and validated in-process by `pluginroot.BOOTSTRAP_READER` under `python3 -I`; a relative `HOME`/`XDG_DATA_HOME` is ignored and a root overlapping the working directory is refused. Written by `atlasctl apply` or `scripts/pluginroot.py register`.
_Avoid_: Deriving the plugin root from the working directory (`git rev-parse`, `pwd`)

