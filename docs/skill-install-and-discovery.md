# Skill install, migration and discovery (Codex and OpenCode)

Atlas publishes exactly three skills on every host: `atlas`, `atlas-weave` and
`atlas-resume`. Their per-host files are rendered from the shared templates under
`references/host-sources/` ([host bundles](../references/host-bundles.md)): Claude Code
reads `skills/` at the plugin root, Codex reads `runtimes/codex/skill/` (the only path in
`.codex-plugin/plugin.json`), OpenCode reads links into `runtimes/opencode/skill/`, and
Antigravity reads the generated `dist/antigravity/skills/`.

Engineering skills from Matt Pocock Skills (`v1.3.2`, commit
`d1478fcb140db0b93c0c8df17bcfd311844749d0`) are bundled as **internal references** under
`references/upstream-skills/`, which no host scans. `scripts/activation_contract.py` injects
them into role packets by stage and role; they never appear in a host's skill list.
`make check-upstream-skills` re-proves their bytes against `references/upstream-skills/provenance.json`. User-invoked
upstream workflows (`/to-spec`, `/grill-with-docs`, ...) come from the user's own,
separately installed upstream plugin.

## What B9 removed

Releases up to and including v4.10.0 shipped a vendored catalogue: 114 third-party
packages plus native `grill-me` and `grilling` overrides, three times over (`skills/`,
runtimes/codex/catalogue/, runtimes/opencode/catalogue/), with a registry, a sha256
manifest, an override file and a keyword selector. B9 (#48) removed all of it from the
shipped source and from every generated bundle, as plain deletions; Git history is kept.
Keyword ranking was already replaced by the activation contract, and CLARIFY already used
the bundled upstream `grilling`.

## Install, update, and rollback

Run from an Atlas checkout:

```bash
python3 scripts/atlasctl.py plan
python3 scripts/atlasctl.py apply
python3 scripts/atlasctl.py apply --channel development
python3 scripts/atlasctl.py apply --ref COMMIT_OR_TAG
python3 scripts/atlasctl.py rollback
```

`plan` reads the exact requested ref in an owned temporary checkout, so an older managed
checkout cannot make a preview stale, and it changes nothing. Its `source` section names the
inspected revision and the skills it ships (three per host); `deployment` lists destination
conflicts; `prune` lists what `apply` would move into a backup and what it cannot prove. If the
ref cannot be inspected, `source` and `prune` are both `deferred` and nothing is judged obsolete.
`apply` defaults to the newest stable `vMAJOR.MINOR.PATCH` tag; `--channel development`
selects fetched `origin/main` and `--ref` overrides either. `--home /absolute/test-home`
scopes the checkout, host settings and commands to that home; `--repo PATH_OR_URL` selects
the Git source; `--hosts codex opencode` selects hosts (all three by default). Installation
makes no model call.

The managed checkout is `~/.local/share/atlas-orchestrator/current`. Codex gets links in
`~/.codex/skills/` plus its native plugin registration; OpenCode gets links in
`~/.config/opencode/skills/` and `~/.config/opencode/agent/`, and the checkout is registered
as its trusted plugin root. Conflicting user files, unsafe parent symlinks and dirty
checkouts are refused. Handled failures restore the prior revision, newly created links,
pruned entries and saved host settings.

**Claude Code.** The plugin root itself shrinks: the next `claude plugin update` (after a
version bump) installs a copy with three skills. Atlas never deletes a host's plugin cache;
older cached versions stay until Claude Code removes them.

**Antigravity** (`--hosts antigravity`) installs `dist/antigravity` natively with
`agy plugin install`; that bundle never contained the catalogue. Since B10d (#54) it carries
the pinned upstream subset as internal references under `references/upstream-skills/`, outside
the `skills/` directory agy scans, so agy still lists only the three Atlas skills. Details:
[Atlas on Antigravity](../runtimes/antigravity/README.md#5-installation-native-agy-plugin).

## Migrating an install made before B9

An `apply` over an older install removes only what Atlas can PROVE it made, moving each entry
into a recorded backup under `~/.local/share/atlas-orchestrator/backups/<stamp>-prune/`
(the `manifest.json` inside it lists every original and its backup). Nothing is deleted.

- **Links from `atlasctl`** (Codex and OpenCode): a catalogue or grilling link is moved when
  it is listed in a valid `~/.local/share/atlas-orchestrator/install.json`, is a symlink with no symlinked parent, and resolves
  inside the managed checkout.
- **Copies from the OpenCode copy installer** (`~/.local/share/atlas-orchestrator/opencode-install.json`): a copied directory is
  moved only when every file matches the recorded sha256 and no file was added. The three
  native copies are replaced by links the same way; copied agents under `agents/` are moved
  because Atlas now links them under `agent/`. Once an apply has migrated a copy receipt it
  records the receipt's hash in the install receipt and does not judge those same bytes again.
  The copy installer's private runtime directory is not touched.
- **Kept, always:** your own skills, a same-named skill you installed yourself, a copied
  directory you edited, host settings, and a separately installed upstream plugin.
- **Missing or suspicious receipt** (invalid schema, a revision that is not the checkout's
  `HEAD`, a recorded path outside the host roots): nothing is removed. `plan` lists every
  such path as unowned with its reason, and `apply` exits 3 after installing what does not
  conflict; a path that blocks a new link fails the apply with the reason named.
- `rollback` restores every pruned entry and the previous revision; a second `apply` at the
  same revision changes nothing.

`tests/test_atlasctl_catalogue_migration.py` exercises all of this against the real pre-B9
install shape, made by the pre-B9 installer itself, in temporary homes.

## Local development

```bash
codex plugin marketplace add /absolute/path/to/atlas-checkout
codex plugin add atlas-orchestrator@atlas-orchestrator
```

These commands modify the selected Codex installation; use a temporary `CODEX_HOME` to test
separately. For OpenCode, link the three directories under `runtimes/opencode/skill/` into
the global config's `skills/` and the role files individually under `agent/`, then register
the checkout as the trusted plugin root: `python3 scripts/pluginroot.py register opencode
"$PWD"` (`atlasctl apply` does this for the managed checkout).

To test a committed branch in an isolated home without publishing:

```bash
atlas_test_home="$(mktemp -d)"
python3 scripts/atlasctl.py plan --home "$atlas_test_home" --repo /absolute/path/to/atlas-checkout --ref BRANCH --hosts codex opencode
python3 scripts/atlasctl.py apply --home "$atlas_test_home" --repo /absolute/path/to/atlas-checkout --ref BRANCH --hosts codex opencode
python3 scripts/atlasctl.py rollback --home "$atlas_test_home"
```

## Verify actual native inventories

Capture native inventory responses from the target project's working directory, in
temporary host configuration roots for isolated verification. Neither command starts a model
turn:

```bash
python3 - <<'PY'
import json
import os
from pathlib import Path
from scripts.runtime_discovery import codex_list
rows = codex_list("codex", Path.cwd(), os.environ.copy())
Path("codex-skills.json").write_text(json.dumps({"result": {"data": rows}}))
PY
opencode debug skill > opencode-skills.json
python3 scripts/runtime_discovery.py codex --input codex-skills.json --installed-root /absolute/trusted/codex-plugin-version-root
python3 scripts/runtime_discovery.py opencode --input opencode-skills.json --installed-root /absolute/trusted/installed-atlas-checkout
```

The `scripts/runtime_discovery.py` CLI validates saved JSON; it does not fetch inventory itself. It
first proves the shipped tree (exactly the three directories under `runtimes/<host>/skill/`,
and a Codex manifest naming only that directory), then requires exactly the three Atlas
names, each enabled, distinct, and located at its exact artifact inside the trusted
installed root. It **rejects any extra Atlas-owned name**: a skill carried by the Atlas Codex
plugin, or located inside the trusted root, whose name is not one of the three (an old
catalogue entry, `grill-me`, or a bundled upstream reference a host somehow found). A
same-named skill located elsewhere is yours and is ignored. Pass `--installed-root` from your
trusted installation: the Codex plugin version root, or the resolved OpenCode checkout.

These are validator and installer proofs in temporary homes; no live Codex or OpenCode
inventory was captured for B9.
