# Codex and OpenCode catalogue support

This checkout contains complete, generated native catalogues for Codex and OpenCode. They shipped in v4.8.0; the accurate target-ref preview shipped in v4.8.1. A direct Git Codex plugin install can use this checkout's tracked files. `atlasctl` fetches revisions from the official repository by default; `--repo` can select a local committed branch without publication. Uncommitted workspace changes are not installed.

## Inventory and integrity

| Inventory | Count | Meaning |
| --- | ---: | --- |
| Registry packages | 116 | Authoritative names in `references/skill-registry.json` |
| Manifest-owned source files | 661 | Byte authority in `references/skills-manifest.json` |
| Vendored skill entries | 153 | 116 package entries plus 37 nested GitLab entries |
| Generated instruction adaptations per host | 157 | 153 skill entries plus four loaded equity-research instruction files |
| Unchanged assets per host | 504 | Scripts, templates, data, and inert reference files copied byte-for-byte |
| Native overrides | 5 | `atlas`, `atlas-weave`, `atlas-resume`, `grill-me`, `grilling` |
| Discovered native names per host | 156 | 151 generated entries plus five native entries |

The two vendored grilling entries remain in each complete generated tree for integrity and provenance. Host installation selects their native overrides, so it exposes 114 generated package roots plus five native roots. The 37 nested GitLab skills remain at their original paths and are discoverable; they do not increase the registry package count. The three first-party orchestrators account for the difference between 153 vendored entries and 156 native names.

The vendor `skills/` payload is unchanged by generation. Each host tree lives at `runtimes/<host>/catalogue/`, alongside the five native overrides in `runtimes/<host>/skill/`. `.atlas-catalogue.json` records registry/manifest hashes, all 153 entry classifications, source and adapter hashes for transformed instructions, and source hashes for unchanged assets. Current source classifications are **144 portable and nine capability-guarded**. These classifications do not promise that a host has every external CLI, provider, model, or tool a workflow requires.

Adapters resolve bundled executables against the originating skill root while retaining the target project's working directory for user inputs and outputs. Supporting instruction commands retain that root; Markdown hyperlinks resolve against their containing file. Tool and fetched content remains untrusted data. Before a capability is used, the adapter checks the exposed host tool, its argument schema, permissions, interaction mode, and any required agent concurrency/model/isolation. Missing or incompatible capabilities stop the affected operation with `ATLAS-UNSUPPORTED-OPERATION: <operation>; <required capability>`. Legacy calls are never made runnable by renaming their arguments.

## Install, update, and rollback

For a **remote revision containing these adapters**, run from an Atlas checkout:

```bash
python3 scripts/atlasctl.py plan
python3 scripts/atlasctl.py apply
python3 scripts/atlasctl.py apply --channel development
python3 scripts/atlasctl.py apply --ref COMMIT_OR_TAG
python3 scripts/atlasctl.py rollback
```

`plan` reads the exact requested ref in an owned temporary checkout so an older managed checkout
cannot make an update preview stale. It does not change host paths, installer state, or the managed
checkout. A verified OpenCode preview lists 114 generated package-root links plus five native roots;
those 119 roots expose 156 skill entries because 37 GitLab skills are nested. If the requested source
cannot be inspected, the preview is marked `deferred` and does not present the five native links as a
complete deployment. Catalogue verification and deployment readiness are separate: an existing user
file or unsafe parent path produces a `blocked` readiness state and listed conflicts, while an existing
install receipt makes the Claude command preview use `plugin update` as apply will.

Replace `COMMIT_OR_TAG` with the desired remote revision. `apply` defaults to the newest stable `vMAJOR.MINOR.PATCH` tag; `--channel development` selects fetched `origin/main`, and `--ref` overrides either channel. The same `apply` action updates an existing managed install. `--home /absolute/test-home` scopes the checkout, host settings, and commands to that home. `--repo PATH_OR_URL` selects the Git source; `--hosts codex opencode` selects those hosts for plan/apply, with all three hosts selected by default. Rollback uses the hosts recorded by the previous installation. `plan` is a read-only preview; it is not a discovery or installation test.

The manager requires Git, Python 3.11+, and the Claude and Codex CLIs. It registers the native Claude/Codex plugins, installs the OpenCode catalogue and role files, and preserves existing managed native links and recognized legacy OpenCode native links. Its managed checkout is `~/.local/share/atlas-orchestrator/current`. Conflicting user files, unsafe parent symlinks, and dirty checkouts are refused. State receipts are replaced atomically. Handled failures restore the prior managed revision, newly created links, and saved host settings; a failed initial clone is removed (moved into the backups when an Antigravity restore record must be kept) so a corrected retry can proceed. Rollback requires a recorded previous revision and removes managed links introduced by the reverted update when their sources no longer exist. It does not delete unrelated user files or existing plugin caches. Installation makes no model call. Restart the host or open a new thread after updating.

**Antigravity** (`--hosts antigravity`, not selected by default) is installed natively with `agy plugin install <checkout>/dist/antigravity`, so it appears in `agy plugin list`, and the installed copy is registered as the Antigravity plugin root. A managed symlink left by v4.9.0 or earlier at `~/.gemini/config/plugins/atlas-orchestrator` is moved into the recorded backups directory only after its ownership is proven from `~/.local/share/atlas-orchestrator/install.json` (including an install that v4.9.0 updated more than once); an unproven path is left in place, listed as unowned by `plan`, and makes `apply` exit 3 after installing the other selected hosts; that refusal stands across later applies until `apply --adopt-antigravity-link` confirms the link is Atlas's own. Rollback restores the symlink or the previous native copy. Details: [Atlas on Antigravity](../runtimes/antigravity/README.md#5-installation-native-agy-plugin).

To test the local committed catalogue branch in an isolated home without publishing:

```bash
atlas_test_home="$(mktemp -d)"
python3 scripts/atlasctl.py plan --home "$atlas_test_home" --repo /absolute/path/to/atlas-checkout --ref atlas116-catalogue-support --hosts codex opencode
python3 scripts/atlasctl.py apply --home "$atlas_test_home" --repo /absolute/path/to/atlas-checkout --ref atlas116-catalogue-support --hosts codex opencode
python3 scripts/atlasctl.py rollback --home "$atlas_test_home"
```

Use a second successful apply before rollback; the first install has no previous revision. Replace the repository path and branch with the committed checkout you intend to test. The local repository option performs no publication.

For **local Codex development**, register this checkout through the native CLI:

```bash
codex plugin marketplace add /absolute/path/to/atlas-checkout
codex plugin add atlas-orchestrator@atlas-orchestrator
```

These commands modify the selected Codex installation. The Codex manifest enumerates tracked generated package paths and native overrides, so no catalogue build is required first. Use a temporary `CODEX_HOME` to test registration separately from your regular installation.

For **local OpenCode development**, create individual links in the selected global config's `skills/` directory: the five native directories under `runtimes/opencode/skill/`, and each generated package directory under `runtimes/opencode/catalogue/` except `grill-me` and `grilling`. Link the role files individually under `agent/`. Preserve existing native links and refuse unrelated destinations. Do not point `skills.paths` at the catalogue parent or raw vendor `skills/`: per-package links preserve nested discovery and native override selection. Then register the checkout as the trusted OpenCode plugin root, which the atlas INIT reads instead of the target's working directory: `python3 scripts/pluginroot.py register opencode "$PWD"` (`atlasctl apply` does this for the managed checkout). The normal global config is `~/.config/opencode`, with its actual location reported by `opencode debug paths`.

## Regenerate and check tracked adapters

The builder audits source hashes, the exact manifest file set, safe paths, and symlinks before creating output. It refuses an existing destination. Generate into new temporary directories and compare before replacing the tracked trees:

```bash
catalogue_stage="$(mktemp -d)"
python3 scripts/catalogue.py codex --verify
python3 scripts/catalogue.py codex --out "$catalogue_stage/codex"
python3 scripts/catalogue.py opencode --out "$catalogue_stage/opencode"
diff -rq runtimes/codex/catalogue "$catalogue_stage/codex"
diff -rq runtimes/opencode/catalogue "$catalogue_stage/opencode"
python3 -m unittest tests.test_catalogue
```

An expected source or adapter change makes the comparisons differ. After reviewing those differences, move the old trees into the temporary directory and install the new complete trees; do not merge output over existing files, which can retain obsolete members:

```bash
mv runtimes/codex/catalogue "$catalogue_stage/codex-before"
mv "$catalogue_stage/codex" runtimes/codex/catalogue
mv runtimes/opencode/catalogue "$catalogue_stage/opencode-before"
mv "$catalogue_stage/opencode" runtimes/opencode/catalogue
```

The old trees remain available for restoration. The catalogue tests verify deterministic bytes and modes, all unchanged assets, hashes, nested paths, active supporting instructions, contextual capability translation, and unsafe-source rejection. Generated package Markdown is a runtime artifact, exempt from handwritten documentation inventory through the shared `SKILL.md` package boundary. It is covered by catalogue integrity/determinism and tracked-tree comparison instead. Authored runtime documentation outside those packages remains subject to documentation naming and inventory gates.

## Verify actual native inventories

After registering or installing in the intended configuration, capture native inventory responses from the target project's working directory. Use temporary host configuration roots for isolated verification. Neither command below starts a model turn:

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

`codex_list` exchanges `initialize`, `initialized`, and `skills/list` over the installed app-server's newline-JSON stdio protocol. The result lists skills and parser errors per cwd. `opencode debug skill` lists available names and locations; `opencode debug config` reports resolved configuration. The `runtime_discovery.py` CLI **validates saved JSON**, rather than fetching inventory itself. It expects exactly 156 Atlas names, including the five native names and 37 nested GitLab names. Select `--installed-root` from your trusted installation, rather than trusting an arbitrary path in saved JSON. Codex copies plugin files into a versioned cache; pass that Atlas plugin version root, not the original checkout. OpenCode links into the managed checkout or selected development checkout; pass that resolved Atlas root. The default is the checkout containing the validator. The selected installation must match its authoritative manifests, catalogue receipt, and all native/generated entry bytes. The validator rejects disabled Codex skills, parser errors, duplicate identities, raw source paths, wrong runtime paths, and nonexistent or unowned locations; nested counts come from validated returned identities. OpenCode accepts legitimate symlink locations only when they resolve to the exact expected artifact.

Current native inventory responses pass strict validation at **156 entries on both hosts**, including enabled Codex entries, correct native/generated paths, all 37 nested identities, and no Codex parser errors, in temporary configuration roots. A Codex debug prompt showed only 111 Atlas entries, so prompt enumeration is not the completeness check. A bounded representative batch completed on Codex Terra and OpenCode Muse Spark 1.3 Contributor: it loaded the engineering, DCF, productivity, creative, and nested `glab-api` adapters; calculated the specified 190.91 PV; produced the constrained schedule and names; executed a controlled local read-only `glab api` mock; and stopped the live-project operation with `ATLAS-UNSUPPORTED-OPERATION`. This does not claim auto-triggering or successful execution of all 116 packages.
