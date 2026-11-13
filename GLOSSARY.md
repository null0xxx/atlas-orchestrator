# Atlas Orchestrator

The autonomous multi-agent software engineering framework providing deterministic verification and multi-lens consensus. Which hosts it serves, and at what Support Level, is stated only in `references/host-support.json`.

## Language

**6-Lens Verification Gate**:
The deterministic pass/fail evaluation pipeline computed by `scripts/verdict.py` covering correctness, quality, security, paths, AST integrity, and adversarial critic consensus.
_Avoid_: LLM grading, subjective review, probabilistic gate

**Trusted Boundary**:
An intentional, declared boundary (such as `scripts/suiterun.py:88` `shell=True`) where operator-supplied input is executed by design and is isolated from untrusted input sinks.
_Avoid_: Unsafe shell, shell injection vulnerability, unescaped exec

**Manifest Anchor**:
A cryptographic SHA-256 integrity hash committed in `references/upstream-skills/provenance.json` that asserts each bundled upstream skill file matches the bytes of the pinned upstream tag and commit (`make check-upstream-skills`). Until B9 (#48) it anchored the removed vendored catalogue in a separate manifest.
_Avoid_: Dynamic fetch, unverified package, loose dependency

**Published Skill**:
A skill a host discovers from Atlas. There are exactly three on every host: `atlas`, `atlas-weave` and `atlas-resume`. Any other Atlas-owned name a host reports (one the Atlas plugin carries, or located inside the installed Atlas root) is rejected by `scripts/runtime_discovery.py`.
_Avoid_: Catalogue skill, vendored package, bundled skill (the bundled upstream skills are internal references, never published)

**Ghost Node**:
An obsolete architectural node in `references/system-graph.json` whose file path has been deleted from the working tree.
_Avoid_: Dangling pointer, orphan link, dead module

**Progressive Disclosure**:
The Antigravity and Atlas customization loading mechanism where only metadata is injected initially, pulling full instructions only when activated.
_Avoid_: Full-prompt preloading, unconditional context injection

**Verification Harness**:
The deep module encapsulating all 6 verification lenses, floor synthesis, and critic folding behind a single evaluation seam (`VerificationGate.evaluate()`).
_Avoid_: Ad-hoc gate coordination, multi-script manual folding, fragmented verification pipeline

**Syntax Floor**:
The deep module encapsulating multi-language AST parsing, grammar verification (Python, Go, JS/TS, Bash), and native binary sandboxing behind a single atomic seam (`SyntaxFloor.check()`).
_Avoid_: Fragmented astlens walk, leaking syntax runners, unencapsulated native execution

**Run Ledger**:
The deep module encapsulating state transitions, atomic JSON persistence, monotonic event sourcing, and SAFE-2 untrusted input wrapping behind an atomic transition seam (`RunLedger.transition()`).
_Avoid_: Ad-hoc file mutations, scattered ctxstore calls, raw disk JSON tampering

**Run**:
One `/atlas` or `/atlas-weave` request's state, ledger and artifacts under `.atlas/<run_id>/`. A new request always starts a new run (`ctxstore.start_run`); an interrupted run is continued only by `/atlas-resume`.
_Avoid_: Session (a session owns runs; it is not one)

**Session Handle**:
The host session id (`$ATLAS_SESSION_ID`) used as a run key. The Run Ledger resolves it, and `<handle>/tasks/<id>` weave child keys, through the session's Active-Run Pointer; without a valid pointer the key is read literally (legacy runs whose id equals the session id).
_Avoid_: Run id

**Active-Run Pointer**:
`.atlas/sessions/<session_id>.json`, naming the run the session's current request started. Target-repository data, therefore untrusted: honoured only as a regular file naming a valid run id whose directory is real and holds `state.json`.
_Avoid_: Symlinked run directory, newest-by-mtime selection

**Run Owner**:
The session recorded as `owner_session_id` in a run's `state.json`; a legacy run with no owner recorded owns itself.

**External-Fact Question**:
`state.json` `external_fact_question`: the question a request flags with the label `external-fact question:`, derived by one pure rule (`scripts/grounding.py` `external_fact_question`) when the packet freezes at TRIAGED, and frozen with it. `""` means the rule ran and found none. A non-empty value selects the GROUNDED `research` row; without web fetch it is recorded as `evidence_missing` naming the question.
_Avoid_: A flag the orchestrator or a role writes, a keyword guess over the request

**Dispatch Id**:
The id an activation record is bound to: the host's own id for the role dispatch where the host returns one and the run records it (`dispatches.json`), otherwise the root-assigned id of that dispatch (`scout-grounded-<n>`, `coder-pass-<n>`, `critic-<axis>-pass-<n>`, one per dispatch and refine pass). Every role dispatch on every host is recorded in `dispatches.json` with a `source` (`host` or `root-assigned`) and the root-assigned `assigned_id` it joins (`scripts/dispatchlog.py`). A missing or placeholder id is refused, never defaulted (`activation_contract.require_dispatch_id`).
_Avoid_: `pending`, a per-stage constant, an id invented after the fact

**Final Status**:
`state.json` `final_status`, written at OUTPUT: `VERIFIED` when `verdict.final_status()` returned `OK`, otherwise `UNVERIFIED`. Distinct from the `VERIFIED` stage name.


**Host Bundle**:
A complete, self-contained plugin root for one host (e.g. `dist/antigravity/`), generated by `scripts/hostbundle.py` from the canonical sources plus a Host Profile; tracked, byte-reproducible, and checked by `--verify`. Never edited by hand.
_Avoid_: Adapter copy, hand-maintained port, runtime fork

**Host Profile**:
The data-only description of a host that `scripts/hostbundle.py` generates that host's artifacts from (`references/host-profiles/<host>.json`). A bundle profile (Antigravity) describes a Host Bundle: tool wire names, tools with no equivalent, role grant policy, model tiers, dispatch wording and load limits. An `in-tree` profile (Claude Code, Codex, OpenCode) names the paths its host's installer consumes, which are rendered from the Shared Host Sources. Supporting a new host is a new profile, not new generator logic.
_Avoid_: Host config code, per-host generator, adapter logic

**Shared Host Sources**:
The single source of the three first-party skills and the seven role definitions for every host: templates under `references/host-sources/` whose host regions (`<!-- atlas-host: ... -->`) hold the text that differs per host, rendered by `scripts/hosttemplate.py`. Edited by hand; the generated per-host files never are, and `make host-bundles-verify` fails when they differ.
_Avoid_: Per-host copy, port, variant file

**Plugin-Root Receipt**:
`$XDG_DATA_HOME/atlas-orchestrator/plugin-roots.json` (default `~/.local/share/...`), mapping a host to the absolute Atlas plugin root it installed. The ONLY trust anchor for which `scripts/` Atlas imports on hosts without a plugin-root variable: read and validated in-process by `pluginroot.BOOTSTRAP_READER` under `python3 -I`; a relative `HOME`/`XDG_DATA_HOME` is ignored and a root overlapping the working directory or the target repository is refused. Written by `atlasctl apply` or `scripts/pluginroot.py register`.
_Avoid_: Deriving the plugin root from the working directory (`git rev-parse`, `pwd`)

**Install Receipt**:
`~/.local/share/atlas-orchestrator/install.json`, written by `atlasctl apply`: the managed checkout, the recorded revision (`current`), the links that apply created (`links`), and, for Antigravity, the journal of what was moved where (`antigravity`, plus `antigravity_recovery` when a failed apply's restore set something aside or did not finish — finished by the next `apply` or `rollback`). Its `current` always names the checked-out HEAD. Distinct from the Plugin-Root Receipt. Receipts written since A10 carry `receipt_format` (data only); those written by v4.9.0 or earlier do not. Since the B10 installer fixes it also records the hosts the apply covered (`hosts`; older receipts name them only as the keys of `host_commands`), and `rollback` acts on those hosts alone. While a rollback runs, `status: rolling-back` names the Rollback Journal (`rollback_journal`) and the HEAD it started from (`rollback_head`).
_Avoid_: "the receipt" without saying which one

**Rollback Journal**:
`~/.local/share/atlas-orchestrator/backups/<stamp>-rollback-journal.jsonl`: an append-only, fsync'd list of every move, link and unlink one `atlasctl rollback` makes, each written BEFORE its change. A failed rollback undoes them newest first, so the install is exactly as it was before the rollback and nothing pre-existing is deleted (only a link that same rollback made, identified by its recorded inode); an interrupted rollback or undo is finished by the next `apply` or `rollback`, which first undoes the journal, then runs the rollback again, and refuses if the journal it names is missing. Undo steps are marked `undone` in the same file. Journals of completed rollbacks stay in `backups/` and accumulate.
_Avoid_: the prune `manifest.json` (that lists what an apply moved into a backup, not what a rollback did)

**Ownership Proof**:
The verdict `scripts/ownership.py` (`prove`) gives on a host path before an installer moves it: OWNED only if the Install Receipt is valid, the path is anchored, it is a symlink with no symlinked parent up to its host root, and it resolves inside the recorded managed checkout; otherwise UNOWNED with a reason, and nothing is moved. The anchor is the receipt's `links` or the fixed Antigravity destination `~/.gemini/config/plugins/atlas-orchestrator` — the legacy anchor. v4.9.0 and earlier dropped the link from `links` on their next apply, and every later apply of any host writes `links` without it, so the legacy anchor is offered with ANY fully valid receipt, whatever wrote it; it admits nothing but a symlink at Atlas's own fixed destination pointing into Atlas's own checkout, which is moved into a recorded, restorable backup. A refusal is recorded in the receipt (`antigravity.action: blocked`) and withholds the legacy anchor until `apply --adopt-antigravity-link` (recorded as `adopted_by_flag`). The reason names the anchor used. Read-only; shared by later host migrations (B7 #46).
_Avoid_: Owned-by-name, adopting a link because it looks like Atlas's

**Copy Receipt**:
`~/.local/share/atlas-orchestrator/opencode-install.json`, written by the out-of-repository OpenCode copy installer: the source checkout and revision, the copied skills and agents, and a sha256 for every copied file. A copied directory is OWNED only when the receipt is valid for the managed checkout and every file matches with none added; an edited copy is kept. The apply that migrates it records the receipt's `{path, sha256}` under `prune.copy_receipt` in the Install Receipt, and later applies skip those same bytes (B9, #48).
_Avoid_: Treating a hash-matching name as ownership without the receipt

**Suspicious Receipt**:
An Install Receipt that proves nothing for any path: invalid schema (not a completed install, non-absolute paths, a revision that is not a Git object id), a hash mismatch (recorded revision differs from the managed checkout's `HEAD`), a checkout other than the managed root, or a recorded path outside the host roots. A missing receipt is reported the same way. The installer leaves every path it would have moved in place and reports it as unowned.
_Avoid_: Repairing or rewriting the receipt to make a proof pass

**Telemetry Attribution**:
Deciding which run's `hooks.jsonl` a host hook event belongs to (`scripts/telemetry_route.py`, A3 #31): by dispatch (a subagent's id bound at start to the run that dispatched it, via a Dispatch Expectation or the session's single driven run), else by an unambiguous session (exactly one unfinished driven run, no unfinished weave child). Anything else is unattributed, recorded without payload. Advisory only; never feeds the gate.
_Avoid_: Newest-mtime run selection, start-order guessing

**Dispatch Expectation**:
A declaration (`telemetry_route expect`) that the next subagent dispatch of a session works for a given run key (a weave node). Tied to the root run active when made and expired with it; several outstanding expectations make that batch of starts unattributable.

**Support Level**:
What a release claims for one host: `supported`, `experimental` or `unsupported`. Stated only in the Claim File; every other mention (README table, prose, manifests) is generated from it or scanned against it.
_Avoid_: "works on", "production-grade" or a badge without a Claim File entry

**Host Claim** (Claim File):
`references/host-support.json`: the single machine-readable Support Level per host, which hosts need live evidence when supported (over a hard-coded floor the file may extend but never shrink), the manifests and prose files scanned for claims.
_Avoid_: Support stated in a manifest field, a README sentence or a keyword

**Release Candidate**:
A commit whose plugin version differs from the newest `vX.Y.Z` tag reachable from it, or that carries such a tag, or whose Claim File marks an evidence-requiring host supported that the tag's did not. On this channel the version bump is the delivery, so the release gate judges host evidence on every release candidate; a development commit keeps the version and is skipped with a note.
_Avoid_: "the tagged commit" alone, "whatever main is"

**Evidence Record**:
`references/host-evidence/<host>.json`, committed on top of the Release Candidate it describes: strict validation, preflight, the live installer test and every required native scenario, all PASS and all bound to one `atlas_commit` and bundle digest. The commit that adds it may touch nothing else. Proves existence and binding, not honesty.
_Avoid_: Evidence for "about this version", a record outside the commit, a symlinked record
