# atlas-orchestrator quality gate.
# `make ci` is the full local pipeline for ONE of the four CI lanes: it mirrors
# .github/workflows/check.yml (which just runs `make ci`). The sast-floor,
# native-floor and isolation-floor lanes install semgrep / node,ruby,php,go /
# bubblewrap and hard-assert each resolved; their suites skip without the
# binary, so `make ci` can pass vacuously where those are missing. Green
# `make ci` is necessary, not sufficient.
# Script-backed targets (check-*, test, inventory-drift, negative-gate) become
# green in PLAN.md P1/P3 as scripts/ and tests/ land. `help` and `check-shell`
# work from P0.
.DEFAULT_GOAL := help
.PHONY: help check check-release check-host-evidence release-candidate check-host-claims agy-validate-local check-strict test check-shell inventory-drift ci negative-gate mutation-polarity skill-registry skills-extract clean install-hooks bench-validate predcov predcov-write predcov-controls-write floorsynth-edit check-plugin-manifest check-cc-migration graphify-core graphify-full test-graphify antigravity-bundle antigravity-bundle-verify host-bundles host-bundles-verify check-upstream-skills

check: check-artifacts ## Run the artifact naming checker (alias)
check-artifacts:
	python3 scripts/check_artifact_naming.py

check-strict: ## Run the naming checker in strict mode
	python3 scripts/check_artifact_naming.py --strict

check-plugin-manifest: ## Validate .claude-plugin/plugin.json is present, valid JSON, and kebab-cased
	python3 scripts/check_plugin_manifest.py

check-cc-migration: ## Fail if a retired Kimi-migration token survives in a live tracked file
	python3 scripts/check_cc_migration_residue.py

check-rename: ## Fail if the project's FORMER name survives in a live tracked file
	python3 scripts/check_rename_residue.py

check-open-defects: ## RATCHET: the declared open-defect population may shrink, never grow
	python3 scripts/check_open_defects.py

check-release-discipline: ## Fail if the version was bumped while the previous version is untagged
	python3 scripts/check_release_discipline.py

check-upstream-skills: ## Verify references/upstream-skills against provenance.json and pinned tag
	python3 scripts/import_upstream.py --verify


# The release gate (ticket A11, #39). It CONTAINS check-release-discipline and adds
# host evidence: every host references/host-support.json marks supported that needs
# live proof must have references/host-evidence/<host>.json committed in, and bound
# to, the judged commit. Every gate input is read from the COMMIT (RELEASE_REV,
# default HEAD), never from the working tree.
#
# `ci` runs check-host-evidence: host claims always, host evidence on RELEASE
# CANDIDATES -- a commit carrying a vX.Y.Z tag, or whose plugin version differs from
# the newest vX.Y.Z tag reachable from it (on this channel the bump IS the delivery),
# or that newly marks an evidence-requiring host supported relative to that tag.
# A development commit keeps the version and is skipped with a note, so `ci` is not
# permanently red between releases (rule 2.2). .githooks/pre-push (opt-in) runs
# check-release before publishing a release tag at HEAD or a release-candidate
# main/master commit. See references/release-host-evidence.md.
RELEASE_REV ?= HEAD

check-release: check-release-discipline ## Release gate: tagged predecessor AND host evidence bound to the commit for every host claimed supported
	python3 scripts/hostevidence.py check --rev $(RELEASE_REV)

check-host-evidence: ## ci mode: host claims always; host evidence on release candidates (read from HEAD)
	python3 scripts/hostevidence.py check --mode release

release-candidate: ## Print candidate|not-candidate for RELEASE_REV (used by .githooks/pre-push)
	@python3 scripts/hostevidence.py candidate --rev $(RELEASE_REV)

check-host-claims: ## Working tree: fail if README's host table, prose, GLOSSARY or a manifest disagrees with references/host-support.json
	python3 scripts/hostevidence.py drift

# Optional live step. Without `agy` it prints `NOT RUN: agy not installed` and
# passes -- a skip said out loud, never a pass. Runs agy with a throwaway HOME.
agy-validate-local: ## Optional: agy strict validation of dist/antigravity (NOT RUN when agy is absent)
	python3 scripts/hostevidence.py agy-validate

test: ## Run the unit tests
	python3 -m unittest discover -s tests -v

inventory-drift: ## Fail if references/README index drifts from the filesystem
	python3 scripts/inventory_drift.py

# EVERY shell on the host, not just `sh` -- a syntax gate is worth exactly as much
# as the strictest parser it runs, and `sh` is dash here.
#
# PROOF BOUNDARY, measured rather than hoped. This does NOT catch everything a
# stricter shell rejects. On 2026-09-12 `hooks/init-env.sh` failed under posh at
# RUNTIME with "case unmatched", truncating the env file -- and `posh -n` accepted
# that same file, because a no-exec parse does not descend into command
# substitutions. Only executing the hook found it, which
# tests/test_init_env_hook.py does. This target is a cheap first filter, never the
# portability gate.
check-shell: ## Validate shell script syntax under EVERY POSIX shell installed here
	@rc=0; shells="sh"; \
	for s in dash posh mksh ksh yash; do command -v $$s >/dev/null 2>&1 && shells="$$shells $$s"; done; \
	command -v busybox >/dev/null 2>&1 && shells="$$shells busybox"; \
	for f in .githooks/* hooks/*.sh probe/*.sh scripts/*.sh; do \
	  [ -e "$$f" ] || continue; \
	  for s in $$shells; do \
	    if [ "$$s" = busybox ]; then out=$$(busybox sh -n "$$f" 2>&1) || { echo "check-shell: $$s: $$f: $$out" >&2; rc=1; }; \
	    else out=$$($$s -n "$$f" 2>&1) || { echo "check-shell: $$s: $$f: $$out" >&2; rc=1; }; fi; \
	  done; \
	done; \
	[ $$rc -eq 0 ] && echo "Shell scripts syntax OK under:$${shells# }" || echo "Shell scripts syntax FAILED." >&2; exit $$rc

negative-gate: ## Red-team fixture matrix: good->OK, each bad_*->UNVERIFIED (P3)
	python3 scripts/run_negative_gate.py

mutation-polarity: ## SIDE LANE (~46s, not in ci): force-fire/force-silent/delete-emit every gate emit; a survivor exits 1
	python3 scripts/mutpolarity.py

bench-validate: ## Confirm every benchmark task is sound (reference passes, stub fails) — no model/API
	python3 -m bench.run_bench --validate

skill-registry: ## Rebuild references/skill-registry.json from the extracted skills/ tree (audit-gated)
	python3 scripts/skillregistry.py

skills-extract: ## Extract the Skills/ zips into skills/ and verify the committed manifest
	python3 scripts/skillextract.py
	python3 scripts/skillextract.py --verify

antigravity-bundle: ## Regenerate the generated Antigravity plugin root under dist/antigravity/ (see references/host-bundles.md)
	rm -rf dist/antigravity
	python3 scripts/hostbundle.py --host antigravity

antigravity-bundle-verify: ## Fail if dist/antigravity/ differs from a fresh regeneration
	python3 scripts/hostbundle.py --host antigravity --verify

host-bundles: ## Render the shared sources for Claude Code, Codex and OpenCode in place, then rebuild dist/antigravity/
	python3 scripts/hostbundle.py --host claude
	python3 scripts/hostbundle.py --host codex
	python3 scripts/hostbundle.py --host opencode
	rm -rf dist/antigravity
	python3 scripts/hostbundle.py --host antigravity

host-bundles-verify: ## Fail if any of the four hosts' generated artifacts differs from its shared sources
	python3 scripts/hostbundle.py --host all --verify

graphify-core: ## Generate optimized Core knowledge graph view in graphify-out/core/
	python3 scripts/graphify_views.py --view core

graphify-full: ## Generate complete Full knowledge graph view in graphify-out/full/
	python3 scripts/graphify_views.py --view full

test-graphify: ## Run Graphify views invariant tests
	python3 -m unittest tests/test_graphify_views.py -v

# PYTHONPATH=. below is load-bearing, not decoration. This plugin's own SessionStart
# hook exports PYTHONSAFEPATH=1 session-wide, which removes the cwd from sys.path --
# so `python3 -m scripts.predcov` raised ModuleNotFoundError for anyone running
# `make ci` inside an atlas session, while `-@ ... || true` swallowed it and `make ci`
# stayed green with NO coverage report produced at all. A report-only target must
# still be LOUD when it cannot report: report-only means it does not block, never
# that its absence is invisible. Both suppressions are kept so the target still
# cannot fail CI -- the `|| echo` sits between them.
predcov: ## Report-only: per-predicate honest-corpus fire count (NEVER blocks)
	-@PYTHONPATH=. python3 -m scripts.predcov --corpus tests/corpus || echo "predcov: COULD NOT RUN (report-only, not blocking) -- see the error above" || true

predcov-write: ## Regenerate the committed record (NOT run by ci)
	PYTHONPATH=. python3 -m scripts.predcov --corpus tests/corpus --json references/predcov.json

predcov-controls-write: ## Re-derive each control's branch_line from its (unique) branch_source
	python3 scripts/predcov_controls_write.py

floorsynth-edit: predcov-controls-write predcov-write ## After ANY scripts/floorsynth.py edit: re-anchor both pins
	@echo "floorsynth pins re-anchored. Run 'make ci' (stage first) before committing."

ci: check-plugin-manifest check-cc-migration check-rename check-open-defects check-release-discipline check-upstream-skills host-bundles-verify check-host-evidence check-host-claims agy-validate-local check-strict test inventory-drift check-shell predcov ## Local pipeline; mirrors check.yml only (see header)

# NOT in `ci`: it needs the `claude` binary, and `make ci` must stay runnable with
# nothing but python3 + git. Run it before a release — it is the only check that
# validates the manifests against CLAUDE CODE's schema rather than this repo's own
# idea of it, and `--strict` fails on fields the runtime would silently ignore.
validate-manifest: ## Validate plugin + marketplace manifests with Claude Code's own validator (needs `claude`)
	@command -v claude >/dev/null 2>&1 || { echo "validate-manifest: the 'claude' binary is not on PATH — skipping is NOT the same as passing" >&2; exit 1; }
	claude plugin validate .claude-plugin/plugin.json --strict
	claude plugin validate .claude-plugin/marketplace.json --strict

install-hooks: ## Install the opt-in local gates (pre-commit and pre-push, both run make ci)
	./scripts/install-hooks.sh

clean: ## Remove Python cache artifacts
	@find . -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name '.pytest_cache' -prune -exec rm -rf {} + 2>/dev/null || true
	@find . -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete 2>/dev/null || true

help: ## Show available make targets
	@awk 'BEGIN {FS = ":.*##"; print "atlas-orchestrator targets:"} /^[a-zA-Z0-9_-]+:.*##/ {desc=$$2; sub(/^[ \t]+/, "", desc); printf "  %-16s %s\n", $$1, desc}' $(MAKEFILE_LIST)
