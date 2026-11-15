# Host bundles — generated artifacts for all four hosts

`scripts/hostbundle.py` produces every host's orchestrator artifacts from shared
sources plus a host profile (pure data under `references/host-profiles/`):

- **Claude Code, Codex and OpenCode** (`layout: in-tree`) consume their files in
  place: the repository root (`skills/<name>/SKILL.md`, `agents/<role>.md`),
  `runtimes/codex/skill/` + `runtimes/codex/roles/`, and
  `runtimes/opencode/skill/` + `runtimes/opencode/agent/`. Each of those files is
  rendered from ONE template under `references/host-sources/` (see below), so the
  installers and hosts keep reading exactly the paths and bytes they always did.
- **Antigravity** gets a self-contained plugin root, `dist/antigravity/`, built
  from the rendered Claude Code sources with its own tool names, grants and model
  tiers (`references/host-profiles/antigravity.json`).

## Commands

```bash
make host-bundles               # render the three in-tree hosts in place, rebuild dist/antigravity/
make host-bundles-verify        # all four hosts; exit 1 on any difference (part of make ci)
make antigravity-bundle         # regenerate dist/antigravity/ only (removes the old tree first)
make antigravity-bundle-verify  # Antigravity only; exit 1 on any difference
```

## Shared sources (ticket B8, #47)

The three first-party skills and the seven role definitions are kept once, as
templates `references/host-sources/skills/<name>.md.tmpl` and
`references/host-sources/agents/<role>.md.tmpl`; `references/host-sources/sources.json`
lists the hosts and names, and an unlisted or missing template is a build error.
Text every host shares is written once. Where hosts differ (frontmatter a host
consumes, tool wire names, dispatch mechanics, sandbox statements) the template
holds a host region, each alternative naming the hosts it serves:

```text
<!-- atlas-host: claude -->
...Claude Code lines...
<!-- atlas-host: codex opencode -->
...lines Codex and OpenCode share...
<!-- atlas-host-end -->
```

Every region must name every declared host exactly once (`scripts/hosttemplate.py`
refuses anything else, naming the line). The `.md.tmpl` suffix keeps templates
out of every host's skill discovery. **Edit the template, never a generated file:**
`make host-bundles` re-renders, and `make ci` (`host-bundles-verify`) fails on any
generated file that differs from its template. The templates were created by
`hosttemplate.merge` from the four host variants as they stood at `d320857`; the
first render reproduced every tracked file byte for byte.

Limits, stated so they are not overread: verify compares only each in-tree
host's own generated files (other files in `runtimes/codex/skill/` and
`runtimes/opencode/skill/` are not generated and are not flagged); an in-place
write replaces each file atomically but not the set as a whole, so an
interrupted `make host-bundles` can leave a mix that the next verify reports.
The in-tree hosts' frontmatter, grants and models are checked by their own
packaging tests in `make ci`; the Antigravity bundle invariants below apply to
the bundle only.

The generator refuses to write into an existing directory and writes through a
sibling temp directory renamed into place, so a failed build leaves nothing
behind. Output is sorted and timestamp-free: two builds of one source tree are
byte-identical. `tests/test_hostbundle.py` pins this, and its
`TestCommittedBundle` runs verify mode against the tracked bundle in `make ci`,
so **any change to a shared template must be followed by `make host-bundles`,
and any change to a source only the Antigravity bundle carries (`rules/`,
`hooks/`, the runtime modules under `scripts/`, the carried references) by
`make antigravity-bundle`** and the regenerated
tree committed with it.

## Antigravity bundle (`dist/antigravity/`)

`dist/` is scanned by no host from the repository root: Claude Code reads
`skills/`, `agents/` and `hooks/` at the root, and Antigravity reads the root
`skills/`, `agents/`, `rules/` and `hooks.json`. Measured with agy 1.5.2 on
2026-11-06, the root report is unchanged by the bundle (`skills=119` then; B9
(#48) has since removed the vendored catalogue, so the root `skills/` holds only
the three first-party skills -- not re-measured with agy), and the bundle itself
passes strict validation:

```json
{"exit": 0, "errors": 0, "warnings": 0, "components": {"agents": 7, "hooks": 1, "mcpServers": 0, "rules": 1, "sidecars": 0, "skills": 3}}
```

The only finding is a note that the manifest has no logo.

What it contains:

- `.antigravity-plugin/plugin.json`: the canonical Antigravity manifest with
  `suggestedPrompts` capped at three.
- `skills/`: only `atlas`, `atlas-weave` and `atlas-resume`. A skill whose
  canonical `SKILL.md` would exceed the 24,000-byte load limit is split at its
  `##`/`###` headings into numbered stage reference files under
  `skills/<name>/references/`; the `SKILL.md` keeps the lead and an ordered index
  telling the model to read the non-stage sections now and each stage file on
  entering its stage. The split is lossless. Each `SKILL.md` opens with a
  generated preamble carrying the host vocabulary (below) and the dispatch
  syntax, and stating that the canonical "only Claude Code names are real" rule
  is read through that vocabulary on this host.
- `agents/`: all seven roles, with `tools:` as a YAML list of Antigravity tool
  names and Claude model aliases mapped to Antigravity tiers (`opus` to `pro`,
  `sonnet` to `flash`). Every role except `elite-coder` is read-only: it never
  holds `run_command`, `write_to_file`, `replace_file_content`,
  `multi_replace_file_content`, `invoke_subagent` or `define_subagent`, so the
  scout gets no shell on this host (the runtime names `write_file` and
  `edit_file` are forbidden to it as well). The declared names are the documented
  ones (#65, owner decision: follow the official source); the generator refuses a
  role tool outside the profile's `declarable_tools`. Each body is the canonical
  body behind a generated host note stating the real grant, what agy 1.5.6–1.5.8
  was measured to deliver for it (`read_file` for `view_file`; for the coder
  `write_file` and `edit_file`; `find_by_name`, `grep_search` and `list_dir` may
  not be delivered, and a call rejected as an unknown tool is not retried: see the
  [evidence record](antigravity-native-run-evidence.md)), how to meet shell-only
  instructions without a shell (report unavailable, never guess; the scout
  reports every `sha` as `"unavailable"`), and the host vocabulary:
  [code-quality-critic](../dist/antigravity/agents/code-quality-critic.md),
  [context-scout](../dist/antigravity/agents/context-scout.md),
  [correctness-critic](../dist/antigravity/agents/correctness-critic.md),
  [elite-coder](../dist/antigravity/agents/elite-coder.md),
  [integration-critic](../dist/antigravity/agents/integration-critic.md),
  [planner](../dist/antigravity/agents/planner.md),
  [security-critic](../dist/antigravity/agents/security-critic.md).
- [`rules/AGENTS.md`](../dist/antigravity/rules/AGENTS.md), GENERATED (never
  copied): the host vocabulary, the core invariants and a role table read back
  from the generated agents. The vocabulary is one block rendered from the
  profile's `tool_map` plus `unavailable_tools` (Claude Code tools with no
  Antigravity equivalent, such as `BashOutput`, `TodoWrite` and `Skill`, each
  with what to do instead), byte-identical in the rules, every skill and every
  agent.
- The root `hooks.json` and the hook scripts it names.
- `scripts/`: the `ast`-computed import closure of every runtime module the
  bundled skills, agents, rules and hooks name; plus the data the runtime reads
  ([`references/rubric.md`](../dist/antigravity/references/rubric.md) and the
  schemas).
- `references/upstream-skills/` (B10d, #54): the pinned Matt Pocock Skills
  subset with its upstream `LICENSE` and `provenance.json`, at the same relative
  path as in the repository, so the bundled `scripts/activation_contract.py`
  resolves it from the installed plugin root with its one resolver. The profile
  key `upstream_skills` names the tree; the generator carries exactly
  `provenance.json` and the files it lists, and refuses a build in which any
  carried file is unlisted, missing, or differs from its recorded sha256 or
  byte count. The tree lies outside `skills/` and every other directory the host
  scans, so it is never published as a skill (agy still reports `skills: 3`); its
  upstream `SKILL.md` files are the only ones allowed outside `skills/<name>/`. A
  removed or corrupted bundled file still resolves as `loaded: MISSING` and the
  run continues with that gap reported (spec scenario B8).

## Native install and environment bootstrap (A7, #35)

Install with Antigravity's own plugin manager, then record the installed root in
the A5 plugin-root receipt for host `antigravity` (the receipt is the only trust
anchor; nothing is resolved from a target repository):

```bash
agy plugin install dist/antigravity
P="$HOME/.gemini/config/plugins/atlas-orchestrator"      # the path `agy plugin install` prints
python3 -I "$P/scripts/pluginroot.py" register antigravity "$P"
```

`pluginroot` accepts `.antigravity-plugin/plugin.json` as a plugin manifest, so
the installed copy validates as is. Each bundled skill's generated preamble then
tells the root model to run, once per run and from the target repository,
`python3 -I "<plugin root>/scripts/pluginroot.py" env antigravity`. That resolves
the root through `pluginroot.resolve` (receipt, validation, refusal of a root
overlapping the working directory or the target's toplevel), refuses a receipt
that does not name the install it runs from, and prints one `ATLAS_ENV: export
...` line: `PYTHONSAFEPATH=1`, `PYTHONNOUSERSITE=1`, `PYTHONPATH` and
`ATLAS_PLUGIN_ROOT` pinned to the installed root, `ATLAS_ORIG_PYTHONPATH`, and a
fresh `ATLAS_SESSION_ID` (`ag-<hex>`). Every `run_command` on agy 1.5.2 is a
fresh shell (measured), so every later command starts with that line. Each role
dispatch is recorded with `scripts/dispatchlog.py` (role, model, the host's
dispatch id) in `.atlas/<run_id>/dispatches.json`.

The live evidence for this, with commands, exit codes and redacted artifacts, is
[the Antigravity native-run evidence record](antigravity-native-run-evidence.md).

## Not yet evidenced

Passing agy's static loader check (`agy plugin validate --strict`) does not prove a
run; what A7 proved live, and what it did not, is stated in the evidence record
above. The older
hand-written adapter skills under `runtimes/antigravity/skill/` are not carried
into the bundle; they are on no load path and call the ledger with a stale
signature. The vendored catalogue and its registry were removed in B9 (#48);
neither the source tree nor any bundle carries them.
