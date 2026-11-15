# atlas-orchestrator on opencode (secondary runtime)

This directory is the **opencode port** of atlas-orchestrator. It exists so this repository can serve
**two** hosts from one source tree without either one corrupting the other:

- **Claude Code** (primary, packaged) — `.claude-plugin/plugin.json` + `agents/*.md` +
  `skills/atlas*/SKILL.md` at the repo root. This is what `make ci` tests and what
  `claude plugin install atlas-orchestrator@atlas-orchestrator` ships. **Do not edit these files to target
  opencode** — an earlier attempt did exactly that (see CHANGELOG / git history around the
  `opencode-port` branch) and it broke the Claude Code plugin outright: 14 of this repo's own
  tests went red because `skills/atlas*/SKILL.md` stopped matching Claude Code's tool surface
  (`Agent`/`AskUserQuestion`/`BashOutput` replaced with opencode's own dispatch and question
  tools, dispatch names losing their `atlas-orchestrator:` prefix, etc).
- **opencode** (secondary, this directory) — `runtimes/opencode/agent/*.md` (7 role files) +
  `runtimes/opencode/skill/{atlas,atlas-weave,atlas-resume}/SKILL.md`.

Both targets share the exact same `scripts/` Python backbone unmodified — that package is
host-neutral by design (see `AGENTS.md`, "The agentic backbone") and needs no per-host fork.
Only the thin orchestrator prose (tool wire-names, dispatch syntax, hook-vs-persistent-shell
env setup) differs between the two, which is why it lives in two small, separately-tested
trees instead of one file trying to serve both.

## OpenCode version and tool names

This port targets **OpenCode 2.2.5 or later** (recorded as `minimum_versions.opencode` in
`references/host-support.json`; 2.2.5 is the release the acceptance run measured). OpenCode v2
renamed two tools, and the SKILL and role files use the v2 names:

| v1 name | v2 name | what changed |
| --- | --- | --- |
| `bash` | `shell` | the tool and its permission action |
| `task` | `subagent` | the tool and its permission action; it takes `agent` where `task` took `subagent_type` |

The other names the port uses are unchanged: `read`, `write`, `edit`, `grep`, `glob`,
`question`, `websearch`, `webfetch`, `skill`. In a role's `permission` map, `edit` governs the
`write` and `edit` tools alike. `todowrite` is not available by default on v2 and is not among
the permission actions `opencode debug agents` reported on 2.2.5, so no role map names it.
OpenCode 2.2.5 still translates the v1 permission keys in an agent file, but this port does not
rely on that. Source: the rename map and permission translation in the OpenCode 2.2.5 binary,
and `opencode debug agents` on that release (#62).

**An older OpenCode is refused, not merely untargeted.** On a host that predates the rename,
`subagent: deny` names no tool. The read-only roles still fail closed there, because their maps
open with `"*": deny`, but `elite-coder` has no catch-all, so v1's `task` tool would fall
through to the host's default allow and the writable role could dispatch. The atlas INIT
therefore runs `scripts/opencode_version.py`, which asks the `opencode` on `PATH` for
`--version` and compares the answer with the recorded minimum. An older host, or a version it
cannot read, stops the run with `ATLAS-PRECONDITION-FAILED`. Two limits: it judges the
`opencode` on `PATH`, which is the running host only when OpenCode was started from `PATH`;
and it stops an atlas run, not a role file dispatched by hand outside one.

## Role permissions: deny by default

OpenCode puts its own default rules in front of every agent, and the first of them allows
every action. A role's `permission` map only overrides the actions it names, so a map that
lists a few denials leaves everything else allowed. Every read-only role here (`context-scout`,
`planner` and the four critics) therefore opens its map with `"*": deny` and then allows only
what it needs: `read`, `grep`, `glob`, plus `shell` for `context-scout` and `webfetch` /
`websearch` for `planner`. The catch-all has to come **first** because OpenCode applies the
last matching rule. `elite-coder` carries no catch-all: it allows `read`, `shell` and `edit`
and denies `subagent` and `question`.

`scripts/opencode_roles.py` checks these maps (`python3 scripts/opencode_roles.py`), and
`tests/test_opencode_roles.py` runs it on the committed role files. A grant is judged by the
rule OpenCode would apply, not by the key text: a later wildcard that cancels a grant
(`r*: deny` after `read: allow`) or reopens a denial is reported. The check also refuses a key
that names no v2 action, and any frontmatter key other than `description`, `mode` and
`permission`: OpenCode still folds the legacy `tools` map into an agent's permission rules, so
such a key could widen a role while its `permission` block stays clean. It checks the text of
the files; it does not run OpenCode. To see the effective ruleset on an install, run
`opencode debug agents`: a read-only role's list should show its own `*` deny after OpenCode's
default `*` allow, followed by the role's allows.

One consequence to know: `"*": deny` also denies `external_directory`, so a read-only role
cannot read outside the directory OpenCode was started in. An isolated run's worktree lives
under `.atlas/` inside the target, so it is reachable; a review root placed elsewhere (a
throwaway sandbox outside the target) is not, and its critics then judge from the diff in their
packet alone.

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
working directory is refused. The INIT also needs `opencode` on `PATH` (it reads the host's
version from it, see "OpenCode version and tool names" above).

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
  / `PYTHONPATH` / `PYTHONSAFEPATH` / `PYTHONNOUSERSITE` once, relying on opencode's `shell` tool
  running a **persistent** shell session for the rest of the run. `ATLAS_PLUGIN_ROOT` is read
  from the plugin-root receipt (`scripts/pluginroot.py`; A5, #33), never computed from the
  target's working directory and never a literal developer path. A development checkout is
  registered once with `python3 scripts/pluginroot.py register opencode "$PWD"`.
- No background-and-poll pattern: `runcheck`'s long verify step runs as one synchronous
  `shell` call with an explicit `timeout: 600000`. The port never sets the tool's background
  option and never polls, where the Claude Code target uses `BashOutput`.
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
