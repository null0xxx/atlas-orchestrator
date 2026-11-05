# 0004: State Ledger and SAFE-2 Framing Consolidation

`scripts/ctxstore.py:advance()` represents the second-highest afferent coupling point in the system architecture graph (111 connections). Orchestrators, schedulers, and test harnesses directly manipulate shallow file-level primitives (`advance()`, `init_run()`, `append_log()`, `write_artifact_atomic()`), forcing callers to imperatively coordinate raw JSON disk writes with append-only event logging (`scripts/ctxevents.py`) and untrusted prompt injection framing (`scripts/safewrap.py` / SAFE-2). We decide to encapsulate the run ledger lifecycle behind a deep module (`RunLedger`) exposing an atomic transition seam (`transition(stage, payload, options) -> LedgerState`), internalizing atomic file persistence, event sourcing, and SAFE-2 boundary isolation while preserving backward-compatible facades in `scripts/ctxstore.py`.

## Status
accepted

## Considered Options
- **Status Quo (File-Level Primitive Orchestration)**: Retain loose file writing functions in `ctxstore.py` and require callers to remember to call `safewrap` and `ctxevents` (rejected: leaves 111-edge coupling intact and exposes risk of un-framed untrusted data reaching ledger states).
- **External Database / SQLite Driver**: Replace JSON files with an embedded database engine (rejected: breaks offline, zero-dependency ledger inspection, disrupts `git` diffability of `.atlas/<run_id>/state.json`, and complicates debugging).
- **Deep Run Ledger**: Consolidate FSM stage transitions, event logging, atomic disk serialization, and SAFE-2 framing behind one deep `RunLedger` module with backward-compatible facades in `ctxstore.py` (accepted: eliminates caller-side disk orchestration, guarantees 100% invariant adherence, and preserves backward compatibility).

## Consequences
- Callers express domain state transitions atomically (`RunLedger.transition(stage, data)`), rather than sequencing file writes.
- SAFE-2 untrusted data framing is enforced unconditionally at the ledger boundary before writing to disk.
- Afferent coupling on raw `ctxstore.advance()` collapses into a clean structured ledger contract.
- Existing tests and resume utilities continue operating seamlessly via backward-compatible adapters in `ctxstore.py`.
