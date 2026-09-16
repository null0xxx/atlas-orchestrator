# Atlas116 catalogue support plan

## Objective

Expose every one of the 116 packages named by `references/skill-registry.json`
to both Codex and OpenCode without changing the vendored `skills/` payload. The
registry and `references/skills-manifest.json` remain the only catalogue and
byte-integrity authority. Nested `SKILL.md` files are package resources, not
additional registry packages or public top-level names.

## Audit boundary

The current tree has 116 registry packages, 119 top-level `skills/`
directories (the three remaining names are native Atlas overrides), and 156
`SKILL.md` files because `gitlab-cli-skills` contains nested commands. The 116
is a package count, never a claim that nested commands are absent: all supported
nested skills remain discoverable and the expanded skill count is reported
separately. Existing
Codex packaging points directly at unadapted vendored source; OpenCode installs
only five native skills. Neither is a complete host catalogue.

## Implementation

1. Add a stdlib-only catalogue builder that reads the registry and manifest,
   validates source integrity before transforming anything, and produces a
   deterministic adapter tree. It copies non-instruction resources byte-for-byte
   and translates only `SKILL.md` content into the host's real tool vocabulary.
   Every source instruction token is classified. A host wrapper resolves asset
   paths from the loaded adapter root without changing the target project's
   working directory; it checks parallel-agent availability, concurrency, and
   model/role constraints before a source workflow requests them. A translation
   that cannot preserve its operation becomes a visible
   `ATLAS-UNSUPPORTED-OPERATION` stop, never an optimistic replacement.
2. Build native trees under `runtimes/{codex,opencode}/catalogue`. Preserve
   each package root, nested resource path, modes, and relative references. Keep
   the five first-party runtime overrides in `skill/` as the only override
   identities, and exclude the three root native source packages from the 116
   adapters.
3. Make the Codex plugin manifest enumerate the generated Codex package roots,
   rather than source directories. Make the OpenCode installer deploy the
   generated adapter roots in a transactional, conflict-refusing operation.
4. Add `atlasctl` with dry-run default, scoped temporary staging, atomic
   replace, receipts, update, and rollback. It preserves pre-existing Atlas
   links and unrelated user files and refuses ambiguous targets.
5. Pin exact registry inventory, generated source/integrity relation, native
   host discovery, no leaked Claude-only tools, OpenCode debug discovery, and
   installer failure/rollback paths. Run host discovery only against temporary
   configuration roots; do not mutate live installs.

## Verification

Run manifest verification, the catalogue unit tests, installer transaction
tests, actual Codex/OpenCode discovery commands when the CLIs are present, and
`make ci` with `git -c diff.mnemonicprefix=false` scoped to that command. Use
representative engineering, finance, productivity, creative, and nested
GitLab invocation fixtures for both adapter trees. No release, tag, push, or
live configuration mutation is part of this work.
