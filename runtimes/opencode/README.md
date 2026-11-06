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
python3 scripts/pluginroot.py register opencode "$(pwd)"   # trusted plugin root (A5, #33)
```

The last line is required: the atlas INIT reads its plugin root from that receipt and fails
closed without it. Do not run Atlas with this checkout as the target — a root that overlaps the
working directory is refused.

## Model tiers on opencode

The Claude Code target expresses tiers as `model: opus` / `model: sonnet` in each role file's
frontmatter (see "Model tiers" in the root `README.md` for the criterion and the full table).
**These role files deliberately carry no `model:` key**, because opencode is provider-agnostic: a
given install may have no Anthropic provider at all (a real, measured case — `opencode models` on
the development machine returned 152 models, none of them Anthropic). Hardcoding a provider/model
string here would break every install that does not happen to have that provider.

Do **not** hand-pick the models. Which of your ~150 models can even *hold* a role is a
capability question, not a taste question, and the answer changes whenever your provider set does.
`scripts/opencode_tiers.py` derives it:

```bash
python3 scripts/opencode_tiers.py                                  # show the picks + the evidence
python3 scripts/opencode_tiers.py --apply ~/.config/opencode/opencode.json
```

It reads `opencode models --verbose` and applies the policy mechanically:

- **Eligibility is a correctness gate, not a preference.** A model without
  `capabilities.toolcall` cannot read a file, run a command, or return a structured result — it
  does not do the job badly, it *cannot* do the job. Same for `status != active`, a context below
  32 k (the packet does not fit) and an output cap below 4 k (the diff truncates). Measured on one
  real install: **151 models considered, 110 eligible, 41 rejected.**
- **Strong tier** (`elite-coder`, `planner`, all four critics) ranks on `reasoning` →
  `interleaved` → context → output. **Cost is deliberately not a term**: these roles exist because
  their output is not mechanically falsifiable, so choosing a cheaper one is the exact inversion
  the whole policy was written to correct.
- **Fast tier** (`context-scout`) ranks on **not**-`reasoning` first, then cost, then context. Cost
  is only the second term for a measured reason: of those 110 eligible models, **79 reported
  `cost: 0`**, because that field collapses "genuinely free" and "price not reported" into one
  value. Ranking on cost alone therefore fell through to an alphabetical tie-break and handed the
  *mechanical* role a premium reasoning model — backwards. `capabilities.reasoning` is populated
  for every model, so it is the term that can actually carry the decision.
- **Every pick is PROVEN, not trusted.** `capabilities`/`status` come from a catalogue that goes
  stale: measured 2026-09-12, `nvidia/mistralai/ministral-14b-instruct-2512` reported
  `status: "active"`, was selected, written into a live config, and failed the first real dispatch
  with **HTTP 410 Gone — "reached its end of life on 2026-07-27"** — six weeks dead, still listed.
  So the selector makes one minimal real call per candidate and walks down the ranked list until a
  model actually answers, printing every one it had to skip. On that same install **34 of the 110
  "eligible" models failed a real call**, including the top-ranked one. Use `--no-verify` to skip
  the probe; the report then says plainly that the picks rest on the catalogue alone.
- **It degrades loudly.** One eligible model → every role takes it and the report says `DEGRADED`.
  Zero → it writes no config and exits non-zero, because a wrong tier is worse than no tier.

The ranking half is pure and unit-tested (`tests/test_opencode_tiers.py`), so the decision is
reproducible without a network call.

## Known, live-observed differences from the Claude Code target

- No `SessionStart` hook: the INIT stage itself exports `ATLAS_PLUGIN_ROOT` / `ATLAS_SESSION_ID`
  / `PYTHONPATH` / `PYTHONSAFEPATH` / `PYTHONNOUSERSITE` once, relying on opencode's `Bash` tool
  running a **persistent** shell session for the rest of the run. `ATLAS_PLUGIN_ROOT` is read
  from the plugin-root receipt (`scripts/pluginroot.py`; A5, #33), never computed from the
  target's working directory and never a literal developer path. A development checkout is
  registered once with `python3 scripts/pluginroot.py register opencode "$PWD"`.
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
