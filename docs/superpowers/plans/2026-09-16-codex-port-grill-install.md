# Codex port, grilling, and portable installation plan

**Goal:** Add a third, native Codex runtime without weakening the shared Atlas ledger, verification, or human gates.

**Architecture:** Keep the Python backbone and the Claude/OpenCode adapters intact.  Add a Codex skill adapter, role instruction resources, and a small command builder that emits isolated `codex exec` calls only when a host has not registered native role config.  Add a reversible Git checkout manager which writes only on explicit `--apply` and records a manifest plus backups.

## Constraints

- Preserve all seven roles, three critics, state transitions, and deterministic gates.
- Codex plugin manifests package skills, not registered agents; user/project role registration is opt-in installer output.
- Use existing Codex ChatGPT login; never create API credentials or assert subscription usage as a price.
- Vendor Matt Pocock's MIT grilling protocol as a first-party-compatible skill with provenance.

## Tasks

1. Create `runtimes/codex` skills and role resources; test their required identities and no Claude/OpenCode source mutation.
2. Add a stdlib-only Codex role command builder with strict role/model validation, read-only critic/scout isolation, workspace-write coder isolation, disabled nested agents/apps/plugins, and stdin packet delivery.
3. Vendor `grill-me` and `grilling`, link MIT provenance, and insert the decision-tree/frontier protocol before `TRIAGED` in the canonical and OpenCode skills; retain durable CLARIFY state and clear-task bypass.
4. Add a dry-run-first Git installer/update/rollback planner for Claude, Codex, and OpenCode.  It must refuse overwrites unless explicitly applied and keep a dated rollback record.
5. Pin the new contract with unit tests, runtime parity adjustments, and the repository CI suite.
