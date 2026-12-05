# Security Policy

## Supported versions

Security fixes are applied to the current release line (`v5.1.x` / `main`). Older major and minor releases do not receive backports.

## Reporting a vulnerability

**Please do not report security vulnerabilities in public GitHub issues.**

Report vulnerabilities privately using GitHub Security Advisories:

- <https://github.com/null0xxx/atlas-orchestrator/security/advisories/new>

Please include:

- A concise description of the vulnerability and the security invariant or trust boundary violated.
- Minimal reproduction steps (and a sanitized proof of concept — never include real secrets, tokens, or proprietary source code).
- Affected host (`Claude Code`, `Codex`, `OpenCode`, `Antigravity CLI`), Atlas version or commit SHA, OS/kernel version (`uname -sr`), and Python version (`python3 -V`).

We aim to acknowledge private reports within 3 business days, assess severity and scope promptly, and coordinate disclosure once a fix and regression test are ready.

## Trust boundaries and security model

Atlas is built around explicit, measured guarantees — and explicit proof boundaries ([`docs/engineering-rules.md`](docs/engineering-rules.md) §1.3). Understanding what Atlas enforces and what it does **not** enforce helps distinguish real vulnerabilities from documented boundaries:

1. **Restricted execution (`scripts/isolrun.py`).** On Linux, `isolrun` combines `bwrap` (private mount, PID, IPC, and network namespaces), a classic BPF seccomp socket/ABI allowlist, and Landlock write-restriction rulesets, verified before each command by an **active probe** run under the identical wrapper prefix. Each requested restriction resolves to `proved`, `gap` (missing primitive or unverifiable), or `violated` (forbidden action succeeded — command is refused). Missing kernel/host primitives degrade loudly as a `gap` rather than claiming isolation.
2. **Resource bounding (`scripts/proccap.py`).** Target verification commands run in their own process group with wall-clock teardown (`os.killpg`) and prefer a cgroup v2 resident-memory cap via `systemd-run --scope` (`MemoryMax` + `MemorySwapMax=0`), falling back fail-open to `ulimit -v` or no cap when unavailable so resource caps never manufacture false failures.
3. **Untrusted-content framing (`SAFE-2`, `scripts/safewrap.py`).** Attacker-influenceable text handed to models (build stdout/stderr tails, ContextGraph tool/error entries, advisory lint/naming findings, upstream skill bodies) is enclosed in `<<<ATLAS-UNTRUSTED-DATA ...>>>` fences with embedded markers neutralized so it is presented as data, not instructions.
4. **Orchestrator import isolation (`hooks/init-env.sh`).** CPython 3.11+ is enforced as a hard floor with `PYTHONSAFEPATH=1`, `PYTHONNOUSERSITE=1`, and a pinned `PYTHONPATH` so target repositories cannot shadow `scripts/verdict.py` or trigger `usercustomize` auto-execution. `proccap.target_env` strips these flags before executing target builds. Ambient `$PYTHONHOME` remains outside what a sourced session env file can unset.
5. **Named trusted operator boundary (`scripts/suiterun.py`, ADR-0001).** `scripts/suiterun.py` invokes `subprocess.run(..., shell=True)` for the operator-supplied `verify_cmd`. As formalized in [`docs/adr/0001-suiterun-trusted-boundary.md`](docs/adr/0001-suiterun-trusted-boundary.md), `verify_cmd` is a named trusted operator input, not an untrusted injection sink.
6. **Interactive same-UID boundary (`T4-F8` / `S6`).** When a write-capable coder with shell access or a target build runs under the same OS user (UID) as the `.atlas/<run_id>/` ledger and installed plugin files:
   - Content-addressed pre-coder snapshots (`scripts/presnap.py`) and pass stamps detect accidents and raise forgery cost, but **do not** close `T4-F8` (a hostile same-UID process with shell access can still modify writable `.atlas/<run_id>/` files).
   - Atlas does **not** currently provide a signed/read-only plugin-integrity boundary against a hostile same-UID target build overwriting writable plugin files (`S6`).
7. **Fail-open SAST (`scripts/sast.py`).** Semgrep (`p/default`) is an optional deterministic security floor that degrades to `[]` (judgment-only) when `semgrep` or network egress is unavailable.

## Scope

### In scope

- **Verification gate bypasses (false greens):** flaws in `scripts/verdict.py`, `scripts/floorsynth.py`, `scripts/runsignal.py`, or `scripts/atlasrun.py` that allow a failing check, missing critic, out-of-scope edit, or malformed evidence to produce `OK` / `VERIFIED`.
- **Sandbox escapes or probe-judgment bugs (`scripts/isolrun.py`):** cases where a forbidden network, socket, or filesystem write action succeeds while `isolrun` reports the restriction as `proved`.
- **Parse-only execution bugs (`scripts/nativefloor.py`, `scripts/syntaxlens.py`):** cases where a syntax check executes untrusted target code instead of parsing it.
- **Boundary and path confinement bugs:** `SAFE-2` fence escapes in `scripts/safewrap.py`, path-traversal or symlink escapes in `scripts/ctxstore.py`, `scripts/scratch.py`, `scripts/atlasctl.py`, or `scripts/rollback_driver.py` (including any defect that mutates a user's real working tree instead of the isolated worktree).
- **Injection into orchestrator code:** target filenames, diff contents, or model outputs achieving shell or Python code execution inside orchestrator scripts or `hooks/*.sh`.
- **Import-isolation regressions:** target-repository files hijacking orchestrator Python imports despite `PYTHONSAFEPATH=1` / `PYTHONNOUSERSITE=1`.

### Out of scope

- Arbitrary command execution via an operator-supplied `verify_cmd` (accepted trusted boundary; see [`docs/adr/0001-suiterun-trusted-boundary.md`](docs/adr/0001-suiterun-trusted-boundary.md)).
- Same-UID tampering with `.atlas/<run_id>/` ledger files (`T4-F8`) or writable plugin files (`S6`) by a process already granted shell execution as the same user.
- Pure LLM prompt-injection attacks where `SAFE-2` framing remained intact and no deterministic gate or tool-permission invariant was bypassed.
- Missing host isolation/tooling primitives (`bwrap`, Landlock, `systemd-run`, `semgrep`) that Atlas already reports transparently as `gap` / degraded.
- Vulnerabilities in third-party host CLIs (`claude`, `codex`, `opencode`, `agy`) or upstream third-party tools — please report those directly to their respective maintainers.
