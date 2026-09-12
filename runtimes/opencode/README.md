# atlas-orchestrator on opencode (secondary runtime)

This directory is the **opencode port** of atlas-orchestrator. It exists so this repository can serve
**two** hosts from one source tree without either one corrupting the other:

- **Claude Code** (primary, packaged) — `.claude-plugin/plugin.json` + `agents/*.md` +
  `skills/atlas*/SKILL.md` at the repo root. This is what `make ci` tests and what
  `claude plugin install atlas-orchestrator@atlas-orchestrator` ships. **Do not edit these files to target
  opencode** — an earlier attempt did exactly that (see CHANGELOG / git history around the
  `opencode-port` branch) and it broke the Claude Code plugin outright: 14 of this repo's own
  tests went red because `skills/atlas*/SKILL.md` stopped matching Claude Code's tool surface
  (`Agent`/`AskUserQuestion`/`BashOutput` replaced with opencode's `task`/`question`, dispatch
  names losing their `atlas-orchestrator:` prefix, etc).
- **opencode** (secondary, this directory) — `runtimes/opencode/agent/*.md` (7 role files) +
  `runtimes/opencode/skill/{atlas,atlas-weave,atlas-resume}/SKILL.md`.

Both targets share the exact same `scripts/` Python backbone unmodified — that package is
host-neutral by design (see `AGENTS.md`, "The agentic backbone") and needs no per-host fork.
Only the thin orchestrator prose (tool wire-names, dispatch syntax, hook-vs-persistent-shell
env setup) differs between the two, which is why it lives in two small, separately-tested
trees instead of one file trying to serve both.

## Install (local/dev)

opencode has no plugin-root auto-discovery equivalent to Claude Code's; role/skill files are
read from `~/.config/opencode/{agent,skills}/`. Symlink (preferred, so repo edits apply live)
or copy this tree there:

```bash
ln -sfn "$(pwd)/runtimes/opencode/agent"/*.md ~/.config/opencode/agent/   # per-file symlinks
mkdir -p ~/.config/opencode/skills
for d in atlas atlas-weave atlas-resume; do
  ln -sfn "$(pwd)/runtimes/opencode/skill/$d" ~/.config/opencode/skills/"$d"
done
```

## Model tiers on opencode

The Claude Code target expresses tiers as `model: opus` / `model: sonnet` in each role file's
frontmatter (see "Model tiers" in the root `README.md` for the criterion and the full table).
**These role files deliberately carry no `model:` key**, because opencode is provider-agnostic: a
given install may have no Anthropic provider at all (a real, measured case — `opencode models` on
the development machine returned 152 models, none of them Anthropic). Hardcoding a provider/model
string here would break every install that does not happen to have that provider.

Apply the tiers in **your own** `~/.config/opencode/opencode.json` instead, which is not committed:

```jsonc
{
  "agent": {
    "elite-coder":         { "model": "<your strongest available model>" },
    "planner":             { "model": "<your strongest available model>" },
    "correctness-critic":  { "model": "<your strongest available model>" },
    "code-quality-critic": { "model": "<your strongest available model>" },
    "security-critic":     { "model": "<your strongest available model>" },
    "integration-critic":  { "model": "<your strongest available model>" },
    "context-scout":       { "model": "<a fast, cheap model>" }
  }
}
```

The **policy** is portable even when the model names are not: the write-capable role and the
planner must never be the weakest thing you have, and `context-scout` is the only role whose
failure a deterministic gate reliably catches.

## Known, live-observed differences from the Claude Code target

- No `SessionStart` hook: the INIT stage itself exports `ATLAS_PLUGIN_ROOT` / `ATLAS_SESSION_ID`
  / `PYTHONPATH` / `PYTHONSAFEPATH` / `PYTHONNOUSERSITE` once, relying on opencode's `Bash` tool
  running a **persistent** shell session for the rest of the run. `ATLAS_PLUGIN_ROOT` is
  computed (`git rev-parse --show-toplevel`), never a literal path — a hardcoded developer path
  here previously broke every install but the one it was written on.
- No backgrounded-Bash/poll pattern: `runcheck`'s long verify step runs as one synchronous
  `Bash` call with the tool's largest accepted timeout, since opencode's `Bash` has no
  background-and-poll equivalent to Claude Code's `BashOutput`.
- Bash does **not** expand `$ATLAS_SESSION_ID`/`$ATLAS_PLUGIN_ROOT` inside a quoted `<<'PY'`
  heredoc — the orchestrating model must substitute the literal current value itself inside such
  blocks (see the SUBSTITUTION RULE near the top of `skill/atlas/SKILL.md`). Observed live: the
  first run without this rule created a ledger directory literally named `$ATLAS_SESSION_ID`.
- Some opencode-hosted models do not reliably call the `question` tool: the three human gates
  fall back to stating the exact options as plain text and stopping (the user's next message is
  read as the answer) whenever a turn would otherwise end with no visible prompt.

## Not currently supported: Kimi CLI

Kimi CLI support was fully retired in the 2026-08-20 Kimi -> Claude Code migration
(`docs/superpowers/plans/2026-08-20-kimi-to-claude-code-migration-blueprint.md`) — the old
Kimi-era plugin manifest directory is gone, along with the Kimi-specific hooks and the
`agents/`-by-reference dispatch layer it required. Reviving it is a separate, larger undertaking
(rebuilding a third target from the historical design, not a file restore) and has not been
attempted here.
