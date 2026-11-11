# Atlas on Codex

The [Atlas skill](skill/atlas/SKILL.md), [Weave skill](skill/atlas-weave/SKILL.md),
and [resume skill](skill/atlas-resume/SKILL.md) retain the shared deterministic
Python core. Codex bindings use the available shell execution/polling tools and
an isolated exec runner; they never rely on persistent exports or native role sandbox overrides.

Codex loads these skills from the native plugin alone: `codex plugin marketplace add
<checkout>` then `codex plugin add atlas-orchestrator@atlas-orchestrator` (what `atlasctl apply`
runs) copies the checkout into `~/.codex/plugins/cache/atlas-orchestrator/atlas-orchestrator/<version>/`
and lists `atlas-orchestrator:atlas`, `atlas-orchestrator:atlas-weave` and
`atlas-orchestrator:atlas-resume` once each. Do not also link them into `~/.codex/skills/`:
Codex then lists each a second time (measured, codex-cli 0.167). Details:
[skill install and discovery](../../docs/skill-install-and-discovery.md).

Resolve the plugin root from the loaded skill path, then launch every shared
Python program through the codex_roles core bootstrap. It isolates imports on
every call. Role mode reads a packet file, invokes the installed Codex CLI, and
returns only its final message. Malformed JSON, invalid critic contracts,
missing output, timeout and process failures fail closed. Atlas owns retry and gate decisions.

Full packaged contracts: [scout](roles/context-scout.md), [coder](roles/elite-coder.md),
[planner](roles/planner.md), [correctness](roles/correctness-critic.md),
[quality](roles/code-quality-critic.md), [security](roles/security-critic.md),
and [integration](roles/integration-critic.md).
Codex exec enforces read-only for every role except the workspace-write coder.
No child can escalate. User configuration, exec rules, nested agents, apps,
plugins and hooks are disabled; project MCP servers are explicitly disabled,
because remote writes bypass the filesystem sandbox. Existing CODEX_HOME
ChatGPT login is reused without API credentials or provider changes.

All seven worker roles select the packaged [quality-oriented profile](economy.json). It assigns Terra and Sol by role; this is a starting configuration, not an empirical ranking or a claim of proven optimal quality. The root session model is selected by the user or host session, not by this profile.

| Worker role | Model | Effort | Why |
|---|---|---|---|
| `context-scout` | `gpt-5.6-terra` | `medium` | Grounding and repository inventory are read-only. |
| `elite-coder` | `gpt-5.6-sol` | `high` | The sole worker that changes the review tree. |
| `planner` | `gpt-5.6-sol` | `high` | Its decomposition directs the later implementation. |
| `correctness-critic` | `gpt-5.6-sol` | `high` | It judges behavior beyond the deterministic floor. |
| `code-quality-critic` | `gpt-5.6-terra` | `high` | It reviews maintainability after deterministic checks. |
| `security-critic` | `gpt-5.6-sol` | `high` | It examines adversarial paths beyond SAST coverage. |
| `integration-critic` | `gpt-5.6-sol` | `high` | It judges cross-change seams that scripts cannot fully prove. |

The local Codex catalogue lists Terra and Sol with `medium` and `high` support. The runner rejects `none`, `minimal`, and `low`; explicit overrides may select `medium`, `high`, `xhigh`, `max`, or `ultra` when their chosen model supports them. If a selected model is unavailable in another account, execution fails without a stronger-model fallback.

Use `--role-config` for default/per-role model and effort overrides; explicit `--model` and `--effort` win. Overrides inherit unspecified economy settings. No execution silently falls through to the Codex CLI's default model.

No-model-call tests cover actual CLI argument parsing, final-message capture,
schema failures, capability denial and hostile target import isolation.
Atlas's fourteen embedded Python programs remain AST-identical to OpenCode.
Weave/resume are instruction programs with explicit Codex bindings.
One subscription-backed read-only critic smoke passed; quota/quality benchmarks remain unmeasured.
