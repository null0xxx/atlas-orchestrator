# atlas-orchestrator Architecture

> Current multi-host architecture (`v5.1.0`). Historical note: the plugin originated on the Kimi CLI Node.js runtime (retired 2026-08-20; see [kimi-runtime.md](kimi-runtime.md) for that archived runtime record).

## The problem

On medium and large tasks a single agent's context fills with research, design, edits, and error-fixing until intermediate reasoning is compressed away. Orchestration state held only in conversation history is lost on compaction or crash, parallel delegation without a contract drops results, and a single model grading its own code cannot be trusted to catch subtle defects.

## Multi-host architecture

atlas-orchestrator targets **four supported hosts** declared in `references/host-support.json` — **Claude Code**, **Codex**, **OpenCode**, and **Antigravity CLI** — all rendered from shared skill templates under `references/host-sources/` and host profiles under `references/host-profiles/` by `scripts/hostbundle.py` (and installed/managed via `scripts/atlasctl.py`).

Every host publishes the same **three skills** (`atlas`, `atlas-weave`, `atlas-resume`) through its native layout (`skills/`, `runtimes/codex/skill/`, `runtimes/opencode/skill/`, and `dist/antigravity/`). Live release and install-lifecycle evidence is tracked in [release-host-evidence.md](release-host-evidence.md) and the [B10 acceptance matrix](host-evidence/acceptance/matrix.md).

## Core layers

1. **Root SKILL state machine (`skills/atlas/SKILL.md`, `scripts/atlasrun.py`):** A single root orchestrator drives the deterministic state machine (`INIT → INTENT_CAPTURED → [CLARIFY] → TRIAGED → GROUNDED → CODED → VERIFIED → [REFINE]* → OUTPUT`). It freezes intent, delegates via **name-based subagent dispatch** against `agents/` where each role file's frontmatter enforces its real tool and model permissions (see [claude-agent-dispatch.md](claude-agent-dispatch.md)), and performs all synthesis and ledger persistence itself. Subagents never spawn nested subagents.
2. **Pure functional verification core (`scripts/verdict.py`, `scripts/floorsynth.py`, `scripts/fsm.py`):** Stdlib-only Python 3.12 pure cores with thin I/O shells. `scripts/verdict.py` owns the pass/fail decision (`verdict.merge`/`gate`), `scripts/floorsynth.py` synthesizes deterministic floor defects, and `scripts/fsm.py` defines legal stage transitions from the canonical stage list. **No LLM ever computes pass or fail.**
3. **6-lens verification harness ([rubric.md](rubric.md)):** Three isolated adversarial critics (`correctness`, `code-quality`, `security`) paired with deterministic floor gates (`scripts/runcheck.py`, `scripts/astlens.py`, `scripts/syntaxlens.py`, `scripts/reqcoverage.py`, `scripts/pathcheck.py`, `scripts/quality.py`, and fail-open SAST via `scripts/sast.py`). Any blocking defect forces a bounded refine pass (`MAX_PASSES=2`), or degrades honestly to `UNVERIFIED`.
4. **ATLAS-WEAVE multi-agent meta-machine (`skills/atlas-weave/SKILL.md`, [atlas-weave.md](atlas-weave.md)):** Decomposes larger work into a file-disjoint plan-DAG, runs ≤3 concurrent inner `atlas` node runs, and integrates them through a combined-tree differential gate — degrading identically to single-run `atlas` on a 1-node DAG.
5. **Agentic backbone & durable on-disk ledger:**
   - `scripts/ctxstore.py` persists run state in an append-only ledger under `.atlas/<run_id>/`, enabling crash and compaction resumption via `skills/atlas-resume/SKILL.md`.
   - `scripts/contextgraph.py` builds a pure read-time projection of the ledger and tool/error events (`hooks/telemetry.sh` → `scripts/telemetry_route.py` and orchestrator `scripts/ctxevents.py` → `.atlas/<run_id>/hooks.jsonl`), injected as SAFE-2 data into the coder packet at `CODED` and recomputed on each `REFINE` pass.
   - `scripts/rollback_driver.py` provides two-phase forward-only rollback confined strictly to the isolated worktree (never auto-reverting or auto-applying to a user's real tree).
   - `scripts/safewrap.py` is the canonical SAFE-2 wrapper fencing untrusted repository and tool text before it reaches model prompts.
6. **Pinned internal engineering skills (`references/upstream-skills/`, `scripts/activation_contract.py`):** Pinned upstream Matt Pocock engineering skills verified against `references/upstream-skills/provenance.json` are injected internally by stage and role as SAFE-2 data, with separate selected, loaded, claimed, and observed activation layers. Activations are advisory only and never feed `verdict.merge`/`gate`.

## Execution, Isolation & Verification Floor

Deterministic execution and change-attribution modules back the harness:

- **Restricted execution (`scripts/isolrun.py`):** Runs target commands without network and/or with restricted writes using `bwrap`, a stdlib-built classic seccomp BPF socket/syscall allowlist, and Linux Landlock (`landlock_create_ruleset` / `landlock_add_rule` / `landlock_restrict_self`). Every requested restriction is proven by an active pre-execution probe under the identical wrapper prefix (`proved`, `gap`, or `violated` — never assumed from primitive selection).
- **Resource capping (`scripts/proccap.py`):** Enforces a cgroup v2 resident-memory cap (`MemoryMax` with `MemorySwapMax=0`) via `systemd-run --scope` (falling back fail-open when unavailable), process-group timeout teardown, and kernel `memory.events.local` OOM-kill detection.
- **Change isolation & differential evidence (`scripts/presnap.py`, `scripts/reproduction.py`, `scripts/redgreen.py`):** `scripts/presnap.py` takes temporary-index pre/post snapshots without mutating the user's index so out-of-scope checks attribute only the coder's own changes; `scripts/reproduction.py` captures baseline bugfix failures in a disposable baseline worktree under `scripts/isolrun.py`; `scripts/redgreen.py` executes new and changed tests against baseline vs. candidate trees under restricted execution to verify red-to-green transitions.
- **Syntax & AST lenses (`scripts/astlens.py`, `scripts/syntaxlens.py`):** Deterministic Python AST and multi-language syntax verification folded into the floor.
- **Import isolation (`hooks/init-env.sh`):** Session initialization pins `PYTHONPATH` to the plugin root alongside `PYTHONSAFEPATH=1` and `PYTHONNOUSERSITE=1` (CPython 3.11+ required) so untrusted target directories cannot shadow `scripts/verdict.py`; `proccap.target_env` restores the ambient environment before executing target builds.
- **Named Trusted Operator Boundary (`scripts/suiterun.py:88`):** Shell execution in `scripts/suiterun.py` (alongside `scripts/runcheck.py`) runs the operator-supplied `verify_cmd` from internal/harness callers by design. This execution perimeter is an intentional trusted boundary formalized in [ADR-0001](../docs/adr/0001-suiterun-trusted-boundary.md). Any execution failure, timeout, or cap exhaustion degrades safely to `{}` without privilege escalation or false greens.

## Design principles & limits

- **Host-native extension points only:** No binary patches or custom runtimes; every host bundle uses its platform's native plugin, skill, agent, and hook interfaces.
- **Compaction- and crash-resistant:** Durable run state lives on disk under `.atlas/<run_id>/`; resumption reads the ledger, never conversation memory.
- **Human-gated mutations:** Headless runs execute in an isolated worktree; interactive runs require pre-CODE approval; nothing is silently auto-applied to the user's tree.
- **Honest about limits:** The deterministic floor blocks mechanically detectable defects; judgment-only defects remain a named residual, mitigated by isolated critics but not eliminated.

## What it is not

No custom subagent runtime; no nested delegation; no host-binary patching; not an anti-Goodhart guarantee. See [`PLAN.md`](../PLAN.md) §1 for the original non-goals and §4 for the harness design.
