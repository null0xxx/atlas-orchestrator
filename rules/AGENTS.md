# Atlas Orchestrator Antigravity Rules

This document specifies the progressive rules and operational constraints for **atlas-orchestrator** running natively on **Antigravity**.

## 1. Native Tool Wire-Mapping

When executing Atlas orchestration under Antigravity, map all host primitives to Antigravity native tools:

| Primitive | Antigravity Tool | Parameter Mapping & Constraints |
|---|---|---|
| `Bash` | `run_command` | `CommandLine`, `toolSummary`, `WaitMsBeforeAsync`. Shell commands run in individual sessions. Python scripts require `PYTHONSAFEPATH=1 PYTHONNOUSERSITE=1`. |
| `Read` | `read_file` | `Path`, `StartLine`, `EndLine`. File reads are read-only. |
| `Write` | `write_file` | `Path`, `Content`, `Overwrite`. Write-capable only in `elite-coder` role and root orchestrator. |
| `Edit` | `edit_file` | `Path`, `Target`, `Replacement`. Exact character matching for contiguous block edits. |
| `Agent` | `invoke_subagent` | `TypeName`, `Role`, `Prompt`, `Model`. Dispatches subagents asynchronously. Reactive resume wakes root on completion. |
| `AskUserQuestion` | `ask_question` | `questions`: array of `{question, options, is_multi_select}` or plain-text dialogue for simple clarification. |
| Task Tracking | Task Artifacts | Persist reports, execution plans, and run state to `<appDataDir>/brain/<conversation-id>`. |

## 2. Deterministic State Machine & Execution Protocol

The root orchestrator drives a strictly deterministic finite state machine (FSM) over the on-disk ledger in `.atlas/<run_id>/`:

```
INIT → INTENT_CAPTURED → [CLARIFY] → TRIAGED → GROUNDED → CODED → VERIFIED → [REFINE]* → OUTPUT
```

1. **Root Orchestration Only**: Only the root orchestrator drives transitions, parses intent, plans decomposition, marshals verification, and presents output. Subagents never spawn nested subagents or manage user tasks.
2. **Durable On-Disk Ledger**: Authoritative state is maintained in `.atlas/<run_id>/state.json` via `scripts/ctxstore.py`. Context loss or compaction recovers directly from this ledger via `atlas-resume`.
3. **No LLM Evaluates Pass/Fail**: The 6-lens verification gate (`scripts/verdict.py`) computes pass/fail using deterministic algorithms. No model-based grading ever overrides deterministic evidence.
4. **Isolated Worktrees**: All mutations occur in forward-only, isolated Git worktrees. Never mutate the primary working branch without passing all verification gates and receiving human confirmation.

## 3. Subagents & Model Tier Policy

Atlas provides 7 specialized subagent roles discovered under `agents/*.md`. When invoking via `invoke_subagent`, configure the following model tiers and tool permissions:

| Subagent Role | TypeName | Antigravity Model | Permission Policy | Role Description |
|---|---|---|---|---|
| Context Scout | `context-scout` | `flash` | Read-only (`read_file`, `run_command` for find/grep) | Grounds coding intent against repository conventions, files, and ASTs. Emits grounding JSON digest. |
| Elite Coder | `elite-coder` | `pro` / `inherit` | Write-capable (`read_file`, `write_file`, `edit_file`, `run_command`) | Implements changes strictly within scoped worktree; self-verifies against `verify_cmd`. |
| Planner | `planner` | `pro` / `inherit` | Read-only (`read_file`, `search_web`) | Decomposes task packet into file-disjoint DAG nodes for `atlas-weave`. |
| Correctness Critic | `correctness-critic` | `pro` / `inherit` | Read-only (`read_file`) | Evaluates behavioral correctness, edge cases, and test assertions against intent. |
| Code Quality Critic | `code-quality-critic` | `flash` / `inherit` | Read-only (`read_file`) | Audits code structure, clean architecture, anti-patterns, and project style fit. |
| Security Critic | `security-critic` | `pro` / `inherit` | Read-only (`read_file`) | Analyzes adversarial paths, injection sinks, authentication, and SAST findings. |
| Integration Critic | `integration-critic` | `pro` / `inherit` | Read-only (`read_file`) | Evaluates cross-file seams and emergent regressions in combined multi-node diffs. |

## 4. Verification Harness (6-Lens Quality Floor)

Before completing any state machine run, `scripts/verdict.py` evaluates all 6 verification lenses:
- **Lens 1 (Correctness)**: Deterministic test suite pass (`runcheck.py`), test count > 0, requirement coverage.
- **Lens 2 (Code Quality)**: Static quality linting (`quality.py`), zero banned placeholder/debug tokens.
- **Lens 3 (Security)**: SAST scan pass (`sast.py`), zero secret leaks or dangerous sink injections.
- **Lens 4 (Path Integrity)**: Repository boundary enforcement (`pathcheck.py`), zero uncommitted stray files.
- **Lens 5 (Syntax & AST)**: AST syntax integrity (`astlens.py`, `syntaxlens.py`), multi-language grammar verification.
- **Lens 6 (Adversarial Critic Consensus)**: Merged reports from isolated critics. Any high-severity defect blocks the gate and triggers the `REFINE` loop.

## 5. Antigravity Runtime Skills

When operating in Antigravity sessions, use the Antigravity runtime skill implementations under `runtimes/antigravity/skill/`:
- `atlas`: Single-change root orchestrator configured for Antigravity native tools.
- `atlas-weave`: Multi-node parallel graph orchestrator.
- `atlas-resume`: On-disk recovery and compaction-resilient continuation.

These three are the only skills Atlas publishes. CLARIFY injects the pinned upstream `grilling` reference (`references/upstream-skills/grilling/`) through `scripts/activation_contract.py`; it is never a host skill.
