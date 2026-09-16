# Atlas on Codex

The [Atlas skill](skill/atlas/SKILL.md), [Weave skill](skill/atlas-weave/SKILL.md),
and [resume skill](skill/atlas-resume/SKILL.md) retain the shared deterministic
Python core. Codex bindings use the available shell execution/polling tools and
an isolated exec runner; they never rely on persistent exports or native role sandbox overrides.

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

All seven worker roles select the packaged [balanced profile](economy.json). It keeps the economical `gpt-5.6-luna` model and assigns reasoning depth by role; this is a starting configuration, not a claim of equal cost or proven optimal quality. The root session model is selected by the user or host session, not by this profile.

| Worker role | Model | Effort | Why |
|---|---|---|---|
| `context-scout` | `gpt-5.6-luna` | `medium` | Grounding and repository inventory are read-only. |
| `elite-coder` | `gpt-5.6-luna` | `high` | The sole worker that changes the review tree. |
| `planner` | `gpt-5.6-luna` | `high` | Its decomposition directs the later implementation. |
| `correctness-critic` | `gpt-5.6-luna` | `high` | It judges behavior beyond the deterministic floor. |
| `code-quality-critic` | `gpt-5.6-luna` | `medium` | It reviews maintainability after deterministic checks. |
| `security-critic` | `gpt-5.6-luna` | `high` | It examines adversarial paths beyond SAST coverage. |
| `integration-critic` | `gpt-5.6-luna` | `high` | It judges cross-change seams that scripts cannot fully prove. |

The local Codex catalogue lists Luna with `medium` and `high` support. The runner rejects `none`, `minimal`, and `low`; explicit overrides may select `medium`, `high`, `xhigh`, `max`, or `ultra` when their chosen model supports them. If a selected model is unavailable in another account, execution fails without a stronger-model fallback.

Use `--role-config` for default/per-role model and effort overrides; explicit `--model` and `--effort` win. Overrides inherit unspecified economy settings. No execution silently falls through to the Codex CLI's default model.

No-model-call tests cover actual CLI argument parsing, final-message capture,
schema failures, capability denial and hostile target import isolation.
Atlas's fourteen embedded Python programs remain AST-identical to OpenCode.
Weave/resume are instruction programs with explicit Codex bindings.
One subscription-backed read-only critic smoke passed; quota/quality benchmarks remain unmeasured.
