# Contributing to atlas-orchestrator

Thank you for your interest in contributing to **atlas-orchestrator**. This repository enforces strict deterministic verification, stdlib-only Python, and honest proof boundaries. Read [`AGENTS.md`](AGENTS.md) and [`docs/engineering-rules.md`](docs/engineering-rules.md) before making substantial changes.

## Local setup

### Requirements

- **Git**
- **CPython 3.11+ hard runtime floor** as `python3` (`PYTHONSAFEPATH=1` / `sys.flags.safe_path` arrived in 3.11; older interpreters fail closed at `INIT` with `ATLAS-PRECONDITION-FAILED`).
- **CPython 3.12+** recommended for development — CI runs on Python 3.12, **stdlib-only** (no third-party runtime packages are required for `make ci`).

### Working from a clone

```bash
git clone https://github.com/null0xxx/atlas-orchestrator.git
cd atlas-orchestrator
```

- **Developing against Claude Code:** load the plugin directly from your working tree so edits apply immediately without bumping versions:
  ```bash
  claude --plugin-dir . --debug
  ```
- **Developing against OpenCode / Codex / Antigravity:** regenerate host artifacts from shared templates with `make host-bundles` and verify parity with `make host-bundles-verify`.
- **Do not bump `version` during development.** Version bumps are release deliveries governed by [`docs/release-policy.md`](docs/release-policy.md) and enforced by `make check-release-discipline`.

## Testing and CI

### Always run `make ci` standalone (never piped)

Before opening a PR, stage your files (`git add` — residue gates scan `git ls-files`) and run `make ci` **alone, as its own command**, and check its exit status:

```bash
git add -A
make ci
```

> **Never pipe `make ci`** (for example, `make ci | grep ...`) and never chain another command after it on the same line. A shell pipeline exits with the *last* command's status, which silently discards a `make ci` failure. You can install opt-in local `pre-commit` / `pre-push` hooks with `make install-hooks`.

Useful local targets:

```bash
make test                   # unit-test suite (python3 -m unittest discover -s tests -v)
make check-strict           # strict artifact naming gate
make inventory-drift        # documentation index vs on-disk tree check
make host-bundles           # re-render all four hosts from references/host-sources/
make host-bundles-verify    # verify generated host bundles match shared sources
make check-upstream-skills  # verify references/upstream-skills/ against provenance.json
make negative-gate          # red-team fixture matrix (good -> OK, bad_* -> UNVERIFIED)
make bench-validate         # verify benchmark tasks (reference passes, stub fails)
```

### The four CI lanes

`make ci` mirrors **one** of four GitHub Actions lanes — a green local `make ci` is **necessary, not sufficient**:

| Workflow | Purpose | Toolchains / notes |
| --- | --- | --- |
| [`.github/workflows/check.yml`](.github/workflows/check.yml) | Runs `make ci` with `ATLAS_REQUIRE_TOOLCHAIN=1` | Python 3.12, `php-cli`, `ruby`, `golang-go`, `posh`, `busybox`, `pytest` |
| [`.github/workflows/native-floor.yml`](.github/workflows/native-floor.yml) | Parse-only universal syntax floor & non-execution red-team proofs | Installs Node 20, Ruby 3.3, PHP, Go; hard-asserts each resolves; runs `tests.test_nativefloor`, `tests.test_syntaxlens`, `tests.test_syntaxlens_redteam` |
| [`.github/workflows/sast-floor.yml`](.github/workflows/sast-floor.yml) | Real Semgrep integration tests for the deterministic SECURITY floor | Installs pinned `semgrep`; hard-asserts resolution; runs `tests.test_sast` |
| [`.github/workflows/isolation-floor.yml`](.github/workflows/isolation-floor.yml) | Linux kernel sandbox (`bwrap`, seccomp, Landlock) live proofs | Installs `bubblewrap`, enables unprivileged user namespaces, hard-asserts `bwrap` works, runs `tests.test_isolrun` (fails if any primitive-gated test skips) |

Notes on local runs:

- `test_at_least_one_discovered_shell_rejects_pipefail` intentionally fails on hosts that have no POSIX shell lacking `set -o pipefail` (modern `dash` 0.5.12+ supports it; CI installs `posh`).
- Live kernel OOM tests in `tests/test_proccap.py` are opt-in via `ATLAS_LIVE_MEMCAP=1`.

## Core conventions

- **Python style:** stdlib-only Python 3.12, `from __future__ import annotations`, pure decision cores separated from thin I/O "hands", module docstrings that state invariants and proof boundaries, and `main(argv=None) -> int` + `sys.exit(main())` for CLIs.
- **No `print(` in new modules:** use `sys.stdout.write` / `sys.stderr.write` where debug-token lint applies.
- **Tests:** stdlib `unittest` only, one `tests/test_<module>.py` per `scripts/<module>.py`, `tempfile` fixtures, testing both happy paths and failure/refusal paths. Every regression pin must actually fail when the invariant it guards is broken ([`docs/engineering-rules.md`](docs/engineering-rules.md) §1.2).
- **Edit templates, never generated bundles:** host skills and roles are rendered from [`references/host-sources/`](references/host-sources/) and [`references/host-profiles/`](references/host-profiles/). Never hand-edit generated outputs under `skills/`, `agents/`, `runtimes/`, or `dist/antigravity/` — edit the `.md.tmpl` sources and run `make host-bundles`.
- **Never edit upstream skills directly:** [`references/upstream-skills/`](references/upstream-skills/) is integrity-anchored by `references/upstream-skills/provenance.json`. Re-import from the pinned upstream tag with `scripts/import_upstream.py` and verify with `make check-upstream-skills`.
- **Documentation gates:**
  - New `.md` files must be lowercase `kebab-case` (standard project/GitHub fixtures in `scripts/check_artifact_naming.py`'s `EXCLUSION_SET` are exempt), verified by `make check-strict`.
  - Tracked `.md` files outside `references/` must be individually markdown-linked from `README.md` or `references/*.md` (`make inventory-drift`), and the tracked-doc count in `AGENTS.md` must match `inventory_drift.scan_tree` (`tests/test_tracked_docs_count.py`).
  - Backticked repo paths in changed files must exist on disk (use `.atlas/<run_id>/...` for runtime ledger placeholders).
- **Never commit `.atlas/`** run-ledger directories.

## Good starter contribution areas

If you are looking for self-contained, high-leverage places to start:

1. **Syntax lenses (`scripts/syntaxlens.py`, `scripts/nativefloor.py`, `scripts/langfloor.py`):** expand strict config parsing or parse-only language coverage while preserving the no-execute guarantee and zero false-blocking on valid files (for example, JSONC or JSX).
2. **Test runner signals (`scripts/runsignal.py`):** add PASS-only structural recognizers and anti-spoofing fixtures in `tests/test_runsignal.py` for additional test runners without ever trusting bare `N passed` strings or exit codes alone.
3. **Benchmark tasks (`bench/`):** add tasks to `bench/tasks.py` (validated with `make bench-validate`) that test gate trustworthiness — confirming both genuine passes and caught subtle defects.
4. **Host edge-case tests (`tests/`):** expand unit and contract coverage for Claude Code, Codex, OpenCode, and Antigravity CLI adapter edge cases (install/rollback paths, manifest schemas, role permission maps, and resume pointers).

## Opening a pull request

1. Keep each PR focused on a single coherent change.
2. Fill out the checklist in [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md).
3. State both what your evidence **proves** and its **proof boundary** (what it does not prove).
4. Watch all four remote CI lanes after pushing — do not rely on local `make ci` alone.
