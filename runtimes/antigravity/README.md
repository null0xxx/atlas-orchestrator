# Atlas on Antigravity

This directory contains the **Antigravity runtime adapter** for `atlas-orchestrator`. It establishes Antigravity as a first-class host platform alongside Claude Code, Codex, and OpenCode, without compromising host isolation or core deterministic verification.

The [Atlas skill](skill/atlas/SKILL.md), [Weave skill](skill/atlas-weave/SKILL.md), [resume skill](skill/atlas-resume/SKILL.md), [grill-me skill](skill/grill-me/SKILL.md), and [grilling skill](skill/grilling/SKILL.md) preserve the shared deterministic Python core in `scripts/`. They map execution to Antigravity's native tool primitives, lifecycle hooks, and asynchronous subagent model.

---

## 1. Native Tool Wire-Mapping

Antigravity uses native tools rather than generic or foreign tool primitives:

| Host Primitive | Antigravity Tool | Operational Semantics |
|---|---|---|
| `Bash` | `run_command` | Executes shell commands in isolated sessions. Long-running or heavy operations execute with `WaitMsBeforeAsync` up to 10000ms. Subprocess environments enforce `PYTHONSAFEPATH=1 PYTHONNOUSERSITE=1`. |
| `Read` | `read_file` | Read-only file inspection with line-level range slicing (`StartLine`, `EndLine`). |
| `Write` | `write_file` | File creation/replacement. Permitted strictly in the root orchestrator and the isolated `elite-coder` role. |
| `Edit` | `edit_file` | Atomic targeted replacement of contiguous text blocks using exact character matching. |
| `Agent` | `invoke_subagent` | Asynchronous subagent dispatch. The parent agent receives completion notifications reactively without busy-polling. |
| `AskUserQuestion` | `ask_question` | Interactive structured questions (`questions` array with options) or direct user clarification in chat. |
| Task State | Task Artifacts | Rich markdown and execution reports written to `<appDataDir>/brain/<conversation-id>`. |

---

## 2. Worker Roles & Antigravity Model Tiers

All seven worker roles defined in `agents/*.md` are auto-discovered by Antigravity and dispatched by their frontmatter `name`. Model tiers are assigned based on role responsibility:

| Role | Subagent Type | Antigravity Model | Effort / Mode | Rationale |
|---|---|---|---|---|
| `context-scout` | `context-scout` | `flash` | Fast / Recon | Read-only grounding of target repository conventions, ASTs, and constraints. |
| `elite-coder` | `elite-coder` | `pro` / `inherit` | High / Coding | Sole write-capable role; implements changes strictly within scoped worktree and self-verifies. |
| `planner` | `planner` | `pro` / `inherit` | High / Reasoning | Decomposes task packet into file-disjoint plan-DAG for multi-agent execution. |
| `correctness-critic` | `correctness-critic` | `pro` / `inherit` | High / Logic | Adversarially checks diff behavior against intent criteria beyond deterministic test floor. |
| `code-quality-critic` | `code-quality-critic` | `flash` / `inherit` | High / Style | Audits maintainability, dead abstractions, and project conventions after quality linting. |
| `security-critic` | `security-critic` | `pro` / `inherit` | High / Security | Evaluates adversarial attack surfaces, secret leaks, injection sinks, and SAST findings. |
| `integration-critic` | `integration-critic` | `pro` / `inherit` | High / Seams | Inspects cross-file seams and emergent regressions in combined multi-node diffs. |

---

## 3. Lifecycle Hooks (`hooks.json`)

Antigravity executes external lifecycle hooks configured in the root `hooks.json` using protojson on `stdin` and `stdout`:

- **`SessionStart`**: Runs `hooks/init-env.sh` (validates Python isolation and interpreter capabilities) and `hooks/session-resume.sh` (inspects `.atlas/` for unfinished runs and injects an alert step).
- **`PreToolUse`**: Matches `run_command` and invokes `hooks/guard-destructive.sh` to block catastrophic patterns (`rm -rf /`, raw disk writes, fork bombs). Emits `{"decision": "deny"}` or `{"decision": "allow"}`.
- **`PostToolUse`**: Matches `*` and executes `hooks/telemetry.sh` to record non-blocking audit signals to `.atlas/<run_id>/hooks.jsonl`. Emits `{}`.

---

## 4. Deterministic Verification Gate

The core verification gate in `scripts/verdict.py` remains completely deterministic across all six lenses:
1. **Lens 1 (Correctness)**: `runcheck.py` test suite execution, requirement coverage, test count > 0.
2. **Lens 2 (Quality)**: `quality.py` lint checks, missing test heuristics, placeholder bans.
3. **Lens 3 (Security)**: `sast.py` AST security analysis.
4. **Lens 4 (Path Integrity)**: `pathcheck.py` path boundary checks.
5. **Lens 5 (Syntax/AST)**: `astlens.py` and `syntaxlens.py` multi-language parse validation.
6. **Lens 6 (Critic Consensus)**: Adversarial critic consensus from isolated child subagents.

No LLM evaluates pass/fail. The orchestrator advances to `OUTPUT` only when all lenses verify green.
