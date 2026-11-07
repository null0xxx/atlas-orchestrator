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

---

## 5. Installation (native `agy` plugin)

`scripts/atlasctl.py` installs Atlas into Antigravity through Antigravity's own plugin manager, so the
install appears in `agy plugin list` like any other plugin:

```bash
python3 scripts/atlasctl.py plan  --hosts antigravity   # read-only preview, including the migration below
python3 scripts/atlasctl.py apply --hosts antigravity   # agy plugin install <managed checkout>/dist/antigravity
python3 scripts/atlasctl.py rollback                    # restore the previous state
```

`apply` updates the managed checkout and runs `agy plugin install <checkout>/dist/antigravity`, the generated
bundle. agy copies it to `~/.gemini/config/plugins/atlas-orchestrator`; `apply` reads that path back from
`agy plugin list --json` and records it as the trusted Antigravity plugin root in
`~/.local/share/atlas-orchestrator/plugin-roots.json` (`scripts/pluginroot.py`). A second `apply` whose bundle is
byte-identical to the installed copy changes nothing and does not call `agy plugin install`.

**Upgrading from the managed symlink (v4.9.0 and earlier).** Those releases made
`~/.gemini/config/plugins/atlas-orchestrator` a bare symlink to the managed checkout. `agy plugin list` does not
report it, and `agy plugin install` refuses a symlinked destination (measured with agy 1.5.2). `apply` moves the
symlink only after `scripts/ownership.py` proves Atlas made it (the **Ownership Proof**):

- `~/.local/share/atlas-orchestrator/install.json` is valid: a completed install whose recorded revision matches the
  managed checkout's `HEAD` and whose every recorded path lies inside a host root;
- the path is **anchored**: listed in that receipt's `links`, or it is the fixed destination
  `~/.gemini/config/plugins/atlas-orchestrator` (the **legacy anchor**: v4.9.0 and earlier dropped the link from
  `links` on their next `apply`, and every later `apply` of any host writes `links` without it, so it is offered with
  any fully valid receipt);
- it is a symlink that resolves inside the recorded managed checkout; and
- no parent of the path, up to `~/.gemini`, is a symlink.

Just before the move the link is checked again (same target, same resolved path, no symlinked parent), and what was
moved is checked once more; anything that changed in between is left or put back and nothing is installed.

A proven symlink is **moved** (never deleted) into a timestamped directory under
`~/.local/share/atlas-orchestrator/backups/`. That backup path is written to
`~/.local/share/atlas-orchestrator/install.json` before the move, and then the native install runs. If the proof
fails — no receipt, a **suspicious receipt** (invalid schema, a revision/hash mismatch, a recorded path outside the
host roots), or a link the receipt does not anchor — the path is left exactly as it is. `plan` lists it under
`hosts.antigravity.native.unowned` with the reason; `apply` installs every other selected host, prints the path,
and exits **3**. Remove or move such a path yourself, then re-run `apply`. An existing file or directory at the
destination that `agy plugin list` does not report as `atlas-orchestrator` is a user file and is refused the same
way (`conflicts`).

**Restores are decided from the filesystem**, not from how far an earlier run got: a symlink restore is a no-op when
the destination already is the recorded link, and otherwise requires the backup to still hold that link — if it does
not, nothing is touched (no uninstall) and the command exits 2. Whatever occupies the destination (a native or partial
copy) is moved into the backups directory first, and only then is `agy plugin uninstall atlas-orchestrator` run, with
the destination absent, to drop agy's registry entry (measured with agy 1.5.2: it succeeds and deletes nothing). This
makes a restore safe to repeat and safe after a crash at any point.

If the native install fails, `apply` puts the symlink back and Git back to the previous revision. When anything was
set aside or the restore could not finish, `~/.local/share/atlas-orchestrator/install.json` is put back to the
pre-apply receipt (whose `current` matches the restored `HEAD`) **plus** an `antigravity_recovery` record of the
backup and every set-aside path; `apply` exits 2 and says so. The next `apply --hosts antigravity` or `rollback`
finishes an unfinished restore before doing anything else. A missing `agy` or a move across filesystems also exits 2
with a message.

**Rollback** undoes the last `apply`: a migrated symlink is put back from its backup; a previous native install is
restored with `agy plugin install <backup>` (checked by tree digest); a fresh install is set aside. If Git rollback
fails, Git returns to the revision that was checked out when rollback started. The Antigravity entry in
`~/.local/share/atlas-orchestrator/plugin-roots.json` returns to its previous value, or is dropped if that root no
longer validates. An `apply` that changed nothing carries the earlier record forward with the revision that preceded
the migration, so apply, apply, rollback restores both the symlink and the code it served. Other Antigravity plugins
and settings (for example `~/.gemini/config/config.json`) are never read or written. A second `rollback` swaps the
managed Git revision back but does not re-migrate Antigravity; run `apply` for that.

Stated limit: `rollback` re-runs every recorded host's CLI, so it needs the Claude and Codex CLIs even when only
Antigravity changed. When a previous native copy is restored, `agy plugin install <backup>` replaces the newer copy
(agy's own management; the newer copy is regenerable from its bundle).

`--workspace DIR` still creates the project-local link `DIR/.agents/plugins/atlas-orchestrator`; only the global
plugin is installed natively. A workspace link recorded by an earlier `--workspace` run does not make the receipt
suspicious. The install manager needs `agy` on `PATH` when Antigravity is selected.
