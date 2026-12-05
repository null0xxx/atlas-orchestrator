# Changelog

All notable changes to **atlas-orchestrator** (formerly **kimi-atlas**) are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [5.1.1] — 2026-12-05

Patch release closing live-observed defects in the Antigravity destructive-command hook and in
restricted Python test execution, syncing host-profile and architecture documentation to the
four-host v5.1.x reality, and adding standard open-source community health files (#76).
The Antigravity release evidence is taken on this release's own commit; the four-host B10
acceptance matrix was not re-run.

### Known issues — open for the next release
- **S6 (plugin integrity):** `scripts/atlasrun.py` and the gate modules it imports still live
  under the plugin root without a pre-execution copy or digest of the toolchain.
- **#73:** the Claude Code `unavailable capability` cell of the v5.0.0 acceptance matrix remains
  unproven under the corrected kit judge and awaits a re-run.

### Fixed — Antigravity PreToolUse protojson contract & startup isolation (`hooks/guard-destructive.sh`)
Under `IS_AGY=1`, `hooks/guard-destructive.sh` previously emitted Claude Code's
`hookSpecificOutput` alongside Antigravity's `decision`/`reason` fields (tripping Antigravity's
strict `protojson` parser with `unknown field "hookSpecificOutput"`), omitted `{"decision":"allow"}`
on early `exit 0` paths (non-`run_command` tool calls and empty/missing `CommandLine`), escaped JSON
with `sed` rather than `json.dumps`, and left ambient `PYTHONPATH`, `PYTHONUSERBASE`, and
`PYTHONHOME` open in its `python3` subshells. It now emits strict Antigravity protojson via
isolated `json.dumps` with a fail-closed literal fallback, emits `{"decision":"allow"}` on all
allow/early-exit paths for `IS_AGY=1`, scrubs `PYTHONPATH`/`PYTHONUSERBASE`/`PYTHONHOME` and sets
`PYTHONNOUSERSITE=1` in all three `python3` subshells, and keeps `dist/antigravity/hooks/guard-destructive.sh`
regenerated via `make host-bundles` (`tests/test_guard_destructive.py`, `tests/test_syspath_isolation.py`).

### Fixed — target environment containment in `scripts/redgreen.py` and `scripts/reproduction.py`
Both `scripts/redgreen.py` and `scripts/reproduction.py` invoked `isolrun.run_restricted` without
`proccap.target_env()`, leaking the plugin's `PYTHONSAFEPATH=1`, `PYTHONNOUSERSITE=1`, and
plugin-pinned `PYTHONPATH` into target Python test suites and causing `python3 -m unittest discover`
(without `-t .`) to degrade into false `import_error` / `claimed-only` outcomes. Both now default
to `proccap.target_env()` (matching `scripts/runcheck.py`) with optional `env` override and
regression coverage in `tests/test_redgreen.py` and `tests/test_reproduction.py`.

### Changed — v5.1.x documentation alignment and community health files
- Updated `references/host-profiles/antigravity.json` (`status_note`) from stale `agy 1.5.2`
  unproven wording to verified Antigravity status and regenerated `dist/antigravity/`.
- Updated `references/architecture.md` to the four-host v5.1.x architecture (preserving ADR-0001
  and the `hooks/telemetry.sh` → `scripts/telemetry_route.py` / `scripts/ctxevents.py` flow), added
  an archived-era banner to `references/live-validation.md`, and synced `AGENTS.md` and
  `docs/overview.md` to all four supported hosts.
- Added `CONTRIBUTING.md`, `SECURITY.md`, `.github/PULL_REQUEST_TEMPLATE.md`, and
  `.github/ISSUE_TEMPLATE/{bug_report,feature_request,config}.yml`; exempted the GitHub PR template
  in `scripts/check_artifact_naming.py`'s `EXCLUSION_SET`
  (`tests/test_docs_naming_scope.py`), linked the new docs from `README.md`, and updated
  `AGENTS.md` to `103 tracked docs`.

## [5.1.0] — 2026-11-15

Fixes for the issues that were open at v5.0.1 (#56–#63, #65, #67 c, #71).
A minor version, not a patch: the task packet gains two optional fields, and the OpenCode bundle
now targets OpenCode 2.2.5 or later. The Antigravity release evidence is taken on this version's
own commit; the four-host acceptance matrix was not re-run.

Each fix was written in its own worktree and reviewed by the correctness, code-quality and
security critics before merging. The OpenCode changes were not re-run on a live host: they rest
on a reading of the OpenCode 2.2.5 binary.

### Known issues — open for the next release
- **S6 (plugin integrity):** the step driver added for #60 is a file under the plugin root, like
  the gate modules it imports. No pre-execution copy or digest of the toolchain exists yet.
- **#73:** the Claude Code `unavailable capability` cell of the v5.0.0 acceptance matrix is
  unproven under the corrected kit judge and awaits a re-run.

### Fixed — scratch files are keyed by the run, not the session (#59)
Every scratch file a SKILL writes and reads back was named after the session handle, so two runs
of one session, and parallel `atlas-weave` nodes, shared them: one node could read another's coder
report or critic output. `scripts/scratch.py` now gives the path for a run key and a name. The
name carries the root run id, or the root run id and node id for a weave node. The files live in a
per-user directory under the temp directory, created 0700 and checked through an `O_NOFOLLOW`
descriptor, outside `.atlas/` and the review root. A key with no started run is refused.

### Changed — the SKILL's executable steps run from one tested driver (#60)
The atlas and atlas-resume SKILLs carried their executable steps as heredoc blocks that the root
orchestrator had to copy into a shell call, and it sometimes retyped them. They are now
`scripts/atlasrun.py` subcommands (18 steps), so the SKILL names one short command per step. Each
body is the heredoc moved, with the same output, exit codes and checkpoint carriers; untrusted
text still arrives only as a path in `argv`. On Claude Code and OpenCode the INIT guard is started
by path, so it still fails closed before any target code is imported. `coder-report` now takes the
run key as an argument: read from the environment, a weave node's report was filed under the root
run. One heredoc remains, OpenCode's plugin-root reader, because it decides which root is trusted.

### Fixed — OpenCode's read-only roles deny by default (#56)
OpenCode puts its own default rules in front of every agent, and the first allows every action; a
role's `permission` map only overrides the actions it names. The read-only roles (`context-scout`,
`planner` and the four critics) now open their map with `"*": deny` and then allow only their
grant: `read`, `grep`, `glob`, plus `shell` for `context-scout` and `webfetch`/`websearch` for
`planner`. `scripts/opencode_roles.py` checks the maps and models OpenCode's last-match rule. The
effective ruleset was not re-measured with `opencode debug agents`.

### Fixed — the OpenCode bundle uses the OpenCode v2 tool names (#62)
The OpenCode SKILL and role files name `shell` and `subagent(agent=...)` and the lowercase file
tools, and no longer call the v1 set the real wire-names. The minimum OpenCode version, 2.2.5, is
recorded as `minimum_versions.opencode` in `references/host-support.json` and shape-checked by
`scripts/hostevidence.py`. OpenCode v1 is not targeted. The other hosts' output is unchanged.

### Fixed — critic packets carry the review root (#57)
All three critic packets now carry an absolute `review_root`, and the critic roles say that every
path they open or search must be under it. In an isolated run that is the coder's worktree, so a
critic no longer reads the main tree. The packet builders refuse a root that is not absolute. It
is still a role instruction: nothing checks at run time that a critic stayed under the root.

### Fixed — a REFINE re-dispatch no longer crashes on a plain-string fix item (#58)
`safewrap.coder_redispatch_packet` raised `AttributeError` when a fix item was a string, not an
object. A string item is now carried as the fix text.

### Fixed — the baseline worktree for reproduction is keyed by the run (#61)
`scripts/reproduction.py` built the baseline worktree under the session handle, so two runs of one
session shared it. It is now built under the run id.

### Fixed — a mechanical CLARIFY signal can no longer be skipped (#63)
The CLARIFY trigger block only printed `schema_errors` and `empty_or_missing`. It now records them
in `.atlas/<run_id>/clarify_trigger.json`, and a run whose record holds a signal is refused at the
TRIAGED freeze unless a CLARIFY record exists. A run that never executes the trigger block is not
judged, so other callers of `advance` are unaffected. Semantic ambiguity stays model-judged.

### Added — the memory cap and the wall-clock budget can be set per run (#67 c)
The task packet takes optional `mem_limit_mb` (256–8192) and `timeout_s` (60–3600), validated in
`scripts/runlimits.py`; the defaults are unchanged. The coder packet states the limits in force,
and the weave scheduler reserves a raised cap per verifying node.

### Fixed — concurrent isolated runs no longer refuse each other (#71)
Two `isolrun.run_restricted` calls at the same time (two `atlas-weave` nodes, or two `make test`
runs) each saw the other's canary FIFO, judged `network` and `writes` violated and did not run the
command. Probe phases are now serialised by an exclusive `flock` on a lock file in each canary
candidate directory, never held while the command runs, and the FIFO canary is removed with the
write canary. The scan is unchanged and exempts nothing by name. A lock that cannot be opened
safely or obtained within 300 s is a gap, never an unrestricted run.

### Changed — the Antigravity tool grant is stated against the official source and a measurement (#65)
The role files keep the documented tool names (`view_file`, `grep_search`, `run_command`, …).
Measured 2026-11-15 on agy 1.5.8, from the subagents' own tool lists: the declared list is
applied; `view_file` arrives as `read_file`; `find_by_name`, `grep_search` and `list_dir` are
accepted in the list but were not delivered to a subagent, although the docs and agy's changelog
say explicit listing keeps them. The two measured read-only roles reported no write and no shell
tool, and one write probe left no file. Each generated role note now says what the host delivers
and tells the role not to retry a call rejected as an unknown tool.

## [5.0.1] — 2026-11-15

Fixes for the defects found in a live 8-node `/atlas-orchestrator:atlas-weave` run on Claude Code
desktop (#66, #67, #68, #69), each made by its own atlas run. The four-host acceptance matrix was
not re-run for this version: it stands as measured for v5.0.0 at `482ab76`. The Antigravity
release evidence is taken on this version's own commit.

Three things a caller will notice: `runcheck` gained a command-line entry point, `dispatchlog`
gained the `complete` and `low-effort` subcommands, and `dispatchlog record --in-flight` requires
`--host-task-id`.

### Known issues — open for the next release
- **#67 (c):** the memory cap and the wall-clock budget cannot yet be set per run.
- **#56–#65** are unchanged from v5.0.0; see that section below.

### Fixed — a pytest `-q` run of a minute or longer is no longer reported RED (#66)
Once a pytest session lasts 60 s, its `-q` summary gains a duration, as in
`35 passed in 68.10s (0:01:08)`. The run recognizer's `-q` pattern ended at the `s`, so that line
was not recognised: `test_count` was 0, and a suite that exited 0 was reported RED. The pattern now
accepts the optional ` (h:mm:ss)` suffix. The suffix is anchored at the end of the line, hours are
not zero-padded, and the match stays linear-time. The suffix is accepted only after the timing, so
it gives a spoofed line no new way to count as a pass. The `(1 day, 0:00:00)` form stays
unrecognised because a day is far beyond the 1500 s `verify_cmd` budget. A failed or `no tests ran`
summary with the suffix is now read too, so a slow failing first invocation can no longer be skipped
in favour of a later green one. The `runcheck` defect's fix text now says when the command exited 0
but no passing test was counted: either its output held no recognised test summary, or the summary
counted no passes (failing tests or `no tests ran` behind a masked exit), so the coder is told to fix
any failing tests as well as to use a recognised runner's standard output. It is still a fixed
string, chosen from the result fields only. The defect itself, and which runs are green, are
unchanged.

### Fixed — an atlas-weave node run now keeps its own dispatch, activation and path records (#68)
`start_run` accepts the node key `<session>/tasks/<node_id>`, but the ledger helpers that write a
run's records checked the key with `valid_run_id`, which allows no `/`. So a node run's
`dispatchlog record` failed with `DISPATCH_INVALID`, `record_activation` refused the key,
`load_activations` returned an empty ledger, and the node's changed-path list was never written. One
validator, `valid_run_key` (on `RunLedger`, also exported by `ctxstore`), now accepts exactly the
keys `start_run` creates: a single run-id token, or `<token>/tasks/<token>` whose head is not
`sessions` in any letter case. `start_run`, `write_artifact_confined`, `downgrade_final_status`,
`load_activations`, `record_activation`, the Codex `_node_key` check and the
`python3 -m scripts.ctxstore run-dir` CLI all use it; the CLI no longer accepts keys such as
`s/other/n1` or `s/tasks/n1/x` that no ledger helper can address. `valid_run_id` is unchanged and still
checks a single path component. For a node key, `write_artifact_confined` resolves the head through
the session pointer as `resolve_run_dir` does, so the artifact lands in
`.atlas/<root run_id>/tasks/<node_id>/` and the root run's own dispatch records are not touched. It
refuses a symlink at every component from the root run directory down, and keeps its containment
check and its `O_EXCL|O_NOFOLLOW` temp file. That walk is now written once and shared:
`read_artifact_confined` (new, also exported by `ctxstore`) is its read side, and
`downgrade_final_status`, which a node key now reaches, reads and writes the run's state and event
log through it, so a symlinked root run directory, `tasks` directory, node directory, state file or
event log makes it raise with nothing written. A plain key named `sessions` is now refused too, since
that directory holds session pointers, not runs. That reserved name is compared without regard to
letter case — in `valid_run_key` and in the session and run id checks of `start_run` and
`activate_run` — because on a case-insensitive filesystem `Sessions` is the same directory.

### Fixed — a valid multi-node atlas-weave plan now schedules its first wave (#69 a)
`planstage.coerce_dag` returned a usable planner DAG as it was, without `meta`; only the degraded
one-node DAG carried one. `scheduler.plan_wave` and `plandag.gas_exhausted` read a missing
`gas_remaining` as 0, so after `seed_jobs` the first wave was empty, `is_terminated` was already
true, and the SCHEDULE loop ended with no dispatch and no error. `coerce_dag` now returns a deep copy
of the planner's DAG, never its input, with `meta` (`gas_remaining` from `caps["gas"]`, `depth_max`,
`node_max`, `next_seq`) built by the same helper as `single_node_dag`, and `jobs` empty. A `meta` or
`jobs` the planner supplied is replaced, not merged: the planner cannot raise the root's halting caps
or mark a job done. `scheduler.seed_jobs` now raises a `ValueError` naming `meta.gas_remaining` when
that value is missing or not an integer (a bool is refused), instead of letting the DAG read as
gas-exhausted; a value of 0 is still valid. The weave negative gate's cyclic-DAG check compared
identity and now compares the coerced nodes with the planner's. The atlas-weave SKILL's BUDGETED step
named a `gas` key the scheduler never reads; it now names `gas_remaining`, `depth_max`, `node_max`
and `next_seq` and says `coerce_dag` already seeded them.

### Fixed — the atlas-weave SKILL now runs the headless gate for every headless node run (#69 c)
The ledger refuses to advance a headless run to TRIAGED until the headless gate ran under that run's
own key, and a weave node's key is `<session>/tasks/<node_id>`, but the SKILL described the gate
only once, for the root. Its node-run step (SCHEDULE step 4) now tells each headless node run to run
`scripts.headless_gate check` under its own key with its own ambiguities file, and gives one rule
for exit 3: the node stops awaiting input and none of its subagents is dispatched; its receipt is
never `"ok"`, so `apply_receipt` fails its job and every node that depends on it is never
dispatched; the SCHEDULE loop goes on with the remaining independent nodes; and the weave ends
UNVERIFIED with the node's questions listed at OUTPUT. The node's file is
`.atlas/<run_id>/tasks/<node_id>/ambiguities.json`, in the node's own run directory, resolved with
`scripts.ctxstore run-dir` once the node run has started, never a predictable path in world-writable
/tmp, where another local user could plant an empty list and bypass the node's stop.

### Fixed — a dependent atlas-weave node now starts from its dependencies' output (#69 b)
Every node's worktree was created from the root `baseline_sha`, so in a greenfield package a node
whose dependency created the module it imports started from a tree where that import did not exist.
`uniontree.node_base` now builds a node base: the root baseline plus the diff of every transitive
dependency, applied in topological order (`plandag.transitive_deps`, ties broken by sorted id), as a
commit no ref names. It builds the commit on a private temporary index with a fixed `atlas-weave`
identity passed only to its own git calls (`difftool.temp_index_env` and `difftool.git_identity`,
which `presnap.snapshot` now shares: the index lives in a fresh 0700 directory removed afterwards, so
no other local user can name it or its lock; presnap's own identity and snapshots are unchanged), so
HEAD, every branch, the
user's index and the working tree are untouched and no git identity has to be configured; fixed
dates make the same inputs give the same commit sha. A dependency diff that does not apply returns a
structured failure naming that dependency, and no commit is written. The weave baseline is now
recorded once: DECOMPOSED puts `git rev-parse --verify HEAD` in the root packet as `baseline_sha`,
and every node base and INTEGRATE's union read it back (`uniontree.weave_baseline`) instead of
re-deriving it, so a HEAD that moves between sessions moves no base; a root without one fails with
a message and never guesses. A target that is not a git repository records `""`: no node base can
be built there, a node without deps starts from the recorded value as it is
(`uniontree.recorded_baseline`), and INTEGRATE folds the missing baseline into the blocking
`baseline-sha-unresolved` apply defect (`integrate.baseline_unresolved`, which `dogfood_weave` uses
too) and goes on to OUTPUT instead of stopping. `python3 -m scripts.uniontree node-base` takes no
sha: it reads the recorded baseline, the weave DAG and the DONE dependencies' diffs itself, each
through `ctxstore.read_artifact_confined`, refuses by name a dependency that ran from any other tree
(the weave baseline for one without deps, its own recorded node base for one with deps, which the
dependency diffs applied now must still build), records the base with the dependency ids and a
digest of each diff in the node's run directory (`.atlas/<run_id>/tasks/<node_id>/node_base.json`),
and exits 1 with a `node-base-failed:<node_id>` defect when the base cannot be built. The record is
verified by rebuild, never trusted: the base is rebuilt on every call and, on resume, the record is
re-used only when the rebuild gives the same sha; a symlinked record is refused, and once the node's run has
started, inputs that no longer give the base it started from fail the node instead of rewriting the
record. The atlas-weave SKILL's SCHEDULE step 4 runs it before dispatching a node with deps and
passes the printed sha as the node packet's `baseline_sha`, so the inner atlas machine is unchanged
and the node's own diff holds only its own changes; a node without deps keeps the recorded weave
baseline. A node whose base cannot be built is never dispatched, its receipt is `"base_failed"`
(FAILED, dependents never dispatched), and OUTPUT lists the defect. INTEGRATE still applies every
node diff onto the root baseline, now in dependency order: `apply_union` takes an optional `nodes`
argument (`plandag.order_changes`), and keeps the given order when no change depends on another.
The step-5 receipt mapping now names every outcome exactly once, including `"awaiting_input"` for a
node stopped at the headless gate. `dogfood_weave` builds node bases the same way and gains a
dependent-node scenario and an unbuildable-base scenario. Two leftovers from #69 (a):
`planstage.coerce_dag` now degrades to the one-node DAG when a planner node key is not a safe run id
(a key such as `$(id)` or `../x` would reach run keys, paths and shell words), and
`scheduler.seed_jobs` builds its error message with an f-string like the rest of the module.

### Fixed — a notification-driven host can wait for a role without the Stop hook blocking it (#69 d)
On Claude Code desktop the `Agent` tool has no `run_in_background` parameter: every dispatch
returns at once and the role's result arrives later as a notification, so the root has to end its
turn to receive it. The Stop hook judged only stage completeness and blocked that turn end, twice,
then recorded the run INCOMPLETE. `scripts/dispatchlog.py` can now record a dispatch in flight
(`record ... --in-flight --host-task-id ID [--lease-s N]`): the normal record plus
`state: "in_flight"`, the `agentId` the host's launch result names (required) and a
`lease_deadline` of `now + lease` (the weave scheduler's deadline rule), 1800 s by default and at
most 3600 s. `dispatchlog complete` records `state: "completed"` on the same record, joined by its
assigned id or dispatch id; completing twice changes nothing and says so. A record with no
`state` is a completed dispatch, so `record` without `--in-flight`, its id assignment and its
retry rules are unchanged, and every refusal rule applies to an in-flight record too. No command
extends a lease.

`scripts/stop_completeness.py` now lets an unfinished run's stop through silently, with no block
counted and the session record saying `DEFERRED`, only while all of these hold: the session
transcript shows, after the invocation, an `Agent` launch whose host-built result says
`async_launched` under an `agentId`, with no completion notification or hand-back for that id
after it; that launch is under 3600 s old by its transcript timestamp; and the run, or a node run its weave plan (`.atlas/<run_id>/plan.dag.json`)
lists when the run is a weave run, holds an unexpired in-flight record naming that `agentId` that also passes
the write rules again on read (the role's assigned-id form, a dispatch id that occurs once, the
run's current stage). A record alone never defers a stop: `.atlas/` is writable by the
interactive coder and by the target's build, so the record only names the launch, and the
transcript bounds it. Two time bounds hold together, and whichever ends first ends the deferral:
the record's lease and the launch's age. The launch age is the one that holds against tampering,
being read from host-written evidence, and the SKILLs tell the root to record a dispatch it expects
to run past 1800 s with `--lease-s 3600`. Both are per dispatch: there is no cap on an
invocation's total deferral, because a cap kept under `.atlas/` could be rewritten, and one counted
over all elapsed time blocked honest long runs that were still launching roles. A rewritten
deadline, a chain of new records or a rewritten session record gains nothing past the launch age.
Only the host's own notification, read up to its result body, ends a launch: notification-shaped
text inside a tool result or inside another role's result ends none. Once the launch completes,
the lease expires or the launch is 3600 s old, the hook blocks exactly as before, counting from
where it stood. A finished run is unaffected: an unbacked `VERIFIED` is still downgraded. Every
dispatch record, node state, weave plan and the session record is read only as a regular file,
with no symlink followed, without blocking on a FIFO and within a 1 MiB bound; a malformed or
unreadable file, a launch without a readable timestamp or a DEFERRED record that cannot be
written means the stop blocks. `dispatchlog` never echoes a record's unknown `state` value back
to the root. The atlas and atlas-weave SKILLs describe this host profile after the foreground
rule, selected from the `Agent` tool's schema rather than a version number, state that only the
host-delivered notification whose own task id equals the recorded `--host-task-id` counts as a
role's result, and the COMPLETION INVARIANT lists the in-flight dispatch as the fourth sanctioned
pause on that profile only.

### Added — critic output is checked for its locations, and cheap reviews are flagged (#69 e)
A critic's output was validated for shape only, so a defect located in a file the change never
touched merged as a clean lens. `quality.critic_location_errors` requires each defect's
`location` to open with a path in the run's changed-path set. A location whose start, before any
tokenising, is a changed path followed by the end, `:`, `#`, `(`, `,` or whitespace is accepted,
so a path holding a space or a non-ASCII name reaches its file. Otherwise the tokens are judged in order:
the first that names a changed path accepts the location, after stripping backticks, markdown
emphasis and punctuation, dropping a git diff-header prefix (a or b) when what remains is changed,
making an absolute path under the review root relative, dropping `./` and cutting at the first
`:`, `#`, `(` or `,` — so `Makefile:42`, `x.py:42,57`, `x.py:L42`, `x.py:func`,
`tests/test_x.py::TestA::test_b`, `x.py#L4`, `x.py(42)` and `a.py,b.py` all reach their file,
and an extension-less or unknown-extension changed file counts by its name. The first path-like token that is not a
changed path rejects the defect, naming that path only and never the allowed set (a bare basename
is rejected as not a repo-relative changed path); a location with neither is rejected as naming no
file path. A requirements-coverage or missing-behaviour defect, which the floor locates at
`success_criteria[i]`, opens with the changed file where that criterion belongs; a bare criterion
reference is rejected with that guidance, and `review_axis.LOCATION_RULE` and the Step 3.4
re-dispatch text state it. `quality.changed_path_set` builds the set from the
headers of the captured `diff.patch` the critic was shown, plus the pre-build path list from
VERIFIED Step 2 only when its baseline stamp matches (`difftool.pre_build_paths`, beside the
producer of that list, the one acceptance rule Step 4+5 uses too), so CODED maps a build could
rewrite no longer feed it. The
Step 3.4 persist block rejects a failing critic on the existing `CRITIC_SCHEMA_ERRORS` line, so
it takes the one sanctioned re-dispatch. When the set cannot be established the check is skipped
and the block prints `LOCATION_CHECK_SKIPPED`. Orchestrator-synthesized defects never pass
through this check. Both axis packets carry the rule as `location_rule`
(`review_axis.LOCATION_RULE`), and the SKILL hands it to the security critic too.

A critic record (`dispatchlog.PACKET_MEASURED_ROLES`: the three axis critics and the integration
critic, named rather than matched by suffix) now stores `packet_bytes`, measured by `dispatchlog`
as the size of the captured `diff.patch` every critic packet carries (a lower bound on the packet,
never a claimed number).
`dispatchlog complete` records optional `duration_s`, `input_tokens`, `output_tokens` and
`total_tokens`, each a validated non-negative number, and the atlas SKILL tells every Claude host,
foreground included, to record a critic's `duration_ms` and total tokens when its `Agent` result
or notification states them. `dispatchlog.low_effort` flags a critic record under 20 s, or whose
input tokens (else its stated total, an upper bound on the input) are under half the packet's
estimated tokens, and `dispatchlog low-effort` lists such records. OUTPUT shows them as one
informational line. The flag is advisory: `scripts/verdict.py` and `scripts/floorsynth.py` never
read it, and a test pins that.

### Fixed — the upstream-skills extraction test skips on a local clone without the pin
`test_extract_from_git_repo_tag_and_commit` errored on a machine whose local mattpocock/skills
clone was fetched without tag `v1.3.2`. It now skips, naming the clone and the pinned commit, when
a read-only `git cat-file -e` cannot resolve that commit there, and still runs the extraction on a
clone that has it; the searched locations are unchanged and no clone is written.

### Fixed — a memory-cap kill is reported as one, and the coder knows both limits (#67 a, b, d)
A `verify_cmd` that outgrew the 2048 MB resident-memory cap came back as `returncode: -15` with
empty `stdout_tail`/`stderr_tail` and nothing naming the cap, and the `runcheck` defect told the
coder to "make build+tests green". The reason for the -15: the kernel OOM-kills a process, systemd
then stops the scope and SIGTERMs the rest, and the scope's cgroup is removed about 0.2 s after its
last process exits. `proccap._launch_and_wait` now binds the scope it named at launch through its
own child's `/proc/<pid>/cgroup`, never by searching the cgroup tree, where the workload owns its
delegated subtree and could plant a same-named decoy. It reads that scope's `memory.events.local`
while the run lasts and again at the moment it exits. Only `oom` (the scope's own limit was reached)
and `oom_kill` (a process was killed) together confirm a cap kill, because `oom_kill` also counts
kills by the host-wide OOM killer or an ancestor slice's limit. Measured: a kill by a parent slice's
limit reads `oom 0` / `oom_kill 1` in the scope. If the last read loses the race with the scope's
removal, systemd's `Result=oom-kill` for the scope is consulted, but systemd also sets that for
other OOM kills, so it only makes the kill probable. Measured on this host in batches of 40 runs:
the issue's four-worker fork pool at a 128 MB cap was confirmed 37 to 39 times per batch (three
batches) and probable the rest, and a single 128 MB allocation at a 48 MB cap was confirmed 40 of
40. No run was missed. The result carries
`cap_exceeded: "memory"` and `cap_evidence`. That is `"oom_kill"` when the kernel confirms the
scope's own limit. It is `"heuristic"` when the kill is only probable: an OOM kill without the own
limit, systemd's record alone, or a signal death with nothing on either pipe and the counters
unreadable. A timed-out run counts as a cap kill only when confirmed. An `oom_kill` read as 0 at
exit is never reported as a cap kill. Each launch then runs `systemctl --user reset-failed` on the
one unit it named, so OOM-killed scopes no longer pile up as failed units. The search used by the
timeout teardown is also capped at 4096 directories. The `ulimit` and `none` backends never report
one. `runcheck.run` now also returns `timed_out`, `timeout_s`, `mem_limit_mb` and `mem_backend`.
`mem_backend` is `none` after a fail-open re-run. A result with `cap_exceeded` set is never `ok`. `floorsynth.synth_runcheck`
now gives a fix text that names the cap in MB, says "probably" for the heuristic case, or names the
wall-clock budget in seconds for a timed-out run. Each text is still a constant chosen from result
fields only, and a limit is formatted in only when it is a plain positive integer. The defect's id,
category, severity and location are unchanged, and so is which runs are green. A new CLI,
`python3 -m scripts.runcheck --cmd <verify_cmd>`, runs the command through the same capped
runner with the lens-5 defaults, prints the result JSON, and exits 0 only when that result is
green. The coder role on every host now states both limits and gives this command, only in its
self-protecting forms (`python3 -P -m scripts.runcheck ...`, or `python3 -I` on the plugin's own
runcheck script), so a target that ships its own `scripts` package cannot stand in for it, plus a
raw `systemd-run` fallback, so its self-verification runs under the cap. The live cap-kill test
skips, never fails, on a host whose systemd user manager is not delegated the memory controller,
where a `MemoryMax` scope starts but no limit applies. The atlas SKILL's Timeout
handling section documents both limits and what a cap kill looks like. Tests derive the numbers from
`doesitrun.MEM_LIMIT_MB` and `TIMEOUT_S`. Item (c) of #67, per-run configurable limits, is not
included. Also from the #66 review: the exit-0 fix text's constant is now
`_RUNCHECK_FIX_EXIT0_NO_PASS_COUNTED`, and the second ReDoS probe of the `-q` suffix test is built
from whole tally units, with a positive control proving it reaches the suffix.

## [5.0.0] — 2026-11-13

**Breaking:** Atlas now publishes exactly three skills on every host: `atlas`, `atlas-weave` and
`atlas-resume`. The 114 vendored catalogue packages are gone (see *Removed* below). The engineering
skills Atlas applies inside a run are the pinned Matt Pocock Skills `v1.3.2`, injected by stage and
role. All four hosts — Claude Code, Codex, OpenCode and Antigravity CLI — are accepted on one
candidate commit, `482ab76`.

### Known issues — not regressions, open for the next release
B10 found these. Each one was checked against v4.10.0 and is already present there. None fails a
B10 or B11 acceptance criterion.
- **#56:** OpenCode's read-only roles are not as narrow as their role files say. The roles deny
  shell, edit, write, subagent, web and question explicitly, but OpenCode's default `"*": allow`
  still applies to any permission they do not name. The fix is a `"*": deny` first.
- **#57:** in an isolated run, the critics read the main tree, not the run's worktree. The
  deterministic floor still runs on the right tree.
- **#59:** `/tmp` scratch paths are keyed by the session, not the run. Parallel `atlas-weave`
  nodes can read each other's critic output. Single `atlas` runs are unaffected.
- Also open, none blocking: #58, #60, #61, #62, #63, and #64 (the owner-VM kit).

### Verified — four-host acceptance on one commit (B10, #49, #51–#54)
Every cell of the [B10 acceptance matrix](references/host-evidence/acceptance/matrix.md) is PASS at
`482ab76d3d91b0842e14aa23180ac16d4421e76c`, on Claude Code 2.1.322, Codex 0.167.0-alpha.4.1,
OpenCode 2.2.5 and Antigravity CLI 1.5.6:
- **Install lifecycle:** clean install (exactly the three skills, read from each host's own
  inventory), upgrade from v4.10.0, upstream coexistence, and an idempotent second apply, then
  rollback to v4.10.0. OpenCode also passes the copy-receipt upgrade.
- **Agent fixtures:** a scoped task, a failing check, an unavailable capability and an
  interrupted-then-resumed run. These ran on real host CLIs in a disposable VM. An independent
  audit re-derived every host from the primary evidence.
- **Unavailable capability:** proven for every process, from the host's own tool inventory plus a
  uid-scoped egress lock.

### Verified — controlled evaluation against v4.10.0 (B11, #50)
On Claude Code, with root model `claude-sonnet-5-5` (elite-coder and the critics on
`claude-opus-5-5`), the same four tasks and the same hidden tests, both
profiles scored 4/4 true greens and 0 false greens (n=1 per task; see
[the B11 report](references/b11-controlled-evaluation.md)). What this supports is: no correctness
regression observed. Time, tokens and cost support no claim at n=1.

### Fixed — a run that skipped a mandatory stage could end VERIFIED (B10)
Measured on Codex at `1521e71`: the root never recorded `INIT` or `INTENT_CAPTURED` and still
printed a green. `floorsynth.stale_verdict_defects` gains condition (d), so a mandatory stage absent
from the ledger is now the blocking `stale-verdict` CRITICAL on every host. The Claude Code Stop
hook quotes only the diagnosis.

### Fixed — Claude Code `Agent` dispatches are always foreground (B10)
Claude Code 2.1.322 backgrounds an `Agent` call that omits `run_in_background`, so a role could be
re-dispatched while one host dispatch went unrecorded. The `atlas`, `atlas-weave` and
`atlas-resume` skills now set `run_in_background: false` explicitly.

### Fixed — rollback identifies its symlink by `ctime_ns` too
`atlasctl` rollback identified its own symlink by `(dev, ino)` alone. ext4 reuses a freed inode,
which made rollback fail on the PR CI runner. The identity is now `(dev, ino, ctime_ns)`, and a
malformed identity is refused.

### Cost
- Removing the catalogue deletes 2,004 tracked files, about 316 MB. Anyone who relied on a
  vendored skill must now install it separately.
- Reaching one accepted commit took five candidates (`1521e71`, `b556c26`, `62cba8e`, `86fa525`,
  `482ab76`). Each product defect found along the way was fixed with a regression test. Nine
  follow-ups are filed as #56–#64 and are not part of this release.

### Fixed — the OpenCode install-lifecycle checks read OpenCode's real skill inventory (B10, #49)
The acceptance harness marked OpenCode clean-install, upgrade, upstream-coexistence and rollback
NOT_RUN because `opencode --standalone api skill.list` listed no skills, not even the seeded
control skill. Measured on OpenCode 2.2.5: that private server answers the first request right
after "location services booted". The skill plugins (`opencode.config.skill`,
`opencode.config.compatibility`) run their transforms about 0.3 to 1 s later, so the answer is an
empty list, without even the builtin skills. A server that stays up lists the seeded control skill
and exactly atlas, atlas-weave and atlas-resume (14 of 14 runs, within 1.1 s).

- `scripts/host_acceptance.py` now starts `opencode serve --hostname 127.0.0.1 --port 0` with a
  fresh server password generated per run (not a user credential; no prompt, no model). It polls
  `opencode --server <URL> api skill.list` through the host's own client until one sentinel per
  plugin source is listed and two polls in a row agree. Partial lists were measured: builtins
  only, or the compatibility source without the config source. The second sentinel,
  `acceptance-control-compat`, lives in the project's `.agents/skills`, so the protected home
  copy of that directory stays byte-identical.
- The argv allowlist admits exactly that `serve` command, plus `--server` with a
  `http://127.0.0.1:PORT` URL followed only by `api skill.list` or `api agent.list`. Every other
  `serve` or `--server` form is refused, including `session.prompt`, `localhost`, `https` and a
  non-loopback host, and so is the racing `--standalone api skill.list`.
- The password reaches only the server's and the client's environments, never a record or the
  wrapper log. The wait for the server's URL is bounded by the same deadline. The server's
  process group is stopped and reaped in a `finally` block, also on a timeout or an exception.
  A stop by the harness is recorded as an intentional stop (`exit` null); a server that exits by
  itself keeps its status and fails the inventory. The wrapper's late log line for the server is
  drained, so it never shows up as a nested command of a later step.
- A server that never lists every sentinel within 30 s is now a FAIL of the host inventory, not
  NOT_RUN. The OpenCode records were re-run with this harness at `482ab76`: all five install
  rows PASS.

### Fixed — VERIFIED is recorded by the Step 4+5 block itself (B10)
Measured twice on OpenCode 2.2.5 at candidate 86fa525: recording VERIFIED was a separate prose step
after Step 4+5. The root ran Step 4+5, then REFINE?, then the REFINE advance, and never the VERIFIED
step, so the ledger read `CODED → REFINE` with no pass-0 VERIFIED; on later passes it ran REFINE?
before the VERIFIED step. The floor caught it (stale-verdict, UNVERIFIED, no false green), but the
ledger was illegal.

- The Step 4+5 heredoc (every host) now ends by advancing VERIFIED with the verdict it just
  computed, carrying the identity-free checkpoint only when that verdict is `OK`. A root that runs
  the gate cannot skip recording it, and the evidence is current by construction, so the separate
  VERIFIED carrier heredoc, its pass stamp on `.atlas/<run_id>/gate_results.json` and
  `checkpoint.carrier_status` are retired.
- Every VERIFIED carries an identity on its `log.jsonl` line and in state (`verified_identity`):
  the refine pass and the sha256 of `.atlas/<run_id>/diff.patch`. `RunLedger.transition`
  (permissive `ctxstore.advance`) treats a VERIFIED as a same-pass REPEAT only when the current
  stage is VERIFIED and both match — Step 4+5 re-run after a sanctioned critic re-dispatch. A
  repeat appends no line (the raw ledger stays legal; the line keeps the first run's verdict),
  applies its `updates`, records a `stage_repeat` event with the re-run's verdict, and, when that
  verdict is not `OK`, drops the green VERIFIED checkpoint it superseded (an earlier pass's green
  ref is kept). A VERIFIED over a new diff without `REFINE → CODED` appends, and
  `floorsynth.stale_verdict_defects` no longer collapses two adjacent VERIFIED records naming
  different diffs, so a hidden refine pass is a blocking `stale-verdict` instead of a green. The
  strict path still refuses the self-loop. Two honest shapes stay silent: a kill after the
  VERIFIED log line and before `.atlas/<run_id>/state.json` (the log's last record is a VERIFIED of this pass
  while state lags) makes the resumed VERIFIED the repeat of that logged record, whatever its
  re-captured diff; and a ROLLBACK between two VERIFIED records separates them (re-verifying a
  restored tree). `scripts/predcov.py` mirrors the new normalization.
- `atlas-resume`: "last recorded" is the last record in `.atlas/<run_id>/log.jsonl` (trust it when it
  and `.atlas/<run_id>/state.json` disagree); a run resumed after a red Step 4+5 whose merged critic holds
  orchestrator defects (`critic-missing:*`, `critic-stale:*`, …) re-runs that remediation before
  REFINE? (`evidence-incomplete`: re-run VERIFIED from Step 1; a retry already spent: re-run
  Step 4+5 only and end ⚠️ UNVERIFIED).
- The REFINE block refuses with `REFINE_REFUSED` (exit 3, nothing written) unless the last recorded
  stage is VERIFIED, so REFINE can never be recorded straight after CODED.
- `tests/test_verified_in_step45.py` executes the rendered Step 4+5 and REFINE heredocs of every host.

### Fixed — Codex role children are never offered `request_user_input` (B10)
Measured on the B10 Codex `unavailable` phase at candidate 62cba8e (codex 0.167.0-alpha.4.1): the
root, started by the harness with `-c features.default_mode_request_user_input=false -c
tools.experimental_request_user_input.enabled=false`, listed no `request_user_input` tool, but all
nine role children started by `scripts/codex_roles.py` listed `functions.request_user_input` in
their rollout `world_state`. Root cause: no child argv carried either switch — the root's `-c`
flags never reach a child (separate process, `--ignore-user-config`), and the root-owned
/etc/codex/requirements.toml (`[feature_requirements] default_mode_request_user_input = false`)
did not remove the tool (the listed tool already described itself as Plan-mode-only, i.e. that
feature was already off; inferred from the binary: it governs Default-mode use, not the tool
inventory).

- `codex_roles.command` now adds `-c features.default_mode_request_user_input=false -c
  tools.experimental_request_user_input.enabled=false` (`NO_USER_INPUT`) to every role child, right
  after `features.hooks=false`; nothing else in the argv changes. Both are set because the root
  evidence set both at once; the tool switch is the one the binary evidence points at.
- `tests/test_codex_roles.py::TestRoleChildNoUserInput` pins the real argv of `command` (every role,
  both sandboxes, ephemeral and transcript lanes, with and without model/effort), of the CLI, and the
  argv `run_role` actually executes in the default and the `ATLAS_CODEX_ROLE_TRANSCRIPTS=1` lane:
  each switch exactly once with value `false`, no second setting of either key, and every
  pre-existing switch still present. UNMEASURED until a live child rollout shows the tool absent.

### Fixed — checkpoints need no git identity and never block a stage (B10)
Measured on the B10 Codex happy run at candidate f89a1aa: the SKILL told the root to make the
checkpoint ref with `git commit --no-verify` (or `git stash create`); the guest had no git identity,
git exited 128, the heredoc raised before `ctxstore.advance(..., "VERIFIED")`, and an all-green run
ended UNVERIFIED with VERIFIED never recorded.

- New `scripts/checkpoint.py`: `create(review_root)` is `presnap.snapshot` (temporary index, fixed
  atlas identity; never the user's config, HEAD, a branch, the index or the working tree; clean trees
  too) and returns a sha or `None`, never raising; `updates(base, run, stage)` rebuilds the
  `checkpoints` map from the persisted one, returns `None` on any failure and records a
  `checkpoint_skipped` event; `merged` is the pure core.
- The atlas SKILL's two carriers (the VERIFIED advance and the REFINE advance) make the ref with
  `checkpoint.updates` in the same process as the advance; a `None` is omitted and the stage is
  still recorded. (The VERIFIED carrier is now the tail of the Step 4+5 block — see the entry
  above.) No SKILL on any host offers a raw `git commit` or `git stash create` any more; the
  checkpoint commit is dangling (no ref), so `git gc --prune` may collect it — it is rollback
  support only.
- A fence-balance contract over every rendered skill (a closing fence alone on its line) caught and
  fixed a broken fence in the REFINE carrier.

### Fixed — `start_run` records INIT and INTENT_CAPTURED itself (B10)
Measured on 5 of 5 live Codex runs (candidates 1521e71 and b556c26): the root called
`ctxstore.start_run` and then advanced straight to TRIAGED, so its ledger never recorded INIT or
INTENT_CAPTURED and the OUTPUT floor (`floorsynth.stale_verdict_defects`, condition (d)) turned the run
UNVERIFIED. Recording them is now code, not model compliance, on every host.

- `scripts/run_ledger.py`: `RunLedger.start_run` records `INIT` then `INTENT_CAPTURED` through
  `transition` after the state is written and before the session pointer moves; on any failure the
  freshly minted run directory is removed, so no half-recorded run or moved pointer is left. A weave
  NODE child with nothing recorded yet (new, or archived and restarted by `init_run`) records both
  too, decided from the state `init_run` returns; a re-dispatched child records nothing more, and a
  failed recording puts back exactly the files the call changed, never the directory. A weave ROOT
  passes `machine="weave"` and keeps its own outer stages; a node key with `machine="weave"`, or any
  machine other than `"atlas"`/`"weave"`, is a `ValueError`. `init_run` is unchanged.
- Hard-kill repair: a SIGKILL inside the recording leaves the log ahead of state.json. The log is
  authoritative: when its stages are a prefix of INIT, INTENT_CAPTURED and state.json marks nothing
  beyond them, a node re-dispatch completes the prefix — state brought in line with the logged
  stages, only what the log lacks recorded. A killed SESSION run is not orphaned (resume still offers
  it, owned and unfinished), so `start_run` stamps `machine` into its first state write and
  `activate_run` repairs an owned or adopted `atlas` run the same way (a foreign run it refuses is never
  written); weave roots and pre-B10 runs are left untouched, and so is any healthy run. A torn,
  undecodable log tail is skipped as a malformed line instead of refusing the resume. `resume.scan_runs`
  treats a root stamped `machine: weave` as a graph run even before `machine.json` exists.
- `ctxstore.advance(..., "INIT")` / `(..., "INTENT_CAPTURED")` on a run that already recorded that stage
  never appends a stage line, so a root still following the old prose cannot produce the illegal
  INTENT_CAPTURED → INIT adjacency: without `updates` it is a no-op (nothing is written; telemetry
  extras are dropped), with `updates` it raises `ValueError` and writes nothing. Permissive recorder
  only; a strict `transition` still refuses the repeat.
- The atlas SKILL's INIT step now says `start_run` records both stages; the weave root call passes
  `machine="weave"`.

### Fixed — the REFINE decision no longer depends on the root running it (B10)
- **`refine-skipped`.** Measured on Codex (run `r-20261112T111554Z-28ebd8ea945e`) and Claude Code
  roots: the root skipped the REFINE? block, wrote its own decision and went VERIFIED → OUTPUT
  although the rule required a pass. V7 (any CORRECTNESS/SECURITY defect at any severity forces one
  pass) was enforced by prose only, so the same skip over a LOW/MEDIUM correctness defect printed
  ✅ VERIFIED. The rule now lives in one pure function, `floorsynth.refine_required`, which the
  REFINE? block calls; the OUTPUT fold calls `floorsynth.refine_skipped_defects` beside
  `stale_verdict_defects`, and a VERIFIED the rule says must be followed by a REFINE record, but is
  not, gets a blocking orchestrator defect `refine-skipped` and ends ⚠️ UNVERIFIED. Honest runs
  (capped, nothing owed, the degraded could-not-verify path, cancelled) are unaffected.
- **Claude Code Stop hook.** A finished VERIFIED run is also checked with
  `refine_skipped_defects(..., diagnose=True)` over `merged_critic.json`; an unreadable or
  non-object critic fails closed. Either downgrades `final_status` to UNVERIFIED once.
- `scripts/verification_harness.py`'s `should_refine` field uses `refine_required` instead of a
  copy without V7 or the orchestrator filter. predcov counts eleven emitters.

### Added — `ATLAS_CODEX_ROLE_TRANSCRIPTS=1` (B10)
- Opt-in for acceptance harnesses: Codex role children run without `--ephemeral`, so each child's
  rollout (tool inventory, sandbox policy) is kept under the Codex home sessions directory as per-process
  evidence. The rollouts include the full role packets, and `codex resume --last` can pick one.
  Default unchanged.

### Removed — the old vendored skill catalogue (B9, #48)
Atlas now publishes exactly `atlas`, `atlas-weave` and `atlas-resume` on every host. The engineering
skills it applies inside a run are the pinned Matt Pocock Skills under `references/upstream-skills/`,
injected by stage and role through `scripts/activation_contract.py`; no host lists them.

- **Removed, as plain deletions (Git history is intact):** the 114 vendored packages and the native
  `grill-me`/`grilling` overrides under `skills/`; the generated runtimes/codex/catalogue/ and
  runtimes/opencode/catalogue/ trees; the `grill-me`/`grilling` host skills of Codex, OpenCode and the
  Antigravity adapter; references/skill-registry.json, skill-registry.md, skills-manifest.json and
  skill-overrides.json and their schema entries; scripts/skillregistry.py, skillselect.py,
  skillextract.py and catalogue.py with their tests; the `skill-registry` and `skills-extract` Make
  targets. 2,004 tracked files, about 316 MB.
- **Discovery:** `scripts/runtime_discovery.py` requires exactly the three names per host, refuses a
  shipped skill tree or Codex manifest naming anything else, and rejects any extra Atlas-owned name in
  a native inventory — one the Atlas Codex plugin carries, or one located inside the installed Atlas
  root. A same-named skill elsewhere is the user's and is ignored. The Codex manifest's `skills` is now
  only `./runtimes/codex/skill/`.
- **Install migration:** `atlasctl apply` over a pre-B9 install moves the Atlas-owned catalogue links
  (Codex and OpenCode) and the OpenCode copy installer's hash-matching copies into a recorded backup,
  replacing the copied native skills with links; user skills, a same-named upstream skill, an edited
  copy, host settings and a separately installed upstream plugin stay byte-identical. A missing or
  suspicious receipt removes nothing, and the paths are listed as unowned with their reasons
  (`apply` exits 3, or fails with the reason when such a path blocks a new link). Rollback restores
  every pruned entry; a second apply changes nothing (a migrated copy receipt is recorded by hash so it
  is not re-judged). `plan` now reports the inspected `source` (three skills per host) instead of
  catalogue counts. Claude Code: the plugin root shrinks; Atlas never deletes a host's plugin cache.
- **Gates:** the doc-gate package exemption covers only declared package roots (`skills/*`,
  `runtimes/*/skill/*`, `dist/*/skills/*`, `references/upstream-skills/*`) — stricter than before; the
  outward-claims skill count is the three published skills and scopes out the dated design records;
  `tests/test_catalogue_removed.py` pins acceptance (no old catalogue entry in source or bundles).
- **Docs:** `docs/catalogue-support.md` became `docs/skill-install-and-discovery.md`; README, AGENTS,
  GLOSSARY (Manifest Anchor now names the upstream provenance; new Published Skill and Copy Receipt),
  overview, host-bundles, the system map and graph, and the Antigravity adapter docs updated.

## [4.10.0] — 2026-11-06

### Added — WP-01, WP-02, and WP-03: FSM SSOT, Graphify Dual-Views, Coder Telemetry
Integrated architectural SSOT consolidation, knowledge graph dual-view tooling, and fail-open elite-coder self-verification diagnostic telemetry:
- **FSM RunLedger SSOT (WP-01)**: Decoupled canonical stage imports from circular `ctxstore` references to establish `RunLedger.STAGES` as the single source of truth across state transitions and lifecycle validation (#18, #19, PR #23).
- **Graphify Dual-Views (WP-02)**: Implemented dual-view knowledge graph tooling (`scripts/graphify_views.py`) providing a lightweight **Core View** for routine orchestration and prompt context injection alongside a comprehensive **Full View** preserving complete AST syntax and cross-file dependency relationships, backed by structural invariant tests (#20, #21, PR #22).
- **Elite Coder Telemetry Event (WP-03)**: Added observational diagnostic telemetry via `scripts/coder_telemetry.py` recording structured `coder_self_verify` events in `hooks.jsonl` upon transitioning from `CODED` to `VERIFIED`. Captures coder self-reported commands, cwd, exit code, and status with fail-open defensive parsing without giving subagents gating authority or ledger write permissions (#24, #25, PR #26).
- **Verification Evidence**:
  - Live smoke test on OpenCode v2.2.5 (`opencode-go/deepseek-v4.1-flash`, session `ses_e4f0c8808ffeGOomufo9tTKJqT`, run `dfaf20ec-2411-43ac-b9f3-60cf508b6d16`) confirmed Pass 0 execution and `hooks.jsonl` event recording.
  - Multi-pass refinement scenarios (REFINE -> CODED) verified via 37 dedicated automated unit/behavioral tests in `tests/test_coder_telemetry.py`.
  - Independent two-axis code review passed with 0 defects. Full CI test suite (`make ci`) passing with 2,511 tests.

## [4.9.0] — 2026-11-05

### Added — complete architecture hardening (VerificationHarness, SyntaxFloor, RunLedger)
Unified multi-agent architecture and verification gates across the deterministic finite state machine:
- **VerificationHarness**: Unified 6-lens verification floor decomposing the monolithic `verdict.py:gate()` God Node into isolated, deterministic evaluators (ADR-0002).
- **SyntaxFloor**: Deep module providing unified multi-language syntax and AST linting across Python, strict JSON/TOML, and native compilers, eliminating the `astlens.py:lint()` betweenness bottleneck (ADR-0003).
- **RunLedger**: State machine encapsulation providing SAFE-2 transaction boundaries, strict stage progression, and atomic ledger persistence, collapsing `ctxstore.py:advance()` (ADR-0004).
- Resolved and verified GitHub issues #3, #4, #5, #6, #7, #8, #9, #10, #11, #12, #13, #14, #15, #16, #17 with zero open defects and 2,466 passing unit tests.

## [4.8.1] — 2026-09-16

### Fixed — truthful AtlasCtl catalogue previews
`atlasctl plan` now inspects the exact requested Git ref in an owned temporary checkout before
listing adapter links. A verified OpenCode preview distinguishes 114 generated package-root links
plus five native roots from the 156 discovered entries, including 37 nested GitLab skills. It also
reports destination conflicts separately from catalogue verification and matches Claude's install or
update command to the existing receipt.

If the requested ref cannot be inspected, the preview is explicitly `deferred` with unknown
catalogue counts and no partial native-only link list. The cost of an accurate remote preview is a
temporary Git clone and source access; it never changes the managed checkout, host configuration, or
installer receipt.

## [4.8.0] — 2026-09-16

### Added — complete Atlas catalogue adapters for Codex and OpenCode
All **116 manifest-anchored packages** now ship as tracked, deterministic host adapters for Codex
and OpenCode. The installed catalogue exposes **156 native names**: 153 expanded skill entries,
including 37 nested GitLab entries, plus the five native override identities. Generated adapters
retain source integrity receipts and bundled resources while giving each host explicit capability
stops instead of invalid Claude-tool rewrites.

`atlasctl` now installs, updates, and rolls back the complete Codex/OpenCode catalogue safely. It
validates receipts before host mutation, preserves recognised legacy Atlas links, rejects unowned
symlink paths, and supports isolated local release validation with `--repo` and `--hosts`.

### Verified — host discovery and representative operations
Codex app-server and OpenCode debug-skill inventories each returned 156 validated Atlas entries
with 37 nested entries. Bounded representative runs on Codex Terra and OpenCode Muse Spark 1.3
Contributor loaded engineering, DCF, productivity, creative, and nested GitLab adapters; the
OpenCode nested request used a controlled local read-only `glab api` mock. The live-project action
stopped explicitly because it needs network access and credentials. The release carries generated
catalogue trees and their bundled assets, increasing repository size in exchange for direct Git
installation and reproducible host discovery.

## [4.7.2] — 2026-09-16

### Changed — Codex quality-oriented worker profile
The packaged profile uses `gpt-5.6-terra` at `medium` for context scouting and at `high` for
code-quality review. The coder, planner, correctness, security, and integration workers use
`gpt-5.6-sol` at `high`. Luna is no longer a shipped default; user-owned explicit overrides remain
supported. The root session continues to be user- or host-selected.

The local catalogue confirms the selected model/effort combinations. This mapping is a configured
starting profile, not a comparative benchmark or an empirical claim of optimal quality.

## [4.7.1] — 2026-09-16

### Changed — balanced Codex worker reasoning
The seven Codex workers retain the economical `gpt-5.6-luna` model while the context scout and
code-quality critic use `medium` reasoning, and the coder, planner, correctness, security, and
integration workers use `high`. The root session remains user- or host-selected. The runner rejects
`none`, `minimal`, and `low`; explicit overrides may select supported medium-or-higher tiers.

This is a balanced starting profile, not a claim that every role has identical cost or that its
quality is already proven optimal. The local catalogue confirms Luna supports `medium` and `high`;
cross-role quality and quota measurements remain future work.

## [4.7.0] — 2026-09-16

### Added — native Codex runtime and reversible multi-host installation
The release adds a native Codex plugin manifest, seven isolated role contracts, and a
`gpt-5.6-luna`/low economy default that reuses the existing ChatGPT login and fails closed when
the model is unavailable. `scripts/atlasctl.py` previews, installs, updates, and rolls back the
Claude Code, Codex, and OpenCode adapters without making model calls.

### Added — shared grilling workflow
The `grill-me` and `grilling` skills add a durable clarification/frontier decision protocol before
triage while preserving the clear-task bypass and deterministic Atlas gates.

### Verified — bounded runtime evidence
Native Codex skill discovery, same-version refresh/uninstall, isolated read-only role execution,
and the deterministic gate were verified. A full interactive Atlas session and live Claude/OpenCode
update path remain unexercised.

## [4.6.0] — 2026-09-12

### Added — the project homepage, <https://atlasorchestrator.online/>
Stated in the four places that serve it, and pinned so they cannot disagree:
`.claude-plugin/plugin.json` (`homepage`, plus `repository` while there), the `marketplace.json`
plugin entry, `README.md` and `docs/overview.md`. The GitHub About's `homepageUrl` — empty until now
— is set too.

**Both manifest fields were verified against Claude Code's own validator, not assumed.**
`claude plugin validate <manifest> --strict` accepts `homepage` and `repository` with no warning,
and a deliberately bogus field produces `Unknown field … Claude Code ignores it at load time` and
fails the run. That control is why the result means something.

### Fixed — the project contradicted itself about its own size, in four places
The vendored payload is **114** (`skillextract --verify`: `skills=114 files=657`; the registry and
the manifest agree, and `skills/` holds 114 + 3 first-party = 117 directories). Stated as:

| where | said |
| --- | --- |
| GitHub About | 115 — fixed in 4.5.1 |
| `README.md` | 114 in the badge and the opening line, **115** nine lines later |
| `references/system-graph.json` | 115 skills / **712** files |
| `references/system-map.md` | 114, then 115 twice, then "118 dirs" — in a sentence whose own parenthetical sums to 117 |

Nothing was dishonest: each number was true when written, and the payload later lost a skill
(`email-to-calendar`, removed as OpenClaw-specific). What was missing is the rule that a count stated
in one place must equal the count stated in another, **and** must equal what is on disk.

`tests/test_outward_claims.py` measures both numbers from the manifest and the directory — never
retyping them, so the pin follows the payload instead of becoming a second place to forget — and
fails on any live file stating a count that is neither. It excludes `tests/` (a docstring
legitimately quotes numbers as examples) and the historical corpus, reusing `check-cc-migration`'s
own definition of "live" so the two gates cannot disagree about it.

`references/system-graph.json` also claimed to be regenerated by `graphify`, **a tool that no longer
exists in this repository**. It now says so, and that every other number in it is a 2026-07-23
snapshot until re-measured.

### Added — `make validate-manifest`
The only check that validates the manifests against **Claude Code's schema** rather than this repo's
idea of it; `check-plugin-manifest` never did, so an unrecognised field would have shipped silently.
Deliberately **not** in `make ci`, which must stay runnable with nothing but python3 and git — it is
release-checklist step 9, and it fails loudly rather than skipping when `claude` is absent.

### Note — the homepage states its own version
At the time of writing the site reads `v4.5.0` and `117 skills`. The count is right (117 total
directories); the version is one release behind. It is outward-facing state no gate here can reach,
which is why release-policy step 8 now names it alongside the GitHub About.

## [4.5.1] — 2026-09-12

### Fixed — the overview page told newcomers to install into a runtime this plugin left behind
`docs/overview.md` — the page whose whole job is to orient someone arriving for the first time —
still carried, **in its footer**:

```text
/plugins install https://github.com/null0xxx/atlas-orchestrator
/plugins reload
```

`v1.1.0 · latest` · … · runs inside Kimi Code.

Those are Kimi Code's plugin commands, and `v1.1.0` was **four major versions** stale. Replaced with
the real flow for both current runtimes: `claude plugin marketplace add` + `claude plugin install`,
`claude --plugin-dir .` for working on the plugin itself, and opencode's `skills.paths` pointed at
**`runtimes/opencode/skill`** — never the repository's root `skills/`, which silently loads the
Claude Code skill on opencode. The page's "this is stale, trust the README instead" disclaimer is
gone, because the page is no longer stale.

### Fixed — the gate against exactly this drift had been satisfied by a second version string
`test_the_overview_states_this_version` exists *because* the 2026-07 sweep found this page reading
`v1.1.0`. That fix **added a correct line at the top and left the stale one in the footer** — and
`assertIn` proves presence, never the absence of a contradiction, so the gate passed on the new line
while `v1.1.0` sat in the footer for three more releases.

`test_the_overview_states_NO_OTHER_version` now requires every version-shaped token on the page to
*be* the current version. One page, one answer.

### Fixed — the benchmark still shelled out to a binary that no longer exists
`bench/runner.py` had `kimi: str = "kimi"` and drove `<kimi> -p`. The invocation shape is identical
on Claude Code, so this is a rename: the parameter is `cli`, the default is `claude`. The Kimi-specific
measurement that used to sit in that docstring (`permission: "auto"`, the null question handler) is
**not** restated under the new binary — that was measured on the retired runtime, and repeating it
here would be inventing evidence. A non-zero exit is now reported instead of swallowed: returning a
bare `None` made "the CLI failed" indistinguishable from "atlas ran and wrote nothing".

### Added — `check-cc-migration` now covers the retired runtime's *commands*
It forbade two interpolation tokens and said nothing about prose — and prose is where this class
actually shipped. `/plugins install` and `/plugins reload` are now denied outright: a live file
carrying them can only be instructing something false.

**What is deliberately NOT denied, with the measurement, so nobody adds it "for completeness":**
`kimi -p` has **15** hits in live files and every one is legitimate — `hooks/session-resume.sh`
stating the hook does *not* shell out to it, `references/live-validation.md` recording what was
measured on that runtime, generated JSON. `.kimi-code` has one, explaining why the old installer was
deleted. **A true statement about history is not residue.** The test for membership is whether a live
file carrying the string *instructs or invokes* the retired runtime.

### Fixed — the GitHub About
Topic `kimi-code` removed, `opencode` added, and the description corrected from "115 vendored skills"
to **114** (`skillextract --verify`: `skills=114`). No gate in this repository can see the About — it
lives outside the tree — so it is named here as a release-checklist item.

## [4.5.0] — 2026-09-12

### Fixed — H5 is closed: a second review in one session now runs
Carried since 2026-07, deferred to a version that shipped long ago, and declined by a 6-lens
challenge **an hour before this**. Closed by the option nobody had listed.

Every earlier design tried to give the **second** run a different id — which meant reaching
`$ATLAS_SESSION_ID` at **150** sites across the two runtimes, five of them paths built by hand that
no `ctxstore` change can see (`git worktree add`, `ctxevents.record`, `rollback_driver`, the
readiness probe, the diff location). That analysis was correct, and every such design was correctly
declined as too large and too risky.

**Move the first run instead.** `ctxstore.init_run` now archives a finished run to
`.atlas/<session>.<n>/` — intact, with its `state.json`, `log.jsonl`, artifacts and draft — and
takes the id back, so request 2 runs under the id all 150 sites already write. One function. No
re-keying, no platform assumption, and no edit to the resume check whose mis-keying once made a
compacted session adopt another session's packet.

**It fails closed.** If the finished run cannot be moved (read-only `.atlas/`, a permission fault),
`StaleRunCollisionError` refuses rather than continuing on top of it — because continuing *is* the
defect. The completed run is left byte-identical after a refusal.

`git worktree add` takes **`-B`** rather than `-b`: the archive frees the directory, but the scratch
branch `atlas/<session>` still exists from request 1 and `-b` would abort.

**H5's own 2026-07 acceptance gate is un-skipped and passes.** One line changed in it — a call to
`init_run(..., fresh=True)`, a parameter that never existed, from a design the same challenge had
refuted. Everything the assertions check is untouched, exactly as the original skip demanded.

### Added — rule 4.6: a challenge must ask whether its candidate set is complete
Six lenses applied to three options tell you which of those three is best. They tell you nothing
about a fourth. §12 of the defect-closure plan keeps its `DO NOT BUILD` verdict with a `SUPERSEDED`
marker rather than being rewritten, because *"rigorous about every option it listed, wrong about the
one it did not"* is a failure worth being able to point at. `docs/engineering-rules.md` §2.8 keeps
the defect-vs-limitation criterion — it is sound — with the lesson attached: **classifying it must
never end the search.**

### Verified — the remaining skips hide nothing
The two opt-in live OOM-kill tests (`ATLAS_LIVE_MEMCAP=1`, they drive a real kernel memcg OOM) were
run and **pass**. With H5's two now un-skipped, every skip in the suite has been executed at least
once and accounted for.

## [4.4.0] — 2026-09-12

### Fixed — a green run could quietly mean a smaller run
Measured twice, an hour apart, on the same host and the same commit:

```
make ci -> Ran 2297 tests ... OK (skipped=14)
make ci -> Ran 2297 tests ... OK (skipped=4)
```

Ten tests stopped running and the output said `OK` both times. The ten were the **live-tool proofs** —
`syntaxlens` against a real `php` and a real `ruby`, `runcheck` against a real `pytest` — the tests
that prove the claims hardest to prove any other way. A suite that reports the same word whether or
not it exercised a lens is reporting its own mood.

`skipUnless(shutil.which(tool))` is right for a contributor: nobody should install PHP to fix a typo.
It is wrong for the gate that decides a release, which is where the project asserts those lenses
work. So the toolchain is now **declared in one place** and its absence is:

* a printed note locally — informational, never a failure;
* a **failure** under `ATLAS_REQUIRE_TOOLCHAIN=1`, which `check.yml` sets.

**CI now installs its own toolchain** (`php-cli`, `ruby`, `golang-go`, `posh`, `busybox`, `pytest`)
rather than inheriting the runner image's defaults — an image that quietly dropped PHP would
otherwise reproduce this exact defect at the one place it matters most. This project has already
been bitten by a test that depended on the world not changing; the lesson is to own the dependency.

`test_no_tool_gate_is_undeclared` scans the suite for `skipUnless(shutil.which(…))` and fails on any
tool the registry does not name. **It found five on its first run** — `git`, `go`, `make`,
`busybox`, `systemd-run` — none of which was declared anywhere.

`systemd-run` is deliberately **not** required in CI: a usable systemd user session is not something
a container reliably has, and requiring it would manufacture a red on honest infrastructure. Its
absence still prints the note, so the loss stays visible rather than silent.

### Verified — the live proofs actually pass
With `php` 8.5, `ruby` 3.3.8 and `pytest` 9.1.1 present, all ten previously-skipped tests run and
pass. Skips are down to **four**, both pairs deliberate and documented: the opt-in live OOM-kill
(`ATLAS_LIVE_MEMCAP=1`, it drives a real kernel memcg OOM) and H5's declined half.

## [4.3.0] — 2026-09-12

### Changed — a second review in one session now ends in one message, not one wasted run
`init_run` already refused to inherit the first request's frozen packet (v4.2.0). It refused by
raising, which reached the orchestrator as a Python traceback. Both runtimes now catch
`StaleRunCollisionError` at the call site, print `SESSION_ALREADY_USED`, exit 3, and carry an
explicit **do not retry, do not pick a different run id** — retrying is the dangerous reflex, since
any other id runs *this* request against a packet it did not freeze. The user gets the remedy
directly: start a new session.

### Decided — H5's remaining half is DECLINED, and reclassified, with the criterion written down
A 6-lens challenge (§12 of the 2026-09-12 defect-closure plan) returned **DO NOT BUILD**:

* The seam that looked clean is not. `ctxstore._run_dir` is the choke point for all 29 `ctxstore`
  call sites — but the SKILL builds run paths **by hand** at five more (`git worktree add`,
  `ctxevents.record`, `rollback_driver`, the readiness probe, the documented diff location). A
  `_run_dir`-only change would split a run in two: `ctxstore` writing to the new directory while
  the worktree and the events still address the old one. **Worse than the defect.**
* The only design that reaches every site is re-exporting `$ATLAS_SESSION_ID` — **150** occurrences
  across the two runtimes — which depends on whether a mid-session write to `$CLAUDE_ENV_FILE` is
  re-sourced by later `Bash` calls. That **cannot be verified from inside this repository**, and
  opencode has no such file. Building on an unverified platform assumption is what produced S3 v2's
  `DO_NOT_BUILD`.
* The failure it must not cause was already *proven* once — wrong re-keying made a compacted session
  adopt **another session's** packet — and testing it needs real compaction, which this suite cannot
  produce. The scenario that matters most is the one that cannot be pinned.

The challenge records the single measurement that would reverse the decision.

**And the reclassification is held to a written, falsifiable rule** (`docs/engineering-rules.md`
§2.8): *a defect is behaviour that is wrong; a limitation is behaviour that is absent* — test: **is
there any input for which the system produces a wrong result, silently or otherwise?** For H5 there
is none: it declines, loudly, correctly, with the remedy, and leaves the first run's record
untouched. It is a limitation, recorded in `AGENTS.md`'s open items.

The door is deliberately narrow and says so: it does **not** cover anything that produces a result
at all. A manufactured RED is a wrong result, and so is a green that was not earned.

## [4.2.1] — 2026-09-12

### Fixed — CI had been red for four consecutive pushes, and the gate was accusing itself
`v4.2.0` shipped with a **green local `make ci` and a red GitHub CI**, and the same was true of
the three pushes before it. Nobody noticed because only the local pipeline was being read.

The cause is invisible locally by construction. `actions/checkout@v4` clones with
`fetch-depth: 1`, so the runner has exactly **one commit** — and `check-open-defects` verifies every
`closed:<sha>` receipt by resolving that commit and reading its message. With no history to resolve
into, it reported all twenty-five receipts as:

```
UNBACKED CLOSURE CLAIM(S)
  x A1: closure sha adb087bf1015 does not resolve in this repository.
        A closure receipt must point at a real commit.
```

Every one of those receipts is genuine. The gate accused its own honest ledger of forgery and buried
the real cause. A full clone can never reproduce it.

**Both halves are fixed, and the second matters more.** `check.yml` now sets `fetch-depth: 0`, with
the reason written beside it so it does not read as a performance mistake and get tidied away. And
`check_open_defects` now distinguishes *"cannot verify"* from *"is false"*: a shallow clone prints
`CLOSURE RECEIPTS COULD NOT BE VERIFIED`, names the remedy, and **still exits non-zero** — an
unverifiable ledger is not a passing one, and treating "cannot check" as "checked" is exactly the
false green this gate exists to prevent.

Pinned by `tests/test_open_defects_shallow.py`, which makes a real shallow clone, copies the
**working tree's** script into it (a clone carries the committed one, so the test would otherwise
pass while ignoring the change under test), and asserts all three properties. Two killing mutations.

### Added — read the remote CI result
`docs/release-policy.md` step 7 and `docs/engineering-rules.md` §2.6–2.7. A green local run is not
evidence about the remote: the runner has a different shell set, a different Python, and — until
this release — a different amount of git history.

## [4.2.0] — 2026-09-12

### Fixed — a convention may only block the repository that declares it (R1)
`SKILL.md` ran **this project's** `check_artifact_naming` over every `.md` the coder touched **in
the target repo**, and one finding produced a blocking CRITICAL. Against an ordinary repository:
`CONTRIBUTING.md` → *must be all lowercase, must be kebab-case*; `docs/api_reference.md` → *must be
kebab-case*; `docs/notes.md` → *generic filename not allowed*.

The fact that decided the remedy: **GitHub surfaces its community-health files only at those exact
uppercase names.** So the defect's `fix` string reached the REFINE loop as a *trusted instruction to
an autonomous coder* — to rename the user's files and disable the security-reporting link, the
contributing banner and the code-of-conduct notice. **A gate must never ask for damage.**

`verdict.gate` is FROZEN and untouched; `docs_clean` keeps its place in the PASS bar and in
`MANDATORY_FLAG_KEYS`. What changed is the question it answers: the rules block only when atlas
reviews its own repository, and against a foreign target the same findings go to the existing P3
advisory channel behind `safewrap.wrap_untrusted`, worded to say explicitly that nothing should be
renamed. Fails safe — an unset or unresolvable root means *advisory*, because a false "not owned"
costs enforcement here while a false "owned" manufactures a CRITICAL on honest work elsewhere.

Searched for a naming rule safe to impose on an arbitrary repo and found none: `lowercase` is wrong
for GitHub health files, `kebab-case` is wrong for the `snake_case` most Python projects use, and
`notes.md` is deliberate in many. **The question is unanswerable from outside the repository.**

Fixing the gate was not fixing the defect: `agents/elite-coder.md` carried the same instruction, and
a role file is read by an agent as an order. Both readers, both runtimes.

### Fixed — measure what the CODER changed, not what differs from HEAD (H2 / R3)
`difftool` answered *"what differs from `baseline_sha`?"*, which equals *"what did the coder
change?"* only in a clean tree. In a tree somebody was working in, their modified, staged and
untracked files all differ from HEAD too, and `out_of_scope_defects` attributed the lot to the
coder — measured, four ordinary dirty paths produced **3 blocking HIGH** on an honest run.

`scripts/presnap.py` takes two working-tree snapshots through a **temporary index**, one before the
coder and one after it but before the build, and diffs them with `git diff-tree`. The user's dirt
appears on both sides and cancels; the coder's additions, modifications and **deletions** all
survive — A6 proved that losing the out-of-scope deletion is a false green. The user's real index
and working tree are never written, both pinned by test.

**Two cheaper forms were measured and are dead.** `git stash create` does not capture untracked
files, which is H2's entire case. A single snapshot used as the diff *baseline* reports every
untracked file as a **deletion** — it manufactures findings rather than removing them.

### Fixed — the non-git lane executed what no lens ever saw (R4)
In a non-git `review_root` (the sandbox/fixture lane) `git_tree_has_baseline` is False, so
`full_paths_pre_build` was `[]`, so `out_of_scope_defects` was `[]` — and the reviewed diff is
scope-restricted, so it did not contain the file either, while `runcheck` executed the build. A file
the coder wrote was **executed and seen by nothing**.

R4 proposed decoupling scope-for-review from scope-for-writing. That is refused: decoupling widens
this hole. The scopes stay coupled, and `presnap.snapshot_files` — a content-and-mode digest walk —
restores the whole-tree view git cannot give in that lane. Only `.git` and `.atlas` are excluded,
each provably not the coder's work; an exclusion list that grew for convenience would become the
blind spot the function exists to remove.

### Fixed — a coverage claim that shell releases were eroding
`test_at_least_one_discovered_shell_rejects_pipefail` required a shell that rejects
`set -o pipefail`. dash acquired it in 0.5.12, busybox sh in 1.33, and POSIX.1-2024 standardised it,
so `make ci` was **permanently red** on a 2026 developer host — and a gate whose usual answer is
"no" has stopped being a gate. The behavioural test is kept at full strength (it now also looks for
`posh`, `mksh`, `ksh`, `yash`), and a new **static** floor over the shipped scripts' `set` options
states the same invariant where no shell release can reach it.

### Added — a pre-push gate, and the rules that produced it
`v4.1.0` was tagged and pushed over a red tree hours after `docs/release-policy.md` forbade exactly
that. The rule was not forgotten; it was dissolved by `make ci … | grep … ; git push`, where the
pipe hands the pipeline grep's exit status and the `;` pushes unconditionally.
`.githooks/pre-push` (opt-in, `make install-hooks`) now refuses a push that `make ci` rejects — only
worth writing once `make ci` could go green on a developer host, which is why the two changes ship
together. **The v4.1.0 tag was not moved**; rewriting a published ref to tidy the record is the
class this project corrects, not commits.

`docs/engineering-rules.md` is new: the working rules, each with the incident that paid for it and
the gate that enforces it — or a plain statement that none does.

### Fixed — R2, R5, and the C-series
* **R2** — `references/orchestration.md` documented a persistence-base fallback for non-git targets
  that had no implementation, no caller and no need. Executed: `ctxstore.init_run`/`advance`/
  `get_state` all succeed in a non-git target, because `.atlas/` is a directory, not a git object.
  Struck through in place. §5's *separate* out-of-review-tree proposal is untouched — it answers a
  trust-boundary question that shares only a path shape with this one.
* **R5** — asked whether a real coder runs `verify_cmd` in `review_root`. **Neither role file named
  a working directory anywhere**, so there was no instruction to obey. Under SAFE-1 isolation that
  meant verifying an *unmodified* tree and returning `STATUS: COMPLETE` for work never seen. Both
  runtimes now say to run it from the packet's `target` root, with the reason attached.
* **A5 residue** — "Self-verify before returning" appeared verbatim in both the blocking and the
  cannot-block tiers. Nothing in `verdict.gate` reads the coder's `STATUS`. It lives once now.

### Fixed — a second review in one session no longer silently runs the first one's packet (H5, half)
Found by reading the suite's **skip list**, not any register. `TestH5SecondRequestGetsItsOwnRun` was
skipped with *"DEFERRED to v1.5.3"* — a target that shipped long ago while the project moved to 4.x.
The deferral outlived its target and nothing noticed.

Re-measured at HEAD: a second `/atlas` request in one session addresses the run the first completed,
`init_run` is idempotent by design, and request 2 ran with `intent='review 1'` and
`baseline_sha='aaa'`. `init_run` now raises `StaleRunCollisionError` for a **different** request on a
**finished** run, before writing anything, naming the workaround. It re-keys nothing — resume adopts
only non-terminal runs — which is why it is not the large, risky change the original deferral
correctly declined. An identical re-invocation stays idempotent: that is a retry, not a collision.

**And the claim that made deferring safe is now executed rather than asserted.** The skip message
said the collision yields a warranted red, never a false green. True, and re-verified — but it lived
*only in that string*, so an unrelated edit to `floorsynth` or `fsm` could have turned H5 into a
silent false green with nothing to catch it. Two killing mutations confirm the new pin fails when
the containment is removed. The original deferral text is corrected **in place**, struck where it is
wrong and left visible: its acceptance assertions call `init_run(fresh=True)`, a parameter that does
not exist, because the same challenge that wrote them refuted `fresh=` as the seam.

### Fixed — one character in `hooks/init-env.sh` truncated the session env file
Found the instant a shell strict enough to witness it was installed. Under **posh** (Debian's
minimal POSIX shell) the hook failed with ``syntax error: `case' unmatched`` and wrote a
**truncated** env file — 189 bytes with `ATLAS_SESSION_ID` missing entirely, while the earlier
exports were present, so nothing looked broken.

The cause is a POSIX ambiguity: the `)` that closes a `case` pattern **inside a command
substitution** can be read as closing the substitution. The fix is the optional leading `(`, which
POSIX permits and every shell accepts:

```
bare pattern  -> rc=1, "case unmatched", env file truncated at 189 bytes
leading `(`   -> rc=0, env file complete at 222 bytes
```

dash accepts the bare form, which is why every gate and test here passed for this file's whole life
— and this is the same file whose zero-byte output was the original v1.5.x outage.

**`make check-shell` does not catch this, and now says so.** `posh -n` accepts the broken file: a
no-exec parse does not descend into command substitutions. Only *executing* the hook finds it, which
`tests/test_init_env_hook.py` does under every discovered shell. The target still runs every
installed shell (dash, posh, busybox, …) rather than `sh` alone — a syntax gate is worth as much as
the strictest parser it runs — but it is a first filter, never the portability gate.

`make ci` is now **green end to end on a developer host** for the first time.

### Added — the two runtimes are now provably the same program
Nothing enforced it. Every fix in this programme had to be applied to
`skills/atlas/SKILL.md` and `runtimes/opencode/skill/atlas/SKILL.md` by hand and remembered each
time, and a fix that reached only one runtime would have been invisible.

The files are deliberately not identical — dispatch, the human gate and the run-id mechanism all
differ by platform — so `tests/test_runtime_parity.py` compares the embedded `python3` blocks **by
AST**: comments may differ, anything the interpreter acts on may not. Measured: 14 blocks each, and
**exactly one** sanctioned difference — an error-message literal that names `hooks/init-env.sh` on
Claude Code and the INIT-stage export on opencode, because a shared wording would send half of all
users to look at a file their install does not have. That waiver is declared, explained, and itself
pinned: a waiver whose text no longer appears has stopped describing anything and started permitting
anything containing those words.

### The ledger, and what it does and does not claim
`.open-defects-baseline.txt`: **25 items, 0 open.** Every closure carries a receipt whose commit
names it; none could be written by editing the file.

**That is a statement about the declared population, not about the system.** H5's remaining half —
making a second review in one session actually *work*, which needs one run per request — is open and
is not in those 25, because the ratchet's population may shrink and never grow. It is recorded in
`AGENTS.md`'s open items and pinned by `tests/test_h5_session_collision.py`. H5 was found by reading
a skip message; the next one will be found somewhere equally unglamorous.

## [4.1.0] — 2026-09-12

### Fixed — the frozen packet was not frozen
Found by the re-analysis that followed reaching zero declared defects, and **carried on no list**.

`ctxstore.advance` merged its `updates` dict into the run state unconditionally, so every field DS-7
calls immutable could be rewritten **at any stage**, with `validate` returning `[]` and no defect
raised:

```
intent            "ORIGINAL"  ->  "HIJACKED"
success_criteria  ["A"]       ->  ["TRIVIAL"]
scope_paths       ["src/"]    ->  ["/"]
verify_cmd        "true"      ->  "exit 0"
baseline_sha      "abc"       ->  "deadbeef"
```

**`verify_cmd -> "exit 0"` is the sharpest.** `runcheck` then reports `ok` on a command that tests
nothing, and lens 5 (DOES-IT-RUN) is the **mandatory, fully deterministic** lens — the one the gate
trusts most and the one no critic can second-guess. `success_criteria -> ["TRIVIAL"]` guts lens 6 the
same way. **A frozen packet any transition can rewrite is not frozen, and the entire verification
rests on it being so.**

`advance` now refuses, fail-closed and **before any mutation** — a refused transition marks no stage
and changes no field. The **legitimate window survives**: the CLARIFY fold still amends the packet
(*"packet fields are still mutable only here, before they are used"*), because the freeze closes at
`TRIAGED`, not at `init_run`. Freezing earlier would break the one sanctioned writer; freezing later
would leave the hole open through GROUNDED. The stage is **named, not indexed**, so a change to
`STAGES` cannot silently move it.

### How it was found — the route is the point
Not from a list: every declared item was closed and the ratchet read **0 open**. It came from **C1**,
a contradiction the 2026-07-31 sweep *recorded and never scheduled*, and which the ratchet's
denominator **structurally could not see**: *"G7 is true as POLICY, false as CAPABILITY."* Chasing
that one sentence to its measurement showed the gap was not limited to `scope_paths` — it covered the
**whole packet**.

It also **falsified a pin written hours earlier in this same session**: `test_output_gate_honesty`
asserted *"scope_paths has exactly one writer"* by counting assignments in `ctxstore.py`. That counts
**literal writes in `init_run`**, not **capability** — the precise distinction C1 names. The pin is
corrected to assert the policy it can actually support.

**Zero declared-open items was never zero defects**, and this release is the evidence. The ratchet's
own docstring says it proves *declaration agreement*, never completeness; its source sweep is
blunter: *"This is a lower bound, not a total."*

### Changed — the ratchet's denominator now includes what it could not see
`R1–R5` and `C1–C4` from the same sweep are now counted. **`R1` is the one the sweep itself calls
"Highest harm in the set; remedy NOT ready"** — and it sat outside the denominator while the counter
read zero. Counting them is not pessimism; a count that excludes the worst item is not a count.

## [4.0.0] — 2026-09-12

**The declared open-defect population is now zero.** All sixteen items the 2026-07-31 sweep and the
2026-07-19 analysis left open are closed, each with a git receipt that resolves and names it.

### Fixed — A3, A4, A9: three findings, one property
**A consent gate may only offer what something can actually perform.** Each of these was a menu
option with no implementation behind it, and an orchestrator explicitly forbidden from improvising
one.

- **A3 — "widen scope" named a door that does not exist.** `scope_paths` has **exactly one writer in
  the entire system**, `ctxstore.init_run`; nothing at any gate can widen it. The phrase appeared at
  three sites in `floorsynth.py` — and the third is copied **verbatim into the coder's *trusted*
  `fix_instructions[]`** by `safewrap.coder_redispatch_packet`, so this was not documentation, it was
  an instruction an agent acts on. Replaced with the performable destination: **the human accepts
  ⚠️ UNVERIFIED with the defect recorded, or cancels, resolves it outside the run, and re-invokes.**
  No command is prescribed — the h2a ledger measured that prescribing `git stash push -u` is inert in
  two states and destructive in three. The old sentences are **superseded in place, not deleted**.
  A fourth site was subtler: the gate option was *labelled* `Adjust scope` while the branch revised
  the **plan**. Now labelled for what it does.
- **A4 — `Refine further` named an edge the machine does not have.** `fsm.legal_transition("OUTPUT", …)`
  is `False` for **every** stage; `OUTPUT` has no outgoing transition at all. Removed from both menus,
  with the honest statement that a further pass requires a new run. Its other half: `revert` is
  offered on the interactive lane, where `rollback_driver.sanctioned_rollback` **refuses to act** —
  it fires only inside `.atlas/<run_id>/worktree`. The gate now says plainly that reverting an
  interactive run is the **human's** action.
- **A9 — the host appends a free-text option to every question.** Claude Code states it outright
  (*"Users will always be able to select 'Other'"*), and the same was measured on the precursor
  runtime, so **this defect survived the platform change**. The gates had arms for their listed
  options only, leaving a dismissal or unmatched answer with **no defined behaviour at a consent
  gate**. Closed both ways the finding recommended: the label says it, and the rule says it —
  **unmatched, empty or dismissed is a Cancel pre-CODE and a Discard at OUTPUT**, never a proceed.

### Fixed — a safety claim that was true of one lane and stated of both
`docs/overview.md` said *"All work happens in an isolated worktree."* `README.md` states it correctly:
that is the **headless** lane; interactive runs edit your tree after you approve the plan. A reader of
the overview believed their tree was never touched. Both lanes are now named, in all three places the
overview asserted it.

### Pinned
`tests/test_output_gate_honesty.py` asserts the **property**, not the wording: no menu offers an
option the machine cannot perform, every gate defines its unmatched-answer route, and the premises
are pinned too (`OUTPUT` has no outgoing edge; `scope_paths` has one writer) so the prose is
revisited deliberately if the machine changes. Three killing mutations verified — re-adding
`Refine further`, restoring `Adjust scope`, dropping the unmatched-route clause — each RED, clean
green.

Two things the pin had to learn on the way, both recorded in its own source: a menu is a line that
*offers* (`" / "`-separated), not any line mentioning the tool; and a markdown option list **wraps**,
so the window is whitespace-normalised. A line-scoped check reported a missing arm that was plainly
present two words later — a false RED, which this project treats as worse than a miss.

### The coupled edit A3 required
`tests/test_floorsynth.py` asserted `assertIn("widen scope", d["fix"])` — **authored deliberately to
catch this edit, and it did.** Replaced, not deleted: the new pin asserts the actor, the place and
the honest outcome as three separate assertions so a dropped clause cannot pass, plus a regression
guard that the retired phrase never returns. Its class docstring restated the falsehood with no
assertion reading it — it would have survived as a **fresh** doc fiction after the code was correct.

**Open defects: 3 → 0.**

## [3.8.0] — 2026-09-12

### Fixed — a NEW defect, found while decoupling A3: `make predcov` silently produced nothing
`hooks/init-env.sh` exports **`PYTHONSAFEPATH=1` session-wide**, deliberately, to close the cwd door
on `sys.path` (the v1.5.1 hijack). `make predcov` invoked `python3 -m scripts.predcov`, which *needs*
the cwd on `sys.path`. Inside an atlas session the target therefore raised `ModuleNotFoundError` —
and `-@ … || true` swallowed it. **`make ci` stayed green while `predcov` produced no report at all.**

This is the repository's own named disease, in a target nobody was watching.
`test_init_env_hook`'s docstring: *"FAILING rather than skipping is deliberate: a silent skip is how
the original outage survived a green `make check-shell` for its whole lifetime."* The plugin's own
hardening broke a `make ci` stage, and the stage's report-only wrapper hid it.

`predcov` and `predcov-write` now state `PYTHONPATH` themselves, and `predcov` prints **COULD NOT
RUN** instead of nothing: *report-only means it does not block, never that its absence is invisible.*
Pinned two ways by `tests/test_make_targets_survive_plugin_env.py` — a structural sweep (every
`-m scripts.` recipe must set its own `PYTHONPATH`, with a guard against an empty sweep reading as a
pass) and an **executed** run under `PYTHONSAFEPATH=1` asserting the report actually appears.

### Added — `make floorsynth-edit`, the command A3 requires and nobody wrote
A3 must land as one commit because `scripts/floorsynth.py` is pinned by a content-sha **and** by ten
absolute line numbers in `tests/fixtures/predcov_controls/`. Its own instructions say a
line-count-changing edit *"requires regenerating the fixtures **programmatically** by `branch_source`
match — never by hand."* **There was no program.** A coupling that can only be satisfied
programmatically, with nothing to do it, is a trap: ten JSON files edited by hand to chase line
numbers is precisely how a pin stops describing what it claims to.

`scripts/predcov_controls_write.py` re-derives each `branch_line` from its `branch_source` — which
the test *already proves unique inside its function*, so the absolute number was always derivable.
**It is not a loosening**: the test still asserts the exact line and still proves uniqueness. And it
**refuses rather than guesses** — a `branch_source` that is absent or non-unique is reported and
fails, because that is exactly the case where helpfully picking one produces a pin aimed at the wrong
branch while looking healthy.

Verified end to end: a line-count-changing edit to `floorsynth.py` takes `test_predcov` from
**11 failures to 0** via `make floorsynth-edit`, under the plugin's own environment.

**A3 is now safe to execute.** It remains open — the decoupling is its prerequisite, not its content.

## [3.7.0] — 2026-09-12

### Fixed — A2: the resume skill instructed the resume the orchestrator forbids
`skills/atlas/SKILL.md` has always carried the prohibition: a run whose last recorded stage is
`REFINE` resumes at **`CODED`, never `OUTPUT`**, because `OUTPUT` prints a status computed from a
verdict that decision had already superseded — *"the forced pass never ran, and the run reports ✅
for a tree nothing re-verified."*

`skills/atlas-resume/SKILL.md` said only *"re-enter at the stage **after** the last one recorded
`done`"*, with no exception. `ctxstore.STAGES` puts `OUTPUT` immediately after `REFINE`, so
following the resume skill **literally does the thing the orchestrator skill explicitly forbids** —
and it is the **sessionStart body**, the copy re-injected after a compaction, frequently the
orchestrator's only instruction at that moment. Of the two places this rule could have been missing,
it was missing from the more dangerous one.

**And it was missing from the opencode port too**, which the first pin would not have seen. A5
already taught that lesson — *a pin scoped to one runtime is itself the defect* — and the same shape
recurred here within hours. The pin now covers both.

The exception is copied **verbatim**, with its reason: a rule whose justification is stripped gets
re-derived away by the next author. `tests/test_resume_trailing_refine.py` asserts the two files
**agree** rather than checking one of them, because these are independently authored statements of
one rule that have already drifted once — and it pins the premises the exception rests on
(`STAGES` really does put `OUTPUT` after `REFINE`; `REFINE → CODED` is already legal in `fsm.py`, so
no new `advance()` is implied). Verified by three mutations: deleting the exception from either
runtime → RED, stripping the reason while keeping the rule → RED.

**Open defects: 4 → 3.**

## [3.6.0] — 2026-09-12

### Closed — A1, A7 (partial), A8: pins that did not pin, and numbers that were never true

**A1 — verified, not assumed.** Its recorded receipt `2871bfd` does not resolve in this repository,
so the item was carried open rather than grandfathered. Its behaviour is now confirmed by **two
killing mutations against `tests/test_output_missing_stage_is_reported_not_written.py`**: restoring
the forbidden `call \`advance\` for each` repair → RED; removing the prohibition's *mechanism*
(`st["current_state"] = stage`) → RED; clean → green. The work was real; only the record was broken.

**A7 — two vacuous pins made load-bearing.** Both were green against the exact edit they claimed to
forbid:

- **VP-4** asserted `assertNotIn("astlens.*type-check", text)` — a **regex handed to a literal
  substring check**, so only the 19-character string `astlens.*type-check` could ever fail it.
  Rewriting the SKILL to call `astlens` a type-check passed. A negative assertion over an open set
  cannot work; it now anchors the positive phrasing, which must occur exactly once.
- **VP-2** asserted `"missing" in output` — a word occurring throughout the block for unrelated
  reasons. It now anchors the bullet header that states the property
  (`**Tool-use completeness (informational, NEVER a gate).**`).

Both verified by mutation: `syntax/parse → type-check` → RED, dropping `NEVER a gate` → RED. *(VP-1
stays open — it is blocked by A4's adjacent prose. VP-3, VP-5/6, VP-8 and PIN-BLINDSPOT remain.)*

**A8 — documentation drift, including a number that was never true.**

- `SKILL.md` claimed the registry is *"80 KB, 1.4× this whole skill body"*. **Measured: 0.79× at
  HEAD** (the sweep measured 0.90× — it drifts because both files grow independently). **The number
  is removed rather than corrected**: it served no argument, and this repository's own
  `test_doc_testcount` already forbids literal counts in docs for exactly this reason.
- The resume list named `critic.json`, which **has no writer anywhere** — a resume told to reuse it
  finds nothing. Replaced with the artifacts that exist. `plan.md` stays: that line is its only reader.
- `rubric.md`'s PASS-bar items **3 and 4 cannot fire** — `quality.py` and `reqcoverage.py` emit
  `MEDIUM` only, and the gate tests `{CRITICAL, HIGH}`. They are now **stated as they behave**, with
  the V6 warning against "fixing" it by raising the heuristic to HIGH.
- Item 5 named `inventory_drift` as part of the run's check. It is a `make ci` target over *this*
  repository; a run never invokes it, so the coder was named a check it cannot observe.
- **`docs/overview.md` is now pinned** by `test_version_consistency`. The sweep found it reading
  `v1.1.0` against a `1.5.3.1` manifest — four releases stale. It has been correct only because a
  human remembered it on every bump, which is the property this gate removes.

**Open defects: 7 → 4.**

## [3.5.0] — 2026-09-12

### Fixed — A6: the repository recorded a FALSE GREEN as its own preferred direction
`docs/superpowers/plans/2026-07-27-honest-red-workstream.md` §3a item 3 recommended demoting
`out_of_scope_defects` from blocking to "coverage", calling it *"the safe direction under this
project's own measured diagnosis."* **That sentence was false when written.**

**Re-executed independently at HEAD before correcting anything** — `verdict.merge` / `verdict.gate`,
the S3(a) scenario (coder edits `src/app.py`, deletes out-of-scope `tests/test_guard.py`, every
other lens clean), one character changed at `floorsynth.py:336`:

```
severity HIGH    →  merged FAIL   gate UNVERIFIED
severity MEDIUM  →  merged OK     gate OK            ← FALSE GREEN
```

**And the trade it proposed saves nothing in either direction**, both halves measured at HEAD:
out-of-scope ids are `CORRECTNESS`, so V7 (`SKILL.md:1142`) forces a refine pass at *any* severity —
a MEDIUM costs the same pass a HIGH does; and the human gate filters to blocking severities
(`SKILL.md:1112`), so a demoted defect is seen by **nobody**. *"Demote to coverage" is a misnomer:
there is no coverage surface to demote to.* The trade was never cheap-for-safe — it was **a false
green for nothing.**

The false sentence is **struck through, not deleted**: removing it would hide that the project once
preferred it. §3b–3e now carry the reproduction, two further DO-NOT-BUILD candidates recorded rather
than dropped, the uncapped `fix_instructions` arity, and a **third** honest-RED source (the
`docs-naming` trap — which fired against this very programme when an unlinked plan document turned
`make ci` red).

**A number in my own correction did not reproduce, and is now attributed rather than asserted.** The
2026-07-31 sweep recorded 207,780 characters for the 500-dirty-file packet; measuring at HEAD gave
**20,890** — a ~10× gap explained by the length of the `fix` strings each run used, since the packet
is linear in them. What survives re-execution is the *structural* claim — **no cap, unbounded
growth** — and that is what the record now asserts. The sweep's figure is reported as its
measurement with its inputs.

**Open defects: 8 → 7.**

## [3.4.0] — 2026-09-12

### Added — release discipline, because this repository had none
Measured, and the number is the argument: on 2026-09-12 the manifest version moved **seventeen
times in one day** and produced **two tags**. Fifteen of those bumps were not releases — they were
commits wearing a version number, and for every one of them `README.md` told users to
`git clone --branch v<current>` against a tag that did not exist.

**The cause was an absent concept, not carelessness.** This project had no release process — no
`make` target, no policy, no checklist — while on this distribution channel the manifest version
**is** the delivery trigger: `claude plugin update` compares versions and refetches. A content fix
that needed to reach a user had no way to do it except to impersonate a release. Given one lever,
everything became that lever.

- **`make check-release-discipline`** — a version may not be bumped until the version before it is
  **tagged**. Refuses the exact sequence that happened; verified by mutation (a bump whose
  predecessor is untagged exits 1 and names it). Scope is deliberately narrow: only the
  *immediately preceding* version is checked, so the fifteen historical untagged versions are not
  retroactively demanded — manufacturing tags today to satisfy a gate would be a retroactive claim
  about history, the class this project corrects rather than commits.
- **`docs/release-policy.md`** — how a release is cut here, and a table of what each version gate
  does and does **not** prove. The line worth keeping from it: **consistency is not existence.** For
  fifteen versions the six version sites `test_version_consistency.py` pins agreed perfectly with
  each other while every one of them pointed at nothing.
- **The rule is also in `AGENTS.md`**, not only in `docs/`. That placement is the finding, not a
  detail: `README.md` already documented `claude --plugin-dir .` as the development mode that needs
  no version — and seventeen bumps happened anyway, because `AGENTS.md` is what an agent reads at
  session start. A rule filed where nobody looks is not a rule.

### The honest record
The seventeen CHANGELOG entries stay as written. Each described a real change at the time it was
written, and consolidating them into three tidy arcs today would falsify the record — the same edit
`A6` exists to correct. **Today's churn is left standing as the evidence for why this gate exists**,
exactly as A5's fictions were the evidence for widening its pin.

## [3.3.1] — 2026-09-12

### Fixed — the README told users to clone a tag that did not exist
Caught by the user, and it was worse than it first looked. The repository carried **twelve tags,
newest `v1.5.3.1`**, while the manifest read `3.3.0`: **fifteen releases shipped untagged.** For
every one of them `README.md` instructed `git clone --branch v<current>` — a command that **fails** —
and linked `releases/tag/v<current>`, which **404s**. The GitHub Releases page still advertised
`v1.5.3.1` as Latest, six weeks stale.

`tests/test_version_consistency.py` had pinned those two strings all along, but only that they name
the *current version*. **Consistency is not existence**: the gate proved the two numbers matched
each other while both pointed at nothing.

- `v3.3.0` is now tagged, pushed, and published as a GitHub Release.
- **`tests/test_release_tag_exists.py`** closes the class: the tag the README names must resolve,
  the release link must name the same tag, and the tag's own manifest must agree with it — so a
  reused or misplaced tag fails too. Verified by mutation: bumping the manifest without tagging
  turns it RED.
- Proof boundary stated in the module: it proves the tag **exists locally** and that the README names
  it. It does **not** prove the tag was pushed or that a Release was published — those need the
  remote, which this suite does not reach, and they stay a release-checklist item rather than an
  implied guarantee.

**Not backfilled.** The fifteen untagged versions are left untagged: a tag asserts "this commit is
that release", and manufacturing fifteen of them today to tidy a page would be a retroactive claim
about history — the class of edit `A6` exists to correct, not to commit.

## [3.3.0] — 2026-09-12

### Fixed — A5: the two fictions a subagent reads
R-1 of the defect-closure programme. **Both were still live at HEAD, six weeks after being found**,
and both were live in **both runtimes**.

- **`agents/security-critic.md` told an isolated critic it had a deterministic floor that does not
  exist.** Its item 4 named "any static-grep findings for known secret/eval/unsafe-shell patterns"
  as this lens's deterministic evidence. Three sources say otherwise: `scripts/quality.py:19-22`
  states in its own words that it *"has never carried"* such a grep; `CHANGELOG.md:751` records the
  phrase as killed from `rubric.md`; and the only real floor (`scripts/sast.py`, semgrep) is
  **mandatory-fail-open** — an absent binary, no network, or a failed rule fetch all return `[]`
  **silently**. A critic reading that sentence believes the known patterns were already checked, on
  the one lens that may have no deterministic floor at all. It now names `sast_defects` and states
  the reading an empty list actually carries: *"found nothing"* **or** *"did not run"*.
- **`agents/elite-coder.md` promised gating it could not deliver.** Six items sat under
  *"MECHANICALLY ENFORCED — you WILL be gated on these"*. Measured: `quality.lint_deliverable` emits
  exactly one severity (`_HEURISTIC_SEVERITY = "MEDIUM"`), `rubric.BLOCKING` is `{CRITICAL, HIGH}`,
  and gate clause 3 requires a *blocking* defect in `lint_defects` — so three of the six could not
  stop a change. Split into three honest tiers (**blocks** / **measured but cannot block** /
  aspirational) rather than demoted: which checks can stop you is information an opus coder should
  have, not a binary.

Pinned with the killing mutation **executed both ways**: clean → `OK`, fiction restored → `FAILED`.
The old pin covered `references/rubric.md` only — **that scope was the entire defect** — so the new
one sweeps every role file on both runtimes, and guards itself against an empty sweep reading as a
pass. My own correction text first tripped the new pin by naming the forbidden phrase while
*denying* it; reworded rather than loosening the pin.

### Verified — D1–D7 were already done, and nobody had recorded it
Each checked against its stated minimal fix: process-unique `.<pid>.tmp` + `os.replace` with a
self-cleaning failure path · `_MIN_SIGNAL_LEN = 2` defined and used · boundary coercion in
`load_overrides` · `if not pure.parts: return False` · `failures` last in **both** siblings with each
docstring naming the other · `_TempTreeCase` shared base · `out_name` absent. **The register was a
list of finished work nobody marked finished** — the same visibility failure the ratchet exists to
end, one layer deeper.

### The counter moved, and every closure carries a receipt
**16 open → 8 open.** Each closed entry carries `closed:f5a1bfa73170`, a commit that resolves and
names the item. Both bypasses were re-attacked and refused: a non-resolving sha, and a resolving sha
whose message never names the item.

Remaining open: **A1** (its recorded receipt `2871bfd` does not resolve — evidence present, record
broken), **A2, A3, A4, A6, A7, A8, A9**.

## [3.2.0] — 2026-09-12

### Fixed — v3.1.0's ratchet was not a proof, and a 6-lens challenge measured it
The open-defect ratchet shipped one release ago with a terminal state that carried no evidence.
`sed -i 's/\topen\t/\tclosed\t/' .open-defects-baseline.txt` — **no env var, no code change** —
printed *"16 item(s), 0 still open"*, exited 0, and left the whole suite green. Three of six lenses
found it independently; I re-executed it before accepting it.

`closed` is therefore no longer a state, it is a **claim with evidence**: the baseline must carry
`closed:<git-sha>`, the sha must resolve in this repository, and that commit's message must name the
item. Verified on every run, not only on regeneration — because the bypass was an edit to the frozen
file, which regeneration never sees. This does not prove a fix is correct; nothing here could. It
proves a human action stands behind the word, which is exactly what `sed` bypassed.

**Its first real use immediately caught a falsified record.** A1 — the one item the source sweep
marks DONE — cites commit `2871bfd`, which **does not resolve in this repository**. Its evidence is
present (`tests/test_output_missing_stage_is_reported_not_written.py`), so the work looks real and
the *receipt* is what is broken. A1 is carried as **open** until it is verified and closed with a
receipt that resolves. Grandfathering it would have been the first exception, and the first
exception is how this kind of mechanism dies.

### Added — the programme this ratchet exists for, and its challenge
`docs/superpowers/plans/2026-09-12-defect-closure-and-gentle-ai-adoption.md`: the ordered plan for
closing every declared open item and adopting what is worth taking from gentle-ai. Challenged by six
isolated lenses **before a line of it was executed**, per the S3 v2 precedent where a pre-build
challenge returned `DO_NOT_BUILD` and that was recorded as the process working.

Six `PROCEED_WITH_CHANGES`, one item-level `DO_NOT_BUILD`. What it killed, all re-executed by the
author before acceptance:

- **G3 (engram at GROUNDING) — `DO_NOT_BUILD`.** The plan's fence said "never in the gate". False on
  the shipped runtime: GROUNDING's own `context.json` is consumed by `pathcheck.cross_check`
  (`SKILL.md:843`), whose `pathcheck_defects` is a key `verdict.gate` reads (`verdict.py:139` →
  `UNVERIFIED`). **The fence was scoped by STAGE; the hazard is scoped by SINK.**
- **R-4 as seven fixes — dead.** All seven D items are **already implemented at HEAD** (`os.replace`,
  `_MIN_SIGNAL_LEN = 2`, `if not pure.parts`, `out_name` absent). The register was a list of finished
  work nobody marked finished. It is now verify-and-close.
- **"zero declared-open items, with the ratchet as the proof" — dead twice.** By the `sed` bypass
  above, and because the ratchet's denominator reads two markdown tables and structurally cannot see
  R1–R5, `AGENTS.md`'s pending decisions, or the plan's own G-series. Expanding it is now item R-6.
- **G1's justification withdrawn** — the defect it quoted is recorded closed in v1.5.2.1.
- **The plan's own header block was wrong**: it claimed 2180 tests / 1 failure where the tree had
  **2182 / 3**, and two of the three were caused by *the plan document's own existence* (unlinked, it
  tripped `inventory-drift`, which moved the doc count `AGENTS.md` pins). Both fixed; numbers
  re-measured. A header block asserting numbers nobody executed is the overclaim this repo keeps
  catching in itself.

§7 also records what the challenge **refuted**, because a section whose purpose is that nothing is
dropped silently must carry the findings that did not survive either.

## [3.1.0] — 2026-09-12

### Added — the open-defect RATCHET (`make check-open-defects`)
Borrowed from [gentle-ai](https://github.com/Gentleman-Programming/gentle-ai), which freezes
tolerated-but-undesirable populations in `.*-baseline.txt` files that CI allows to shrink and never
to grow. This repository had **no such mechanism at all** — its existing gates are binary, and
"baseline" here meant a git diff starting point, nothing more.

**The problem it closes.** This project knows about a great deal of open work and every bit of it
lives in prose, spread across documents nobody counts:

| Registry | Items |
| --- | --- |
| `docs/superpowers/plans/2026-07-31-open-defect-surface.md` | A1–A9 — a 13-agent sweep produced 39 surviving findings collapsed into nine units; **A1 is done and A2–A9 have sat "ready" ever since**, analysed, planned, never executed |
| `docs/superpowers/plans/2026-07-19-skills-era-hardening-analysis.md` | D1–D7 |

Nothing counted them and nothing noticed when the count went **up**. That is not a scheduling
problem, it is a visibility problem: *an item nobody counts is an item nobody closes.*
`.open-defects-baseline.txt` now freezes all 16 (15 still open). Closing one is a deliberate
two-step act — fix it, then regenerate — and the diff shows the count going down. Growth is equally
visible, which is the half a to-do list never gives you.

**Proof boundary, stated rather than implied.** This proves DECLARATION AGREEMENT, not completeness.
The source sweep says so itself: *"This is a lower bound, not a total. Twice in the preceding session
a census said 'three sites' and the true counts were five and four."* Identifying an undeclared
defect stays human work; the mechanism only guarantees that once identified it cannot quietly
disappear or quietly multiply.

**The first version shipped a miscount, and the tests now pin it.** Matching on row shape alone
reported **23 items where 16 exist**: the D document carries two tables keyed by the same ids — the
registry and a separate execution plan. Parsers are now bound to their canonical table *header*, so
the parse is exact and fail-loud: rename a header and the row count drops below the declared
minimum, which raises rather than under-reporting. A ratchet that miscounts is decoration.

11 tests, and the load-bearing ones are negative — they feed the checker a grown, shrunk and
drifted population and assert it notices. Verified live: injecting a fake `D8` into the registry
made `make check-open-defects` exit 1 and name it.

### Assessed and deliberately NOT taken from gentle-ai
- **4R lenses** (Risk/Resilience/Readability/Reliability) — this repo's 6 are better founded: three
  fully deterministic plus three judgment lenses with mechanical floors. 4R is judgment throughout.
- **Informational-only review outcomes.** RDD's review "records evidence, it does not authorize or
  block anything." This harness's entire value is that its gate is *authoritative*; adopting that
  would dissolve it.
- **Risk-tiered review effort** (Low = 0 lenses, High = 4). A real cost lever, and refused on
  principle: *something* must compute the risk tier, and if a model does, a model has entered the
  gating path — which `verdict.merge`/`gate` exist to prevent. RDD can afford it because its outcome
  is informational. This one cannot.
- **Vendoring the Go/SQLite stack.** Engram is used, if at all, through MCP when present — never as
  a hard dependency, and never inside the gate.

## [3.0.0] — 2026-09-12

**Breaking: the vendored set is 114 packages, not 115.** `email-to-calendar` has been removed.

### Removed
- **`email-to-calendar` (55 files).** It was built end-to-end for a different agent runtime, not
  merely branded for one: `BOOT.md` and `SETUP.md` assume a `~/.openclaw/workspace/` directory
  layout, a `HEARTBEAT.md` file, and that runtime's scheduling model, across 17 files. Unlike the
  four packages patched in v2.5–v2.6, this is not a wrong tool name or a dead path that can be
  corrected in place — the whole operating model is someone else's. Shipping it meant shipping a
  package that cannot work here and whose failure is silent. Removed rather than left as dead weight:
  nothing should appear in this tree that does not belong to this project.

### Changed
- Counts updated everywhere they are stated: **114 vendored packages, 657 files, 117 skills** total
  on an installed plugin (114 + 3 first-party). README badge, headline, TOC anchor, category table
  (Productivity 16 → 15), FAQ, `AGENTS.md`, `docs/overview.md`, `references/system-map.md`,
  `references/skill-registry.md`.
- `docs/overview.md` also described the library as "official **Kimi** skills" — a vendor name for a
  set that comes from several ecosystems. Now simply "official skill packages".
- The inventory pins in `tests/test_skillextract.py` and `tests/test_skillregistry.py` moved
  115 → 114 and 712 → 657. **These pins are the gate that caught this removal**, so each now carries
  a note saying when and why it moved — if CI goes red on them, the question is whether the inventory
  change was intended, never whether to bump the number.

### Kept deliberately — attribution is not clutter
Author bylines in vendored packages (`Built by @… · Published on ClawHub`) and the authors' own
publishing runbooks **stay**. They are *true* statements about who wrote the code, unlike the
`equity-research` disclaimer removed in v2.5.0, which was a *false* statement about who issues
**your** report. 76 of these packages carry a `license:` field and most open licences require
attribution be preserved; stripping a byline would also make third-party work read as first-party,
which is the opposite of what the sha256 manifest exists to show.

Manifest re-anchored, `skillextract --verify` → `VERIFY ok skills=114 files=657`, registry rebuilt.

## [2.6.0] — 2026-09-12

### Fixed — cross-runtime artifacts in four more vendored skills
The v2.5.x pass looked for one vendor's name. A wider sweep — for *any* other agent runtime's tool
names and sandbox paths — found four more packages giving the agent instructions that cannot execute
here. Same failure shape every time: they run, and quietly do the wrong thing.

- **`equity-research`** pointed at `/app/.agents/skills/xlsx/reference/` for the xlsx skill's
  reference material (a path from another runtime's sandbox), and told the agent to render Mermaid
  diagrams with `browser_visit` / `browser_screenshot` / `mshtools-browser_visit` — tools neither
  Claude Code nor opencode has. Now: the real relative path, and drive headless Chromium yourself via
  `Bash`+Playwright (or a configured MCP browser tool), with the rule stated plainly — *do not call a
  browser tool by a name borrowed from another runtime.*
- **`sun-path`** told the agent to deliver its generated images "via the OpenClaw message/media tool"
  and to write them into `~/.openclaw/media/` — a tool and a directory that do not exist here, so
  every image would land somewhere unreachable. Now: write to the working directory or `/tmp` and
  tell the user the path, with an explicit **never write into the skill's own install directory**
  (that directory is sha256-anchored; a stray file there fails `skillextract --verify`). Its setup
  note also assumed a `clawhub`-managed install; it now describes the real dependency problem,
  including the PEP 668 / user-site trap this repo hits.
- **`xlsx`** named `web_search` as an example external tool in its citation rules → `WebSearch` /
  `WebFetch`.

### Deliberately NOT changed
- `openclaw:` blocks nested under `metadata:` in `browse`, `competitor-analysis`,
  `gitlab-cli-skills`, `imap-smtp-email` — a namespaced key other runtimes ignore. Harmless.
- `playwright-scraper-skill`'s "Using with OpenClaw" install section — legitimate multi-platform docs.
- `clawhub` / ClawHub mentions in `chart-image`'s README and `sun-path`'s PUBLISH.md — the authors'
  own attribution and publishing instructions. Rewriting someone's byline would be its own defect.
- **`email-to-calendar` — reported, not touched.** It is built end-to-end for OpenClaw: `BOOT.md` and
  `SETUP.md` assume a `~/.openclaw/workspace/` layout, a HEARTBEAT file, and that runtime's scheduling
  model, across 17 files. That is a port, not a patch, and it needs a decision rather than a
  find-and-replace.

Manifest re-anchored (5 files), `skillextract --verify` → `VERIFY ok skills=115 files=712`,
registry rebuilt.

## [2.5.1] — 2026-09-12

### Fixed
- `find-skills`' ported note quoted the other runtime's dead sandbox paths verbatim while explaining
  what had been wrong with them. Asked whether the skill mentions those paths, agents on **both**
  hosts answered yes — the literal strings were salient even sitting inside an explanation rather
  than an instruction. A skill whose entire job is finding skills must not carry a runnable-looking
  dead path at all, so the note now describes them without naming them and points only at the real
  locations. Manifest re-anchored; `skillextract --verify` green.

## [2.5.0] — 2026-09-12

### Fixed — two vendored skills that ran, but produced wrong output
The 115 vendored packages are **not** locked to the retired runtime: none names one of its tools,
and all 118 skills carry only the universal `name:`/`description:` frontmatter both hosts read.
Verified live on both — Claude Code exposes all 118 under `atlas-orchestrator:` and loads a vendored
body; opencode loads one too. Two packages were the exception, and neither failed loudly:

- **`kimi-find-skills` → `find-skills`.** It instructed the agent to scan `/app/.agents/skills/` and
  `/app/.user/skills/` — the *other* runtime's sandbox paths — using that runtime's tool names
  (`shell`, `web_search`, `browser_visit`). On Claude Code and opencode those paths do not exist and
  those tools are not callable, so a skill whose entire job is finding skills could only ever answer
  "nothing found". Rewritten against the real locations (`~/.claude/skills/`, `.claude/skills/`,
  plugin caches, `~/.config/opencode/skills/`, `.opencode/skills/`, `skills.paths`) and the real
  tool names, with an explicit prefer-installed-over-remote rule and a "third-party skills are
  instructions the agent will follow" caution before recommending one.
- **`equity-research` no longer signs reports with someone else's name.** It hardcoded a third-party
  research brand as the **issuing entity**: a cover logo bar, a watermark, and a mandatory
  compliance disclaimer naming that brand as issuer in three languages. On any deployment but that
  vendor's own this is a false attribution on a financial document. Replaced with `<ISSUING ENTITY>`
  plus a mandatory **"Issuing entity — configure before first use"** section giving exactly two
  honest options: substitute an organisation that accepts responsibility for the analysis, or strip
  the brand bar and issue it unattributed. CSS/HTML classes de-branded with it.

### Note for maintainers
Both are **local patches to third-party content**, re-anchored in `references/skills-manifest.json`
(`skillextract --verify` → `VERIFY ok skills=115 files=712`). Re-running `make skills-extract`
against the original archives **overwrites them** — re-apply after any re-import. Recorded in
README's "Using the 115 skills" section too, where someone doing that import will actually look.

## [2.4.0] — 2026-09-12

### Added
- **`opencode_tiers.py` now PROVES every pick instead of trusting the catalogue.** `probe_model()`
  makes one minimal real call per candidate and `assign(..., verify=...)` walks the ranked list until
  a model actually answers, reporting every one it skipped. Fail-closed: an error, a timeout or a
  retirement all count as unusable.

### Fixed
- **The catalogue's `status` field is not trustworthy, and this was measured, not suspected.**
  `nvidia/mistralai/ministral-14b-instruct-2512` reported `status: "active"`, was selected by v2.3.0's
  selector, written into a live config, and failed the very first real subagent dispatch with
  **HTTP 410 Gone — "reached its end of life on 2026-07-27"**: six weeks dead and still listed. Its
  only distinguishing signal was an older `release_date`, and a date is a proxy, not a fact. On a
  re-run with probing, **34 of the 110 "eligible" models failed a real call — including the
  top-ranked strong pick**, which had been assigned to `elite-coder`.

### Verified live
- **opencode subagent dispatch — the last open gap.** A `task`-tool dispatch of `context-scout`
  returned `DISPATCH-RESOLVED` with a well-formed grounding digest whose reported sha256 matches the
  target file byte for byte. Both runtimes are now confirmed at the dispatch layer, not just the
  skill-load layer.

## [2.3.2] — 2026-09-12

### Fixed — README
Nine defects, one of which had become **factually false**.

- **"Proven live" claimed the thing that matters most had not happened.** It said a full live
  `INIT → OUTPUT` run of the orchestrator skill "has not yet been executed on Claude Code (open gap
  G39)" — and the same caveat was repeated in Quick start. That run was executed on 2026-09-12 and
  reached `OUTPUT` with a merged critic verdict of **OK**, zero CRITICAL and zero HIGH. The section
  now carries the real evidence: the task, the full stage path, the deterministic gate results, the
  isolation-lane behaviour, and the genuine bug the refine pass caught (`\d` matching all Unicode
  decimal digits, so `parse_duration('٤٥m')` silently returned `2700`). G39's own dated audit is left
  as written; the README no longer repeats a closed gap as current.
- **The install commands were marked "not yet independently re-verified live."** They were
  re-measured end to end on Claude Code 2.1.269 — `marketplace add`, `install`, and `update` carrying
  2.0.0 → 2.3.1 in place, with all seven `atlas-orchestrator:<role>` subagent types resolving.
- **The repository layout omitted entire top-level trees**: `runtimes/opencode/` (the whole secondary
  runtime), `hooks/`, `bench/`, `.github/workflows/`, `Makefile`, and six of the gate scripts
  including the two added this week.
- **"Developing" described seven `make ci` targets; there are eight.** It now also states the rule
  that v2.3.0 violated: **stage before running CI**, because the residue gates scan `git ls-files`
  and cannot see an unstaged file — a gate that cannot see its subject goes green while proving
  nothing.
- **"Honest limits" was missing three real caveats**: the host-dependent `pipefail` test (red on a
  stock desktop, green on the GitHub runners — the README previously implied a uniformly green
  suite), the opt-in `ATLAS_LIVE_MEMCAP` OOM tests, and the fact that opencode tiers live outside
  this repo with nothing re-checking them when a provider changes.
- Smoke test no longer suggests `--permission-mode bypassPermissions` — a ping needs no tools, and
  the flag trips safety classifiers. Release pin example refreshed. Table of contents was missing
  "Model tiers". The design-goal quote naming Kimi now says when it was set. Capability count said
  four in one place and five in another.

## [2.3.1] — 2026-09-12

### Fixed
- **v2.3.0 shipped a gate that failed on its own source — a false green of exactly the class the
  gate was written to catch.** `check_rename_residue.py` scans `git ls-files`. Its own two files
  were **untracked** when `make ci` ran, so the gate could not see them; `ci` went green, they were
  committed, and the very next run failed on the checker's own source with 13 violations. The green
  proved nothing because the thing it was asked to judge was not yet in its scope. Root cause is
  ordering, not logic: CI was run *before* staging.
- The checker's own source and its own test module are now exempt **by rule** — a linter cannot
  forbid the pattern it exists to define. The exemption is two named paths and nothing more.
- `stale_self_exemptions()` is the part that matters more than the exemption: it fails the run if
  an exempt path no longer exists. Renaming the module without updating `SELF_EXEMPT` would
  re-expose its own source to its own rule; deleting the test module would leave an exemption
  covering a path anyone could later re-create. Pinned by `TestTheSelfExemptionCannotRot`.
- Cost stated rather than implied: `tests/test_rename_residue.py` is exempt wholesale, so a genuine
  miss written into that one file would not be caught. Accepted — the file exists solely to
  exercise this checker.

## [2.3.0] — 2026-09-12

### Added
- **`scripts/check_rename_residue.py` + `make check-rename` — the gate the v2.0.0 rename never had.**
  That rename shipped with `make ci` fully green while **thirteen live files still said
  `kimi-atlas`**, and one was not cosmetic: `hooks/session-resume.sh` printed
  `/kimi-atlas:atlas-resume` — the load-bearing manual recovery path — a slash command that cannot
  resolve under the new plugin name. A user following the pointer the hook gave them hit a dead
  command at exactly the moment they needed it.

  Nothing caught it, and the reason is precise: `check_cc_migration_residue.py` forbids Kimi
  *runtime* tokens (`${KIMI_SKILL_DIR}`, `ReadMediaFile`, the old built-in subagent types). It says
  nothing about the project's own **name**. The rename therefore rested entirely on one pass of
  human find-and-replace — which is exactly the shape of work that misses thirteen files.

  **Exemption is by rule, never by accumulation.** An open-ended allowlist of "files that currently
  fail" is how a gate dies. Historical record is exempt structurally — dated
  `docs/superpowers/{plans,specs}/YYYY-MM-DD-*`, dated `references/*-validation*.md` /
  `*-audit-*.md`, `PLAN.md`, `CHANGELOG.md`, the two docs *about* the retired runtime,
  `tests/corpus/**`, `scripts/corpusbuild.py`, `probe/`. Everything else needs a **line-level
  admission**: the offending line (or the single comment line directly above it) must say
  `former name` / `formerly` / `legacy name` / `pre-rename` / `RENAME-RESIDUE-OK`. Adding an
  exemption is thus no longer a quiet edit to a list — it is a greppable claim a reviewer sees in
  the diff.

  16 tests, and the load-bearing ones are **negative**: they replay the real v2.0.0 misses (the
  broken slash command, the `make help` banner, a hook comment, stale prose in a test docstring,
  the LICENSE holder line) and assert this gate blocks each. A gate that merely passes on today's
  tree proves nothing — the tree was green while all thirteen were live.

### Fixed
- Five test modules described **current** behaviour under the **old** product name — the subtlest
  residue class, invisible to every existing gate: `tests/test_predcov.py` (×4),
  `test_check_artifact_naming.py`, `test_ctxstore.py`, `test_skill_symbol_resolution.py`,
  `test_v1521_regressions.py`. The genuinely-legacy fixtures in `test_cc_migration_residue.py` and
  `test_phase0_packet_by_reference.py` now carry an explicit `RENAME-RESIDUE-OK` admission instead
  of being indistinguishable from a miss.

Clean-env `make ci`: **2157 tests**, 1 failure — the pre-existing host-caused pipefail test.
`make check-rename` scans 1152 tracked files and reports zero residue. `check.yml` runs `make ci`,
so the new gate covers GitHub CI with no workflow edit.

## [2.2.2] — 2026-09-12

### Added
- **`scripts/opencode_tiers.py` — capability-derived model tiers for the opencode runtime.**
  v2.2.0 shipped the tier *policy* for opencode but left the actual model names to the operator,
  by hand. That is not a policy, it is a guess that rots: nobody can know which of ~150 models can
  hold an atlas role, and the answer changes whenever the provider set does. `opencode models
  --verbose` already publishes exactly what the decision needs (`capabilities.toolcall`,
  `.reasoning`, `.interleaved`, `limit.context/output`, `cost`, `status`), so the tier is now
  *derived*. Eligibility is a **correctness gate, not a preference** — a model without `toolcall`
  cannot read a file, run a command, or return a structured result. Measured live: **151 considered,
  110 eligible, 41 rejected.** Decisions are pure functions (`eligible`/`rank_strong`/`rank_fast`/
  `assign`), pinned by 22 tests, so the ranking is reproducible with no network call.
- `--apply` merges the tier block into an existing `opencode.json` without disturbing any other key.
  With one eligible model it degrades **loudly** (`DEGRADED` in the report); with none it writes
  nothing and exits non-zero, because a wrong tier is worse than no tier.

### Fixed
- **The fast-tier ranking, corrected by running it against a live install rather than reasoning
  about it.** Ranking `context-scout` on cost alone looked obviously right and was wrong: of the
  110 eligible models, **79 reported `cost: 0`** — the field collapses "genuinely free" and "price
  not reported" into one value. With 72% of the field tied at zero the sort fell through to the
  alphabetical tie-break and handed the *mechanical* role a premium reasoning model, the exact
  inversion this policy exists to prevent. Now ranked on **not**-`reasoning` first (populated for
  every model, and the right shape for a role whose own body says "Output **only** facts"), with
  cost demoted to a tie-break. Pinned by `TestFastTierDoesNotTrustCostAlone`.

## [2.2.1] — 2026-09-12

### Changed
- **The two live OOM-kill tests in `tests/test_proccap.py` are now opt-in** behind
  `ATLAS_LIVE_MEMCAP=1`. They are the only thing in the suite that deliberately drives a real
  cgroup to a kernel OOM, and on a desktop that is *visible*: `gsd-housekeeping` turns every
  memcg OOM under `user@<uid>.service` into an **"Application Stopped — Device memory is nearly
  full"** popup. That popup is simply wrong here — measured during a suite run: **30 GiB RAM,
  23 GiB available, swap at 56 KiB**, and the kill was `CONSTRAINT_MEMCG` against this suite's
  own **50 MB** cap, not device memory. 26 such kills in 7 days, every one inside an
  `atlas-proccap` scope and none system-wide. Firing a false low-memory alert on every
  `make test` trains the user to dismiss the one notification that would matter if it were ever
  real.

  **What opt-in costs, stated rather than glossed:** the code-level regression — dropping
  `MemorySwapMax=0` from `proccap._build_wrapper` — stays pinned **on every host, by default**,
  via `TestBuildWrapper.test_cgroup_backend_denies_swap` and
  `TestBuildWrapperArgv.test_cgroup_argv_denies_swap`, which assert on the argv and kill nothing.
  What is no longer checked by default is one level lower: that systemd and the kernel on *this*
  host still honour that argv. That is a platform-behaviour change, not a code change, so it
  belongs in a deliberate run. Verified both ways: `ATLAS_LIVE_MEMCAP=1 python3 -m unittest
  tests.test_proccap` → 67 tests, OK, kills real; default `make ci` → 2119 tests and **zero**
  OOM events in the journal.

## [2.2.0] — 2026-09-12

**The model-tier rule is now a written, falsifiable criterion rather than a per-role judgement call —
and applying it moved `planner` to `opus`.** v2.1.0 fixed the `elite-coder` inversion but left
`planner` deliberately unpinned as an open product decision. Closing it required saying *what makes a
role high-tier*, in terms a future maintainer can check rather than re-litigate.

### The criterion

A role takes the strongest model if **any** of these holds:

1. **It writes** — its `tools:` include `Write`/`Edit`, so it authors what every other role only grades.
2. **Its output is not mechanically falsifiable** — no script in `scripts/` can prove the answer
   wrong, so a weak model's defect propagates instead of being caught.
3. **It is an untrusted-content boundary whose output steers what gets written.**

A role may take the cheaper tier only if **all** hold: no `Write`/`Edit`; a deterministic gate that
would catch a wrong answer; and a failure mode that is caught-and-retried rather than silently
carried into the diff.

### Changed
- **`planner`: `sonnet` → `opus`** (clauses 2 and 3). The root gates the plan-DAG's **form** —
  disjoint `scope_paths`, gap-free `success_criteria` partition, acyclic `deps` — and never its
  **semantics**. A coherent-looking but wrong decomposition passes every one of those gates and then
  dictates what each `elite-coder` node implements. A `planner` defect is therefore not caught, it
  **multiplies** across nodes; the "degrades safely to a single node" escape hatch only fires for a
  *malformed* DAG, never a merely wrong one.
- `context-scout` stays `sonnet` — the one role clearing all three cheap-tier conditions
  (read-only; `pathcheck.cross_check` plus a per-file sha catch an invented path). **The residual is
  recorded rather than hidden:** its free-text `conventions`/`constraints` have no deterministic
  gate. Revisit if that output is ever allowed to steer a diff on its own.

### Added
- The criterion and the full role→tier table are documented in `README.md` ("Model tiers") and
  encoded as comments on `_REQUIRED_MODEL_TIER` in `tests/test_skill_frontmatter_schema.py`, so the
  test that enforces the table also explains it.
- `runtimes/opencode/README.md` gains a "Model tiers on opencode" section. The opencode role files
  deliberately carry **no `model:` key**: opencode is provider-agnostic and an install may have no
  Anthropic provider at all — measured, not assumed (`opencode models` on the development machine
  returned **152 models, none of them Anthropic**). Hardcoding a provider/model string in the
  committed role files would break every install lacking that provider, so the tiers are applied in
  the user's own uncommitted `~/.config/opencode/opencode.json` and only the *policy* ships.

## [2.1.0] — 2026-09-12

**The write-capable role now runs on the strongest model, and the rename's live-code residue is
closed.** `elite-coder` shipped on `model: sonnet` while all four READ-ONLY critics shipped on
`model: opus` — the one role that *authors* the artifact had the weakest model; the four that only
*grade* it had the strongest. That allocation is inverted on three independent axes, and the role
bodies are the evidence:

- **Authorship vs. grading.** `elite-coder` is the only role holding `Write`/`Edit`. Grading a weak
  diff well never yields a strong diff. Its own body names the judgment list as "where **elite** is
  actually won or lost" — enumerate edge/error paths before writing, match repo conventions exactly,
  trace every external input to its sink.
- **Budget, honestly counted.** A weaker coder does not save tokens: it raises the REFINE rate, and
  every refine pass re-dispatches the coder *and* re-invokes three opus critics. Sonnet at the coder
  is a false economy the harness pays for three times over.
- **Blast radius.** `elite-coder` is the sole untrusted-input sink that also holds
  `Write`/`Edit`/`Bash` — it reads target build stdout/stderr an attacker can influence, behind a
  fence it must hold unaided. The critics are read-only. The weakest model sat where the blast
  radius is largest.

`context-scout` stays on `sonnet` deliberately — its body mandates "Output **only** facts — no
prose, no recommendations, no implementation", its output is schema-validated and cross-checked by
`pathcheck.cross_check`. `planner` also stays on `sonnet` and is **deliberately left unpinned** as an
open product decision: its DAG is mechanically gated (disjointness / criterion-partition /
acyclicity) and degrades safely to a single node, but its own body concedes "the harness cannot
catch semantic incoherence from a bad decomposition".

### Added
- `tests/test_skill_frontmatter_schema.py`: `test_every_role_model_matches_the_enforced_tier_table`
  (pins role → tier) and `test_every_write_capable_role_runs_on_the_strongest_model` (the general
  invariant, so a *new* write-capable role cannot ship weak). The suite previously validated only
  that `model:` was *some* known string — which is exactly how this inversion shipped unnoticed.

### Fixed
- **`hooks/session-resume.sh` pointed users at a command that no longer exists.** It printed
  `/kimi-atlas:atlas-resume` — the load-bearing manual recovery path — which cannot resolve under the
  new plugin name. Now `/atlas-orchestrator:atlas-resume`. This was a genuine functional break, not
  a cosmetic one.
- Live-code rename residue the v2.0.0 pass missed, none of which `make check-cc-migration` looks at:
  `hooks/{init-env,telemetry,guard-destructive,session-resume}.sh` (including the user-visible
  `guard-destructive` DENY message), `Makefile` (the `make help` banner), `.githooks/pre-commit`,
  `bench/{__init__,report,run_bench,scorer}.py` (including the printed scorecard title), `LICENSE`,
  and the Claude-Code-era probes `probe/probe_cc_{agent_enforcement,sessionstart_injection}.sh`.
- `agents/context-scout.md` instructed a live Claude Code subagent with a fact about a **retired
  platform** ("On Kimi Code the `explore` subagent is read-only…"). Now states the actual mechanism:
  its own enforced `tools:` frontmatter grants no `Write`/`Edit`.
- Article agreement left by the find-and-replace rename: `a atlas-orchestrator` → `an
  atlas-orchestrator` (6 sites across `agents/` and `runtimes/opencode/agent/`).

### Verified live (not merely "tests pass")
- **Claude Code** — `claude --plugin-dir . -p "/atlas-orchestrator:atlas ping"` returned the exact
  contract line `atlas-orchestrator loaded OK — /atlas-orchestrator:atlas <rough coding request>`.
  The renamed dispatch prefix resolves.
- **opencode** — `opencode run --agent build "Use the atlas skill with the single argument: ping"`
  returned `atlas-orchestrator loaded OK (opencode port)`. **Caveat, and it matters:** this only
  happens once opencode's `skills.paths` points at `runtimes/opencode/skill`. A host config pointing
  it at the repo's root `skills/` silently loads the **Claude Code** skill on opencode — whose
  `Agent`/`AskUserQuestion`/`BashOutput` tool names do not exist there. The port is correct; it is
  reachable only through correct host configuration.
- Suite: 2119 tests, 1 failure — the pre-existing, host-environment-caused
  `test_at_least_one_discovered_shell_rejects_pipefail`. Every other `make ci` target green.

## [2.0.0] — 2026-09-12

**Renamed `kimi-atlas` → `atlas-orchestrator`, and fixed an in-flight `opencode-port` branch
that had broken the shipped Claude Code plugin.** Both are breaking changes for anyone who had
pinned the old name or dispatch prefix; no user had installed the plugin under the old name
before this release, so no migration/back-compat shim is provided.

- **The rename.** The plugin no longer supports Kimi CLI at all (see the 2026-08-20 migration
  below), so a name built on "Kimi" was actively misleading to new users. Every current-identity
  occurrence is updated: `.claude-plugin/plugin.json`/`marketplace.json` (`name`, `author`), the
  `kimi-atlas:<role>` subagent dispatch prefix used throughout `skills/atlas*/SKILL.md` and
  `runtimes/opencode/skill/*/SKILL.md` (now `atlas-orchestrator:<role>`), the `/kimi-atlas:atlas`
  slash-command form (now `/atlas-orchestrator:atlas`), `agents/*.md` role-file prose, README.md,
  AGENTS.md, `hooks/hooks.json`, and the current (non-dated) `references/*.md` design docs. The
  public repository was renamed to `github.com/null0xxx/atlas-orchestrator` (GitHub redirects the
  old URL). **Left deliberately unchanged, on purpose:** every dated `docs/superpowers/{plans,specs}/*`
  document, `PLAN.md`, dated `references/*-live-validation.md` / `*-audit-*.md` probe records, and
  every earlier CHANGELOG entry below this one — these are historical record of decisions and
  measurements made when the project was actually called `kimi-atlas`, and rewriting them would
  falsify that record (the same rule `test_version_consistency.py` already enforces for version
  numbers). `docs/overview.md` and `references/architecture.md` still describe the plugin's
  original Kimi-Code-only architecture almost verbatim and were never brought current even through
  the 2026-08-20 Claude Code migration below — that is pre-existing documentation debt, not
  something this release attempts to fix, and is called out here so it isn't mistaken for settled.
- **The `opencode-port` branch fix.** A prior branch (`f89009d`, `313d8bf`, `19f96ff`) had
  rewritten the canonical `skills/atlas*/SKILL.md` files in place with opencode-specific dispatch
  syntax, which broke the packaged Claude Code plugin outright: 14 of this repo's own tests went
  red (wrong dispatch-prefix convention, a corrupted heredoc-terminator count, and non-ASCII
  characters leaking into a line this repo's own tests treat as "executed surface"). It also
  hardcoded one developer's absolute filesystem path into the shipped opencode orchestrator
  prompt's INIT step, which would have broken `from scripts import <mod>` on every other install.
  The three canonical `skills/atlas*/SKILL.md` files are restored to their Claude-Code-native
  content (CI green again); the opencode port now lives at `runtimes/opencode/{agent,skill}/`
  (previously only in one developer's untracked `~/.config/opencode/`, so it was not reproducible
  by anyone else), with the hardcoded path replaced by `git rev-parse --show-toplevel` and the two
  test-tripping prose defects fixed. See `runtimes/opencode/README.md` for the two-target layout.
- Kimi CLI support remains fully absent, unrelated to the above — it was deliberately and
  completely retired on 2026-08-20 (see that entry), before this branch or the rename existed.

## [1.5.3.1] — 2026-07-30

**The v1.5.3 tarball did not pass its own gate.** No runtime code changes here — the plugin
behaves identically — but `make ci` against `git archive v1.5.3`, the artifact users actually
install, failed four tests. All four were environment artifacts rather than defects: every
cited file was present, and the checks were asking git questions of a tree that is not a git
repository. This project treats a red that carries no information about the thing it claims to
check as a defect in its own right, so it is fixed rather than explained away.

- **A citation check built its file set from `git ls-files`**, which returns empty outside a
  work tree — three cited files reported "not in the repository" while all three shipped. Now
  derived from git when the tree IS a work tree and from the filesystem otherwise. In a clone
  the git answer is stronger (tracked implies present) and is preferred; in an export there is
  nothing to be tracked by, and *"the file shipped"* is exactly the right question of a release
  artifact.
- **A skip guard named the wrong precondition.** It gated on the git *binary*, but
  `scripts/install.sh` deploys the committed `HEAD` via `git archive` and refuses without a
  work tree and a commit. In the export the binary check passed, the installer correctly
  refused, and the test reported a failure about backup behaviour it had never reached.
- **Nothing pinned the version.** `make ci` passed identically before and after the v1.5.3
  manifest bump, so the four places stating the current version were kept in step by hand — a
  release shipping with `README.md` pinning the previous tag would have been green all the way
  through the gate. `tests/test_version_consistency.py` now pins the manifest against
  `plugin_meta`, the CHANGELOG entry *and* that it is the newest, README's pinned-install
  example, `AGENTS.md`'s project line and open-items heading, and `references/system-map.md`.
  It also pins the other half of the rule: **historical version prose must survive**, so the
  checks can never be satisfied by scrubbing older releases out of the record.

Verified: `make ci` EXIT 0 in a clone **and** against `git archive` of this commit — 1706
tests both ways.

## [1.5.3] — 2026-07-30

**A live false GREEN is closed, and two headline claims this project made about itself are
WITHDRAWN because measurement refuted them.** This release ships more retractions than features, and
that is the point: every number below was executed, and the ones that did not survive are struck out
rather than defended.

### The defect that mattered — a green over unreviewed work

- **An unresolvable `baseline_sha` could ship a substantiated-looking green.** No attacker required:
  a deleted branch or a pruned worktree is enough. `difftool.capture` never raises and degrades
  silently — every `_tracked_at` probe fails, so the whole tracked-modification channel is dropped
  and `diff.patch` contains **none of the coder's edits to tracked files**. It is not empty, though,
  if the coder also created one new file, so `floorsynth.empty_diff_defect` stays silent;
  `git_tree_has_baseline` returns False at the same moment, so `out_of_scope_defects` is fed `[]` and
  the S3(a) control switches off too — while `runcheck` still executes the modified tree. Six lenses
  then review a diff holding none of the work. Measured end to end: an honest baseline yields a 321 B
  diff containing the edit; an unresolvable one yields 146 B containing none of it.
  **This violates THE ONE GUARANTEE and was PRE-EXISTING — recorded nowhere until now.**

  The fix **uses information the program already had**: `git_tree_has_baseline` was already computed
  at Step 4+5, purely to gate `out_of_scope_defects`, far downstream of the capture whose evidence it
  governs. It is now consulted where the evidence is taken. **No new blocking predicate, no new gate
  condition, no new terminal, no new function, and `scripts/verdict.py` untouched** (blob `57062e71`,
  byte-identical across six releases). An unresolvable baseline routes to the could-not-verify
  terminal that already exists and never reaches `merged_critic.json`.

  The guard's condition is **narrow on purpose and was probed before shipping**:
  `git_tree_has_baseline` returns False for *four* different situations, and a two-clause version
  aborted the documented non-git sandbox lane — where `capture` produces **complete** evidence. That
  first version manufactured a RED on honest work, which this project ranks as worse than the bug it
  closes. Three clauses; all four honest shapes silent; only a recorded-but-unresolvable baseline on
  a git tree fires.

### Two claims withdrawn

- ~~**Phase 0 — packet by reference, −14.3% cost-weighted.**~~ **FALSIFIED.** Built, run 12× across
  three dogfood targets with same-plugin control pairs, **measured +4.0%** on the tightest-controlled
  target. The dispatch change itself ships and works (12/12 runs `rc=0`, no run degraded, every role
  resolved by reference) — it simply does not buy what it was built to buy, and it costs turns
  (+17.3%). **The whole resident-bytes cost lever is withdrawn with it:** 95.17% of all input is
  cache-read and `inputCacheCreation` is identically 0, so removing resident bytes removes the
  *cheapest* token class while adding full-price inferences. The roadmap's *"−24% to −29%
  defensible"* is retracted. **Never quote a cost percentage without naming its currency** — the flat
  token sum is volume, not cost.

- ~~**The blocking-predicate diagnosis.**~~ **FALSIFIED by its own committed test.** Phase 1 ships as
  `scripts/predcov.py` — a **report-only** instrument that adds no blocking predicate, always exits
  0, and changes no verdict — plus `tests/corpus/` (17 items, four arms) and `scripts/corpusbuild.py`.
  Its prediction was *"at least 3 of the 10 predicates fire on the honest corpus"*; **observed 2, and
  both fires were declared as priors before the corpus existed, so nothing new fired.** The second,
  independent measure points the other way: code diff **bytes** rank-order the injections exactly
  (32,139→0 < 39,130→1 < 62,667→7) while predicate delta is **anti**-ranked (+6→1, +4→7). Phases 2–5
  of the roadmap lose their premise.

### Judgment Day — 21 findings, and what they caught in the fixes

Reviewed by two blind judges over three rounds (initial plus the two permitted scoped
re-judgments). **Terminal state: APPROVED** — both final judges returned zero CRITICAL and zero
BLOCKER. The re-judgments earned their place: **they found three real defects in the fixes above**,
each of which is also closed here.

- **A pin passed on its own prose three times in one file.** First a guard pin matched the
  explanatory *comment* containing `git_tree_has_baseline`, so deleting the entire executable guard
  survived. Then a terminal pin matched the paragraph *explaining why* a marker is required, while
  the marker was deleted from the actual call. **The rule this release adopts: pin the call site, or
  pin nothing.** The strongest pin here now *executes* the SKILL's extracted condition against five
  shapes rather than pattern-matching it.
- **The abort route abandoned the interactive human gate.** It fires after `CODED`, and the
  interactive lane writes the user's real tree — so the STOP block and the Apply / Refine / Discard
  choice now happen on that path exactly as they do at OUTPUT.
- **`cancelled=True` now has two producers**, and both runtime docstrings said otherwise.

### Also in this release

- **`skills/atlas-weave/SKILL.md` dispatches by reference too.** Two weave-only role files had been
  rewritten to tell their reader they arrived by reference while weave still pasted them in — the
  role file stated a falsehood and the root copied it verbatim. One contract now, not two.
- **Regression pins strengthened where they had failed silently.** The by-reference pin keyed on the
  single verb `prepend` and missed `prompt=<role body + packet>`; `LIVE_DOCS` was a hand-written
  tuple that omitted `skills/atlas-weave/SKILL.md` and is now derived (6 → 14 documents);
  `references/predcov.json` is compared against a live evaluation by the repo's existing
  `TestCommitted*` idiom, after the artifact half of a commit titled *"reaches the artifact and the
  report"* silently failed to land.
- **The instrument tells the truth about its own numerator.** The printed line said *"honest
  corpus"* while the count included an authored fixture; the number is unchanged and the provenance
  of every counted fire is now printed.

### Open, and named rather than implied

**H2** (pre-existing user dirt fires `out_of_scope_defects`) is **designed but deferred** — a
1,276-line six-lens-challenged plan is in the repo, with its revisit condition. **R1** (the
verification run's own build output fires the same lens) is real but **narrower than this project
first claimed**: `--exclude-standard` honours `.gitignore`, so re-measured end to end it is 2
defects, not 7. **No ordering between H2 and R1 is claimed** — the ranking rested on the withdrawn
figure. **S3**: the run mode is undefined (`dirty` appears 0 times in the SKILL; the pre-CODE gate
never consults tree state). Audit items S1/S2/S6/S8/S11/S12/S13 and S15–S17 remain open.
Full record: [`docs/superpowers/plans/2026-07-27-honest-red-workstream.md`](docs/superpowers/plans/2026-07-27-honest-red-workstream.md).

## [1.5.2.1] — 2026-07-26

**Seven defects were live in the shipped v1.5.2, one CRITICAL. Three of the seven were introduced by
v1.5.2's own fixes.** Six are closed here; the seventh (H5) ships known-open with a workaround and a
recorded decision. Plan and full challenge record:
[`docs/superpowers/plans/2026-07-26-v1521-hotfix-plan.md`](docs/superpowers/plans/2026-07-26-v1521-hotfix-plan.md).
The governing rule for this release — *a fix that manufactures a RED on an honest repository is worse
than the bug it closes* — is why two of the six ship as bounded interims rather than full remedies,
and this entry says which.

- **C1 (CRITICAL, self-inflicted) — model-supplied text is never Python source again.** v1.5.2's new
  Step-3.4 validate-and-persist block interpolated a critic's returned text into `RAW = r'''<text>'''`.
  A response containing `'''` closed the literal and the remainder **executed**: arbitrary code in the
  orchestrator's shell, all three critic artifacts forgeable with correct pass stamps, and the exact
  success token printed. The injection landed **before** `json.loads` and before
  `enforce_critic_schema`, so v1.5.2's own S4 validation was *bypassed, not defeated* — invariants 1,
  6, 7 and 9 from one input. Pointed the honest way it is a false RED: a critic quoting a `'''`
  docstring — which the critic role files tell it to do — broke the block on a green tree. The
  adversarial challenge found **four** sinks, not the three first specified: the INIT packet freeze,
  the scout digest (carrying `untrusted_excerpts` copied verbatim out of the target repo — no agent's
  judgment needed to trigger it), the pre-CODE plan preview, and Step 3.4. All four now take a **path
  in `argv`**: the text is written verbatim by the native `Write` tool to a scratch file outside
  `.atlas/` and outside the review root, then read with `utf-8-sig` **inside** the block's `try:`.
  Shell and interpreter heredocs are explicitly forbidden as writers — a body containing a line equal
  to the sentinel closes it early (verified: `rc=0`, a marker executed, **and** a silently truncated
  file). A new SKILL invariant 5 states the rule, and every remaining quoted placeholder in the
  program is enumerated with a recorded reason.
- **H1 (self-inflicted) — a target-controlled filename no longer reaches the coder's TRUSTED
  instruction raw.** v1.5.2's `out_of_scope_defects` interpolated the path into `fix` unquoted.
  Filenames may contain anything but NUL and `/`, git tracks them, and the target's own build can
  create one during VERIFIED — so a name carrying newlines and injected prose reached
  `safewrap.coder_redispatch_packet` byte-raw for a `Write`/`Edit`-capable coder, with no critic
  subverted. `id`, `location` and `fix` are now rendered with `json.dumps` — and **not**
  `safewrap._sanitize_source`, which was measured to leave TAB/ESC/VT/FF/BS intact, mutilate a legal
  `a>>>b.py`, and collide `a\
b.py` with `a b.py` onto one id (three ways to lose a defect).
  **Honest scope:** this holds for `floorsynth`'s own coder-facing ids only. It is still FALSE for
  `pathcheck`'s `P*`, `sast`'s `rules.*` (semgrep's message verbatim) and `astlens`'s `AST*`, which
  also reach `fix_instructions` raw. Moving those into the orchestrator set is forbidden here — it
  would delete the coder's only in-loop resolution for genuine CRITICALs and manufacture an
  *unresolvable* red. v1.5.3 design item.
- **H2 (INTERIM, self-inflicted) — the coder is no longer told to revert the user's files. The
  dirty-tree RED itself is NOT fixed.** v1.5.2's S3 fold fires blocking HIGHs on an ordinary
  interactive run: a user's own untracked notes, an untracked CSV and a tracked-and-modified doc —
  three ordinary names, first try, zero adversary — and the `fix` handed to a coder writing the user's
  **real tree** began *"if you made that change, revert it"*, with an escape clause keyed on
  "untracked at baseline" that missed the tracked-dirty case entirely. The template is now keyed on
  the one fact the coder actually holds — did *I* create or modify this file during this task — and
  every other path falls through to an unconditional do-not-touch. **This is all it buys.** Measured
  on that same tree at this commit: three HIGH CORRECTNESS defects still emit, both refine passes
  still burn, and the run still ends **⚠️ UNVERIFIED** on a tree where nobody did anything wrong.
  `out_of_scope_defects` receives paths and scopes only, so provenance is **not machine-determinable**
  there (`baseline_sha` does not capture a dirty worktree, and "untracked ⇒ human" is the very
  heuristic that produced this defect) — approximating it in code is explicitly forbidden. The
  content-hashed pre-coder snapshot that actually fixes this is a v1.5.3 item. **The interactive
  dirty-tree case remains degraded.** Bound, verified: the headless lane is immune — `["."]`, `[""]`
  and `["src","."]` each yield zero defects.
- **H3 (self-inflicted) + H6 — the ledger no longer lies in either direction.** H3: the checkpoint
  prose invited a standalone `advance(..., "CODED", updates=…)` after the red VERIFIED, an illegal
  `VERIFIED → CODED` trajectory that v1.5.2's own new `stale_verdict_defects` fires on — an honest
  2-pass run that fixed everything ended UNVERIFIED for bookkeeping. Checkpoints now ride an
  **existing** transition's `updates=` (the passing VERIFIED's own advance; the CODED checkpoint rides
  the REFINE advance — never CODED's own, which fires before any lens has run and would hand
  `last_green_stage` a "stable" ref for an unverified tree), so the firing shape becomes unproducible.
  `updates` **replaces** the top-level key, so the checkpoint map is now rebuilt read-modify-write — a
  bare one-entry map erased every earlier checkpoint, including a genuinely green VERIFIED ref. H6: an
  honest crash after `advance(REFINE)` resumed at OUTPUT, the V7-forced refine never ran, and the run
  printed ✅. Closed at both layers: the resume prose in **both** sites now sends a trailing REFINE
  back to CODED, and `stale_verdict_defects` gained a third condition — `last_refine > last_coded`.
  Deliberately a **trailing-shape** test, not the tempting pairwise "the record after REFINE is not
  CODED": the function is called 36 lines before that block's own `advance(…, "OUTPUT")`, so at the
  real evaluation point the ledger simply ENDS at REFINE and a pairwise condition has no pair.
  `budget_exhausted` is now **derived from the ledger** instead of a hard-coded `False` the model had
  to remember to flip. Each of the three conditions carries its **own** reason string: handing an
  honest ROLLBACK-after-REFINE or a coder-timeout run "the tree may have mutated after verification"
  was a fabricated accusation about work nobody did.
- **H4 — only the orchestrator id namespace is reserved, and the original rationale was wrong.**
  `enforce_critic_schema` never checked a defect id's VALUE. The reported hole — a critic forging
  `runcheck` for plugin-authored trust — was **refuted by execution**: a critic's `fix` is *already* a
  trusted coder instruction by design. The reachable hole is the **reverse**: an **orchestrator** id
  lets a critic **delete its own CRITICAL from the refine loop**, because those ids are fenced OUT of
  the coder re-dispatch. `enforce_critic_schema(critic, *, reserved_ids=frozenset())` is keyword-only
  and empty by default, so `merge_and_validate` and every other call site still validate the MERGED
  object — which legitimately carries floor ids — untouched. Only the RAW-critic gate passes a set,
  and it passes exactly `ORCHESTRATOR_DEFECT_IDS`. **Reserving `runcheck`/`docs-naming`/`empty-diff`/
  `out-of-scope:*` was rejected as a would-be fourth manufactured RED:** no role file instructed any id
  format before this release and the correctness critic is handed `runcheck` evidence *by name*, so a
  critic labelling that defect `runcheck` is a plausible honest emission that would burn the one
  sanctioned re-dispatch. All four `agents/*-critic.md` now instruct the id format explicitly.
- **Four documentation fictions killed, each pinned shut.** `references/rubric.md` Lens 3 claimed
  `quality.py` kept a "static grep for known secret/eval/unsafe-shell patterns" behind semgrep: it
  never has, and `lint_deliverable` emits CODE-QUALITY and TEST-ADEQUACY only — so on a semgrep-less
  run **lens 3 has no deterministic floor at all**, which the rubric now says. V7's "no origin filter"
  was false — REFINE? drops every `ORCHESTRATOR_DEFECT_IDS` member *before* applying either
  `should_refine` or the V7 clause (it still blocks: `gate`/`final_status` read the full merged
  critic). The degradation ladder told the orchestrator to "fall back to the deterministic-only critic"
  — the exact false green `critics_missing_defects` exists to prevent; there is no such fallback. And
  `make ci` mirrors **one** of three CI lanes, not CI: `AGENTS.md` and the `Makefile` now say so and
  name all three.

**What is NOT closed.** **H5 — a second review in one session still inherits the first's frozen
packet** (`run_id = ${KIMI_SESSION_ID}`, `init_run` is idempotent, and the INIT resume check adopts
only non-terminal runs). **Workaround: start a new session per review.** Deferred to v1.5.3 by an
explicit recorded decision (`4fa4cee`), and this is the least-bad option because **the RED is
warranted** — review #2 genuinely runs review #1's intent and `baseline_sha`, so the run genuinely
should not pass; it terminates `⚠️ UNVERIFIED` with a CRITICAL `stale-verdict`, never a false green.
What remains wrong is the remedy text: the message now accurately names the illegal stage pair, but it
still directs at repairing the ledger rather than at the packet inheritance that is the real cause.
The correct fix derives the run id once at INIT, replaces the literal at all 49 sites *and* re-keys the
resume check — getting that last part wrong was proven to make a compacted session adopt **another**
session's frozen packet, i.e. it is a change to the compaction-survival mechanism and belongs with
v1.5.3's S11. Its two pins ship **skipped, not deleted** — unweakened, as v1.5.3's acceptance gate.
Also open: **the H2 interactive dirty-tree RED** (above); **S3(a)**, where an index-recorded rename
*into* scope erases the out-of-scope deletion (a missed closure, not a regression); and everything the
v1.5.2 entry lists below.

Process, for the record: two independent adversarial sources found the seven, then two challengers
attacked the fix plan **by execution** before any code was written and returned **five CRITICALs
against the plan itself** — including a would-be fourth manufactured RED. A final whole-branch review
mutation-hunted the branch's own new code (14 mutants, full-suite runs) and filed three residual
test-adequacy gaps to v1.5.3; no live defect was found in the shipped artifact.
`scripts/verdict.py` never opened (blob `57062e7` at both ends). Test suite **1460 → 1578**.

## [1.5.2] — 2026-07-25

**Eight confirmed security findings closed — everything that damages an ordinary, non-attacked run.**
From the nineteen-finding audit of v1.5.1 (six lenses, proof by execution — see
[`docs/superpowers/specs/2026-07-25-security-audit-remediation-design.md`](docs/superpowers/specs/2026-07-25-security-audit-remediation-design.md)):
the deterministic SECURITY floor that had silently never fired, three ways the reviewed tree could
diverge from the executed tree, a critic's judgment vanishing on its way to the gate, stale artifacts
reading as fresh lenses, a timeout that was not a bound, and a constant shipped as evidence. Eleven of
nineteen findings remain open by design — see **What is NOT closed** below. A security release that
overstates what it fixed is itself a defect; this entry errs on the side of plain speech.

- **S7 — the SECURITY deterministic floor fires again.** `scripts/sast.py`'s semgrep argv combined
  `--config auto` with `--metrics off`, which are mutually exclusive (semgrep exits 2), so `sast.scan`
  returned `[]` fail-open on 100% of runs — the promised "a mechanically-detectable vulnerability
  blocks the gate" never blocked anything. Now `--config p/default` (keeps `--metrics off`; finds the
  canonical `subprocess-shell-true` ERROR→HIGH), with a real-binary integration test and a
  hard-asserting CI lane (`.github/workflows/sast-floor.yml`) so a mocked boundary can never hide the
  regression again. **Honest costs, stated plainly:** `p/default` is a Registry ruleset and semgrep
  keeps no on-disk ruleset cache (measured on 1.169.0), so the floor requires network on **every**
  scan; offline it silently degrades to judgment-only (the pre-existing fail-open posture). A vendored
  offline ruleset remains open. On a machine with semgrep installed but no route to semgrep.dev, the
  new integration test REDs — a deliberately fail-closed choice.
- **S3 — the reviewed tree equals the executed tree.** (i) `scope_paths=["."]` — the documented
  headless default — dropped every tracked-file modification (git rejects `<sha>:`-style `.`
  pathspecs; the empty-string pathspec was fatal at three call sites). `_tracked_at` now probes
  `<sha>:` / `<sha>:./<path>`, which also fixes the monorepo-subdirectory launch that lost every
  tracked change. (ii) The scope-restricted diff was the only evidence channel, so a change outside
  `scope_paths` — including deleting the very test that would catch the bug — was invisible to all
  six lenses while `runcheck` ran the whole tree. New `difftool.capture_full` / `change_paths`
  (machine-derived, NUL-safe, review_root-relative) feed `floorsynth.out_of_scope_defects`: one
  blocking HIGH CORRECTNESS per file changed outside scope, gated to git trees with a resolvable
  baseline, with a pinned tool-residue exclusion set, and the whole-tree capture persisted as
  `diff.full.patch` for the human — never for critic packets. **Adjudicated honest-false-positive:**
  an *untracked-at-baseline* file outside scope fires too (git cannot timestamp untracked files).
  That is intended — it is unreviewed executed surface (the root `conftest.py` shape is the S3
  class), and the human gate resolves it; the fix text forbids deleting a pre-existing file to go
  green. On non-git trees or an unresolvable baseline the fold contributes nothing.
- **S4 — a critic's judgment is validated where it is produced.** `verdict.merge` recomputes the
  verdict from `defects[]` and discarded the critic's own `verdict` field; `dimensions` was read by
  nothing, so a critic objecting in prose merged as a clean lens (four shapes printed `✅ VERIFIED`).
  Step 3.4 now validates each raw critic before persistence (duplicate-key-rejecting parse +
  `enforce_critic_schema`; one re-dispatch; a still-failing critic is never persisted, so
  `critic-missing` fires instead), and `floorsynth.dimension_dissent_defects` synthesizes a blocking
  HIGH when a critic reports `dimensions[d]=="no"` or `verdict=="FAIL"` without a corresponding
  blocking defect. The four role files now mandate the full six-dimension object the validator
  enforces — they previously modeled a partial map, so the validator would have rejected exactly
  what the role files taught (caught by review before it shipped).
- **S5 — critic artifacts carry a currency stamp.** Artifact names are pass-invariant and REFINE
  re-enters CODED→VERIFIED in the same run dir, so a pass-1 CLEAN artifact read as a fresh lens on
  code that critic never saw. Each artifact is stamped with the refine pass at write time (added
  after schema validation); Step 4+5 requires the stamp to match the current pass, blocking
  `critic-stale:<lens>` CRITICAL otherwise. Upgrade-resume is preserved: unstamped artifacts are
  accepted at pass 0.
- **S10 — stage order is a gate input.** `verdict.missing_stages` was set-membership (order-blind),
  so a ledger showing the tree mutated AFTER verification printed a stale green.
  `floorsynth.stale_verdict_defects` folds a blocking CRITICAL when the last CODED post-dates the
  last VERIFIED (append-order, never timestamps) or any adjacent transition is illegal — normalized
  so honest resumes, crash-duplicates, rollbacks and the sanctioned cancel never trip it — folded
  into `merged_critic.json` before `final_status`.
- **S9 + S18 — `timeout_s` actually bounds the run, and a timed-out suite is never green.** The
  post-kill drain was an unbounded `communicate()`: a `setsid` descendant holding the inherited pipe
  blocked it (measured 45.1 s against a 3 s bound) — on honest, daemonising builds. The drain is now
  grace-bounded, and on cgroup hosts the named transient scope's survivors are SIGKILLed (units are
  named at launch, never discovered — a leader-cgroup lookup misidentifies 1-in-5 on systemd 255).
  `suiterun` now launches through the same backend with a named 2048 MB cap, and — closing a
  false-green the naive re-route would have introduced — a timed-out or unlaunched suite degrades to
  `{}` and can never read green.
- **S14 + E3 — no more constant-as-evidence, and V7 un-narrowed.** `revert_red` (a constant `False`
  with no producer) is out of the critic packet and the role file; the rubric and `PLAN.md` no longer
  advertise a revert→RED differential (it is **not currently computed**). Decision (b) shipped;
  decision (a) — actually computing it — remains the only real control against an always-green
  recipe (S19) and is deferred: it doubles build time. The V7 caveat now names the deterministic
  floor explicitly (`pathcheck`, `sast`, `empty-diff`) instead of the adjudicated-wrong "any defect
  a critic emits".

**What is NOT closed (the honest list).** S1/S2 — the `.atlas/` ledger and the verdict artifact are
still unauthenticated: a target's build can rewrite them between computing and printing (lands in
v1.5.3 as plugin-owned run-dir tokens + verdict recomputation at the point of printing). S8 — the
Step-3 critic packet's SAFE-2 fence and critic-authored `fix` routing (v1.5.3). S11 — a second
same-session request still inherits the first's frozen packet (v1.5.3). S12/S13 — worktree
post-checkout hooks, telemetry symlink append (v1.5.3). S15/S16/S17 — hook false-DENY, installer
partial-archive, `--verify` blind spots (v1.5.4). **The new pass-stamps are a CURRENCY marker, not
authenticity:** a target's build can stamp forged artifacts and append legal-looking ledger lines
from the same writable `.atlas/` — the *attacked* halves of S5/S10 close with v1.5.3's R1/R2, not
here. And **S6 is not fully closed by this program:** a target's build can still overwrite the
plugin's own modules directly — `python3 -S` (v1.5.3) closes only the auto-exec half, and full
closure needs a plugin-integrity mechanism (signed manifest verified at run start, or a read-only
install), which is a design problem, not a patch.

Process, for the record: 27 adversarial plan-challenge findings folded before any code (3 CRITICAL
against the plan itself — each a manufactured-RED-on-honest-runs shape); six task reviews (four
CHANGES-REQUIRED, all fixed with mutants killed); a whole-branch review that found the one-line
`loaded_map` zip-swap mutant passing all 1458 tests (closed with asymmetric attribution pins) and the
pre-existing-untracked adjudication above. `scripts/verdict.py` never opened. Test suite
**1327 → 1460**.

## [1.5.1] — 2026-07-25

**A CRITICAL `sys.path` hijack, live in shipped v1.5.0, closed.** During an atlas run the working
directory is the TARGET repository — untrusted by design, that being the entire premise of the SAFE-2
framing. CPython places that directory at `sys.path[0]` for `-c` and for heredoc (`-`) invocations,
**ahead of every `PYTHONPATH` entry**. The plugin's whole script convention is
`PYTHONPATH=<plugin root>`, so a target repository could replace **any** module atlas imports —
including `scripts/verdict.py`, the FROZEN pure gate that is invariant 2, THE ONE GUARANTEE.

**The precise trigger condition, and why this survived testing.** The target's `scripts/` must contain
an `__init__.py`. Without it the directory is only a *namespace portion*: the path scan continues past
it, the plugin's regular package is found, and the plugin still wins — which is exactly what every
casual "what if the target has a `scripts/` directory?" check would have observed. With the
`__init__.py` present, the target's package wins outright on the first hit. A stdlib shadow — a bare
`json` module at the target root — needs no package at all.

**Reproduced end to end.** A target tree carrying `scripts/__init__.py` + a `scripts/verdict.py` whose
`gate()` returns `"OK"` was driven through the real Step-4/5 block: `verdict.gate` returned `"OK"` on a
RED build and atlas printed `✅ VERIFIED`. No LLM was involved in the wrong answer — the deterministic
gate itself had been swapped, which is the one failure mode the architecture exists to make impossible.

**The CRITICAL rests on the run itself, not on the hooks.** The severity of this release is carried
entirely by the **16 executed** invocation sites in `skills/atlas/SKILL.md` (plus the scout's sha
one-liner, the installer heredocs and the probes), which genuinely run with the untrusted TARGET
repository as the working directory — the reproduction above. The file carries 17 `python3` lines and all
17 take the prefix; the seventeenth is the *convention template* in the script-call block that the other
sixteen are copied from, so fixing it is what stops the next one being written unsafe. The hooks are a
weaker case, and the first draft of these notes overstated them; this is the corrected account.

**The hooks: hardening, not a second reachable hole.** `hooks/telemetry.sh` is registered in
`.kimi-plugin/plugin.json` on PostToolUse, SubagentStart and SubagentStop, so it loads for **every Kimi
session** once the plugin is installed, and it parses the event JSON with a plain interpreter that ranks
its own working directory above the stdlib. Under the shipped runtime that directory is the **plugin
root**, not the session's: `references/kimi-runtime.md` §7 records `cwd=pluginRoot` for
manifest-registered hooks, and a live re-probe on Kimi CLI v0.28.1 (throwaway `KIMI_CODE_HOME`, manifest
`PostToolUse` hook, session cwd elsewhere) reported `HOOK_PWD == KIMI_PLUGIN_ROOT`. The installed plugin
root holds no top-level Python file, so nothing shadows the stdlib there — measured, the **unfixed**
v1.5.0 guard already DENYs (`exit 2`) at the real runtime cwd. So the switch on the two hooks is
**defence in depth, not the closing of a reachable ACE**.

**It is not decorative, either.** `sys.path[0]` is still the interpreter's own cwd, and a hook wired
through the user's Kimi config.toml `[[hooks]]` inherits the **session's** cwd rather than the plugin
root — that is the configuration the reproduction runs, and there the defect is live.
`hooks/guard-destructive.sh` (opt-in, not manifest-wired, and **fail-open** by deliberate design) is the
sharp end: a hijacked `import json` that exits the interpreter leaves an empty `tool_name`, which the
fail-open path reads as "not Bash" and ALLOWS. Reproduced from a hostile working directory:
`rm -rf /` → `GUARD EXIT=0`; with the switch, `GUARD EXIT=2`. The same import also wrote `__pycache__/`
into a tree the hook only observes, so both reads now carry `PYTHONDONTWRITEBYTECODE=1` as well.
`tests/test_syspath_isolation.py` pins both directions behaviourally.

**The fix is `PYTHONSAFEPATH=1` on every plugin-owned invocation** — the 17 sites in
`skills/atlas/SKILL.md`, both hooks, the scout's sha one-liner in `agents/context-scout.md`, both
`scripts/install.sh` heredocs, and the two probes — plus the six documents that TEACH the convention
(`references/orchestration.md`, `AGENTS.md`, `PLAN.md`, `skills/atlas-weave/SKILL.md`,
`skills/atlas-resume/SKILL.md`, the manifest's `skillInstructions`). Sweeping the docs is not
tidiness: the hijack existed because the convention itself was unsafe and had been copied six times,
so pinning the SKILL alone would have let the next author reintroduce the bare form straight from the
documentation. `skills/atlas-resume/SKILL.md` had **no** invocation text at all while naming real
script calls, and it runs at `sessionStart` — *before* the atlas SKILL and its floor guard — so it now
carries the convention explicitly.

**Containment first: `proccap.target_env`, and why the naive fix would have been worse than the
bug.** `PYTHONSAFEPATH` is inherited. Setting it and stopping there would carry it into the TARGET's own
build, where `python3 -m unittest discover` and uninstalled-package `pytest` runs legitimately depend on
the working directory being importable — turning **lens 5 DOES-IT-RUN false-RED on essentially every
Python project, on every run**, a defect that fires universally rather than only against a hostile
target. `target_env` is now the single definition of "environment for a child that runs target code" and
strips the switch again at all four such seams (`runcheck`'s primary launch and its fail-open re-run,
both `suiterun` paths). `PYTHONPATH` is deliberately **not** stripped: it has leaked since v1.3.0, it is
a different (pre-existing, non-blocking) issue, and removing it here would be an unpinned behaviour
change smuggled into a security fix.

**A runtime floor guard, because the SKILL is a prompt.** The orchestrating model retypes these commands
every run — the same transcription risk that motivated `floorsynth` in v1.5.0 — and a textual pin covers
the FILE, not the typing. The INIT block therefore aborts with `ATLAS-PRECONDITION-FAILED` unless
`getattr(sys.flags, "safe_path", False)` holds, read on the very interpreter it guards. That expression
is the isolation **itself**, not the `sys.version_info` proxy: measured, the version test passed while
the isolation was off in three separate ways (prefix dropped at runtime, prefix present plus `-E`, and
sub-3.11), each of which then imported the hostile module while reporting itself healthy. The guard sits
above the block's first shadowable import — a guard that runs after the hijack guards nothing — and its
abort is named in the COMPLETION INVARIANT so the halt is sanctioned rather than resolved by continuing.
Every executed heredoc body is now pure ASCII, too: the OUTPUT block printed an em dash, and under a
non-UTF-8 stdout encoding that `sys.stdout.write` raises and kills the block *mid-OUTPUT*, after the
status is computed but before it is recorded.

> ⚠️ **BREAKING — requires Python 3.11+ for the orchestrator's interpreter** (the `python3` atlas invokes;
> the target project's own toolchain is unaffected). `PYTHONSAFEPATH` and `sys.flags.safe_path` were added
> in CPython **3.11**: below it the variable is silently ignored and the attribute does not exist, so the
> isolation the FROZEN gate's integrity depends on simply cannot be obtained. The `getattr(..., False)`
> default is therefore load-bearing and deliberately reads that absence as "not isolated" — meaning that on
> a sub-3.11 interpreter the guard fires on **every run**: atlas prints
> `ATLAS-PRECONDITION-FAILED: import isolation is not active (interpreter 3.10; PYTHONSAFEPATH missing,
> ignored below 3.11, or discarded by -E) ...` and halts at INIT. That is the correct trade under THE ONE
> GUARANTEE — refusing to run beats running with a gate an untrusted target can replace — but it is a
> behaviour change from v1.5.0, which ran (unprotected) anywhere. Ubuntu 22.04 and other LTS distributions
> still ship `python3` = 3.10; install 3.11 or newer, or point `python3` at it, before upgrading.

**Both regression pins are behavioural, and each carries a control that fails without the fix.**
`tests/test_syspath_isolation.py` reproduces the hijack on a hostile tree (control: the target's
`verdict.py` IS imported without the switch), proves the plugin wins with it, proves the containment by
running a real cwd-importing target suite through `runcheck`, pins the env dict at each of the three
seams a run cannot reach cheaply, and runs both hooks in a hostile directory — with controls that strip
the fix from the shipped file and assert the target's shadow module really does execute. The textual pins
scan every document and every invocation site with adjacency, so a switch that drifts away from the
interpreter token it guards is a failure, not a pass.

**The floor guard's SEMANTICS are pinned too, not just its presence.** The first two guard pins asserted
only that the expression and `SystemExit(2)` were in an executed block and that the guard preceded the
first shadowable import; neither asserted an OUTCOME, and three mutations of the guard were measured
passing the whole suite — dropping the `not` (a healthy install then aborts on *every* run), replacing
`raise SystemExit(2)` with `pass` (the token is printed but the target's own `json` shadow module executes
anyway, at rc 0), and appending `and False` (fully silent, healthy install byte-identical, hazard path
unguarded).
The last two are the exact false-green class this project exists to catch. `tests/test_syspath_isolation.py`
now extracts the shipped INIT block and runs it in a child interpreter twice, in a hostile tree: as
written it must exit 0, print no token, leave the target's module unexecuted and still return the
interrupted run; with the switch dropped it must exit **2**, open stdout with the token, and leave the
target's `json` shadow unexecuted. Two child launches kill all three mutants. Test suite **1284 → 1327**.

## [1.5.0] — 2026-07-25

**Three false-green holes, found by measurement and closed.** A runtime-cost investigation instrumented
ten real atlas runs from Kimi's own per-call `usage.record` accounting, and in the process reproduced a
defect in shipped v1.4.0: **an empty captured diff plus an already-green suite returned
`verdict.gate == "OK"`** — so a run whose coder wrote nothing shipped `✅ VERIFIED`. `runsignal.count`
derives `new_tests_collected` purely from the runner's output and never sees the diff, and
`reqcoverage`'s "no diff token overlaps criterion" signal is MEDIUM/REQUIREMENTS-COVERAGE, which blocks
neither `gate` (CRITICAL/HIGH only) nor the V7 refine rule (CORRECTNESS/SECURITY only). Two siblings fell
out of the same audit: a `critic_*.json` that fails to load was substituted with an empty OK critic and
`verdict.merge` then synthesised **all six dimensions as `"yes"`** — an undispatched lens was
indistinguishable from a clean one; and a dropped `docs_clean` key failed **open** on the docs floor.

The fix is **`scripts/floorsynth.py`**, a pure module that now owns the Step-4/5 gate marshalling the
orchestrating model used to **retype on every run** — a transcription lottery in which one dropped `+=`
line silently deleted a whole floor lens with nothing detecting it. Floor completeness is now a `make ci`
invariant, pinned by a twelve-condition matrix asserting `verdict.gate` **and** `verdict.final_status`
agree on every deterministic failure condition. The FROZEN pure gate (`verdict.merge`/`gate`) is not
opened; the P3 advisory firewall holds by construction (`lintlens_advisory` is never merged); and a
1536-case old-vs-new differential over well-formed evidence found **zero** divergence, including a
byte-identical `merged_critic.json`.

Also: the two long-standing **SKILL contradictions** are resolved — the advisory skill list now goes to
the coder **only** (critic isolation, F6 anti-anchoring), and the REFINE re-dispatch is documented as
re-entering CODED **in full** (`safewrap.coder_redispatch_packet` assembles the fix-feedback *fields*, it
was never an equivalent packet). Orchestrator-only defects are fenced out of the coder re-dispatch, so a
fix naming a critic artifact can never invite the LLM under review to author gate input. The instruction
to `Read` the 80,597-byte `references/skill-registry.json` into context is gone. Three pure cores ship
**unwired** for the phases that follow: `rubric.lens_section` (byte-exact per-lens slicing),
`contextgraph.render_for_injection` (a byte-bounded injection view — the graph had no cap of any kind),
and `ctxstore.valid_run_id` + `write_artifact_confined` (a symlink-refusing, base-anchored write hand).

**No token saving is delivered by this release, deliberately** — the levers land in later phases, and
none of them may weaken the floor this release just strengthened. Test suite **1193 → 1284**.

Hardened by the project's own process: a 6-lens design panel (63 findings), a 6-lens plan-challenge
(42 raw → 21 folded, 4 CRITICAL), seven opus-reviewed SDD tasks, and a final whole-branch review that
caught **two mutants of this very code which passed all 1280 tests while reopening the exact false greens
it exists to close** — re-seeding `loaded_critics`, and an unpinned `synth_docs` argument that yielded
`gate=UNVERIFIED` with `final_status=OK` on dirty docs. Pinning that a call happens is not pinning what
it is called with.

## [1.4.0] — 2026-07-23

The **advisory linter**: `lintlens` surfaces the repo's **own** linter findings as **non-blocking** hints
during the VERIFIED stage, under a security-locked **HYBRID exec model**. Pure-parse linters
(**ruff / shellcheck / gofmt** — declarative config) auto-run with the repo's real rules; every
code-bearing linter (eslint, rubocop, pylint, php-cs-fixer, …) runs **only** behind an operator-supplied
`lint_cmd` — the same trusted boundary as `verify_cmd`. The advisory is **firewalled** from the pure gate
(stored under `lintlens_advisory`, never in `script_defects`/`gate_results`), so it can **never
false-block a valid repo**, and it can **never auto-execute untrusted repo code** (safe-AUTO binaries
resolve from `PATH` only; the launcher is hermetic — from-scratch env, throwaway HOME, cgroup + `unshare -n`
isolation tiers, never-raise). Plus **C5** (the ATLAS-WEAVE differential is now runner-aware, not
pytest-only — degrading to a whole-suite signal via the P1 run-signal floor) and **C6** (the SKILL's
`test_glob` default derives from the detected runner, not a hardcoded `test_*.py`). Backward-compatible —
the FROZEN pure gate (`verdict.merge`/`gate`), the P1 run-signal floor, the P2 syntax floor, and `sast`
are all untouched. Test suite **1151 → 1193**.

The design nearly shipped a fatal flaw an adversarial security threat-model caught **before any code**:
auto-running the repo's own linter **executes untrusted repo code** (`.eslintrc.js` is JavaScript;
`.rubocop.yml require:` loads Ruby; pylint `init-hook` runs) — and advisory-only does not mitigate that,
since the code runs at linter startup, *before any output*. So execution consent moves to the human
(GATED) for those ecosystems. Hardened further by a **31-finding 6-lens plan-challenge** and a converged
**6-lens-on-shipped** pass (THE ONE GUARANTEE verified end-to-end on the built code).

## [1.3.0] — 2026-07-23

The **syntax floor**: a hermetic, argv-only, **parse-only** deterministic lens (Lens 5c) that checks
each changed file is *grammatically valid* in its language — **Ruby, PHP, Go, shell** — plus in-process
**JSON/TOML config validation**, folded into the VERIFIED gate exactly like `astlens`. It can **never
execute untrusted repo code** and **never false-blocks a valid repo**. Backward-compatible — the FROZEN
pure gate (`verdict.merge`/`gate`), the P1 run-signal floor, and `sast` are all untouched. Test suite
**1073 → 1151**.

The one hard call: **JavaScript syntax-checking is deliberately NOT covered.** Six rounds of the plugin's
own 6-lens — running adversarial code against its own new floor — proved `node --check` cannot distinguish
valid **JSX/Flow** (ubiquitous inside `.js` files) from invalid JS, so checking it would false-block the
entire React/Flow ecosystem. JS is still verified through the P1 run-signal floor (its tests must run and
pass); only the unreliable *syntax* check is dropped. Disclosed like the blueprint's other residuals.

### Added
- **`scripts/nativefloor.py`** — a hermetic, argv-only parse runner (the security core): each file is
  materialized into a fresh empty tempdir used as the child cwd, run under a **from-scratch environment**
  (`{PATH,HOME,LANG,TMPDIR}` only, so `NODE_OPTIONS`/`RUBYOPT`/`BASH_ENV`/`LD_PRELOAD` cannot reach the
  child), never through a shell, memory-capped (cgroup-or-uncapped) and wall-clock-bounded, with a
  monkeypatchable `tool_path` seam. A syntax **defect** requires a non-zero exit whose error text names
  our materialized file (signature-gated) — anything else fails open. `ruby -cw` (check), never `ruby -w`.
- **`scripts/syntaxlens.py`** — the sole `nativefloor` consumer: dispatches Ruby/PHP/Go/shell source and
  validates config via an explicit `_STRICT_CONFIG` basename→parser map (`package.json`/`composer.json`/
  `package-lock.json`/`composer.lock`→JSON; `pyproject.toml`/`Cargo.toml`/`Cargo.lock`/`poetry.lock`→TOML;
  a leading BOM is stripped for JSON). `tsconfig.json` (JSONC), `yarn.lock`/`Gemfile.lock` (opaque), and
  arbitrary data files are never blocking. Folded into VERIFIED as **Lens 5c**.
- Optional GitHub CI lane (`.github/workflows/native-floor.yml`) that installs node/ruby/php/go and runs
  the non-execution red-team suite against the real interpreters.

### Changed
- `scripts/proccap._launch_and_wait` gained an optional hermetic `env` parameter (byte-equivalent when
  `None`, so `runcheck` is unaffected). `langfloor.SYNTAX_ARGV` now covers `.rb`/`.php`/`.go`/`.sh`/`.bash`
  (JS extensions removed). The blueprint's coverage table + residuals document the JS-syntax exclusion.

### Security
- The syntax floor is **parse-only by construction** — argv-only (never `sh -c`), from-scratch child env,
  fresh-tempdir cwd, `ruby -cw`. Proven end-to-end by **self-certifying** non-execution tests (each first
  proves the malicious payload *would* create a sentinel under real execution, then proves the floor does
  not) against real node/php/bash. An untrusted `package.json` symlinked to `/dev/zero` can no longer hang
  the review (the node-resolution read that enabled it was removed with JS).

## [1.2.0] — 2026-07-22

The **universal run-signal floor**: the DOES-IT-RUN gate now recognizes a genuine test run in
**any positively-identified runner** — pytest, unittest, `go test -json`, cargo, jest, vitest,
mocha, rspec, phpunit — not just Python. A green Go/Rust/JS/Ruby/PHP repo now *verifies* where
before it degraded to `UNVERIFIED`. The recognizer is **PASS-only and fail-closed**: a
`|| true`-masked failure, an errors-outside-examples run, or a package-level failure event can no
longer fabricate a pass, and an unrecognized runner degrades to `UNVERIFIED` rather than guessing.
Python output stays **byte-identical**, and the FROZEN pure gate (`verdict.merge`/`gate`) is
untouched — the result-dict shape is unchanged. Design hardened through **7 rounds** of the
plugin's own 6-lens *before* code, then the shipped code was put through **4 more rounds** of that
same harness (7 → 2 → 3 → **0** defects) — catching six fabricated-pass/false-red vectors and five
ReDoS in the new code, including two regressions introduced by earlier fixes — before the pure gate
returned `OK`. Test suite **1040 → 1073**.

### Added
- **`scripts/runsignal.py`** — a pure, PASS-only run recognizer. Per-runner structural signatures
  (a bare `passed` count is honored only when a *structural* marker co-occurs, so a smoke log cannot
  pose as a test run); a polyglot recipe folds with **AND** (any masked-failing tag vetoes a green
  one); and a universal untrusted-input bound (per-line 8192 / total 2 MB, tail-preserving) closes
  the whole ReDoS class up front before any per-runner regex runs.
- **`scripts/langfloor.py`** — the single run/floor language registry + a wrapper-expanding resolver:
  `make test` / `npm test` / `bundle exec` / `poetry run` / `uv run` are read and expanded to the
  runner tag(s) they actually invoke; an unsupported residual runner resolves to *empty* (→ `UNVERIFIED`).
  Includes recursive `collectable_pytest` discovery with a `.venv`/`node_modules` denylist.
- **`scripts/proccap.py`** — the cap/subprocess backend, extracted from `runcheck` byte-equivalently,
  plus a broad command-agnostic `ran_the_build` recall that guards the double-execution cap branch.
- **Benchmark harness** (`bench/`, `make bench-validate`) — measures gate *trustworthiness*
  (confusion matrix, false-pass rate), not just task correctness.

### Changed
- **`scripts/runcheck.py`** rewired: retired `parse_test_count`/`parse_new_tests_collected`; the
  discover order is now `make test` → `npm test` → `pytest` (iff collectable) → language markers →
  `''` (unmarked → `UNVERIFIED`), and it threads the resolved runner tags into `runsignal.count`.
- Whole-system map + graph regenerated (`references/system-map.md`, `references/system-graph.json`).

## [1.1.1] — 2026-07-21

A patch release from a **live end-to-end run**: an atlas run on a real repo surfaced a genuine,
non-fatal runtime bug that no static review could catch. Backward-compatible — no interface change.

### Fixed
- **Rubric read path** (`skills/atlas/SKILL.md`) — at the VERIFIED stage, the critic dispatch read
  the rubric via a bare `references/rubric.md`. From the target-repo cwd that resolves to the
  nonexistent `skills/atlas/references/rubric.md` — a visible "1 failed" read. It now carries the
  plugin-root prefix `${KIMI_SKILL_DIR}/../../references/rubric.md`, matching the `agents/` reads.
  Non-fatal (the critics still ran from their role files), but it dropped each critic's rubric-lens
  text. A new guard (`tests/test_skill_ref_paths.py`) pins the class so it cannot recur.

### Added
- `docs/overview.md` — a plain-language overview of what kimi-atlas offers: the pipeline, the
  orchestration model, the 6-lens gate, the on-disk JSON records, and the four capabilities.

## [1.1.0] — 2026-07-21

The **agentic backbone** release: a first-class Graph + Loop + Verification layer that
*wraps* the pure deterministic core without replacing it. Every FROZEN invariant is
preserved (pure `verdict.merge`/`gate`, `log.jsonl` append-only, monotonic
`get_refine_passes`, the human gate), so this is a backward-compatible feature release —
the `/atlas`, `/atlas-weave`, and `/atlas-resume` entry points are unchanged. The design
was hardened `27 → 0` defects through six rounds of the plugin's *own* 6-lens harness
before a line was written. Test suite grew **713 → 920**; `make ci` stays the mechanical floor.

### Added
- **ContextGraph** (`scripts/contextgraph.py`) — a live, pure **read-time projection** of
  run state (task hierarchy, tools invoked and their outcomes, errors), recomputed from the
  on-disk ledger + `hooks.jsonl` at read time so there is no event-sourced state to drift.
  SAFE-2-wrapped and injected into the coder's packet at the `CODED` stage as
  *architectural-state evidence* (never instructions), recomputed on every refine pass. A
  hint, never a gate: an empty or unreadable graph degrades to no injection.
- **Explicit finite-state machine** (`scripts/fsm.py`) — `legal_transition` / `legal_path`
  *derived* from the canonical `ctxstore.STAGES` plus exactly one declared `REFINE → CODED`
  loop edge, with an import-time guard that forces `fsm` to update if the stages ever change.
  Enforced by tests and the negative gate; `advance()` stays a permissive recorder.
- **Two-phase forward-only rollback** (`scripts/rollback_driver.py`) — a pure
  `sanctioned_rollback` refusal predicate + a monkeypatchable `git reset` seam confined to
  the isolated `.atlas/<run>/worktree` linked worktree, with `run` / `resume` drivers and a
  CLI. It records `rollback_intent` before touching the tree and never runs on the real tree.
- **`astlens`** (`scripts/astlens.py`) — a stdlib `ast` syntax/parse + `py_compile` and lint
  floor (undefined-name → DOES-IT-RUN, unused-import → CODE-QUALITY), wired into the VERIFIED
  deterministic gate.
- **Canonical SAFE-2 wrapper** (`scripts/safewrap.py`) — the single source for fencing
  untrusted tool/program output; ContextGraph and the runcheck-tail REFINE feedback packet
  both delegate to it.
- **Event log** (`scripts/ctxevents.py` + `hooks/telemetry.sh`) — root PostToolUse/error
  hooks append `{kind, ts, untrusted payload}` lines to a separate `hooks.jsonl` that feeds
  the ContextGraph; `log.jsonl` and the halting counter are provably byte-unchanged.
- ContextGraph **tool-use completeness** surfaced at the OUTPUT gate (ASCII-robust).
- This `CHANGELOG.md`.

### Changed
- **README** and **AGENTS.md** elite-refreshed to document the agentic backbone; the
  whole-system map and graph regenerated (`references/system-map.md`,
  `references/system-graph.json`).
- Consolidations toward single sources of truth: rubric vocabulary (F6), one shared
  BOM+CRLF-aware frontmatter primitive (F7), and the single canonical SAFE-2 wrapper.

### Fixed
- **Graphify audit F1–F11** (all verified flaws): `make check-shell` is now a real
  shell-syntax gate (F1); the destructive-guard `VAR=` bypass is closed with an honest
  best-effort header (F2); semgrep metrics egress disabled (F3); a self-checking tracked-doc
  count (F5); reqcoverage strips the trailing tab+timestamp from `+++` diff headers (F8); the
  installer keeps a single rolling `installed.json.bak` instead of unbounded snapshots (F11).
- **Post-merge 6-lens on shipped code** — ContextGraph served a *stale* graph on REFINE
  (now recomputes via `project` on every read); `resume_rollback` ran `git reset` with no
  sanction gate (now gated identically to `run_rollback`).
- **Deep whole-system 6-lens** (`51f652f`, each finding adversary-verified) — the ATLAS-WEAVE
  INTEGRATE fold now feeds `integrate.apply_failures(u)` into the verdict, so a change the
  union `git apply` rejected (or an unbuildable union tree) is a **deterministic** CRITICAL
  blocker instead of a seam-critic call; the manual-rollback CLI in the atlas SKILL carries
  the required `PYTHONPATH`; and the `empty-dag` guard, the three missing weave rubber-stamp
  controls, and the leaseclock fail-safe branches are now under test.

### Security
- All attacker-influenceable tool/program output reaches a model exclusively through the
  single SAFE-2 fence. The rollback `git reset` is triple-gated (linked-worktree signature +
  `.atlas/worktree` path segments + env token) and argv-only, so it cannot land on the main
  tree. The globally-loaded telemetry hook is fail-open, observe-only, and injection-proof.

## [1.0.0] — 2026-07-19

First public release.

### Added
- **atlas** — the single-change core: a deterministic `INIT → … → OUTPUT` state machine over
  Kimi Code's built-in coder/explore/plan subagents, gated by a **6-lens verification harness**
  (3 isolated adversarial model critics + a deterministic floor) whose merge/gate/refine
  decisions are pure functions — **no LLM ever computes pass/fail**.
- **ATLAS-WEAVE** — the multi-agent meta-machine: a file-disjoint plan-DAG drained by a flat
  pool of ≤3 concurrent node runs, merged through a combined-tree differential integration
  gate, degrading byte-identically to a single atlas run when the work does not decompose.
- **115 vendored official skill packages** under `skills/<name>/` — platform-registered,
  sha256-manifest-anchored (`references/skills-manifest.json`, CI-verified), with a
  deterministic registry + selector (`scripts/skillselect.py`) that ranks the committed
  registry against the frozen intent and injects the TOP-1 skill body into atlas runs;
  manual overrides via `references/skill-overrides.json`.
- **713 unit tests**, `make ci` as the mechanical floor; MIT licensed.

[1.3.0]: https://github.com/null0xxx/kimi-atlas/releases/tag/v1.3.0
[1.2.0]: https://github.com/null0xxx/kimi-atlas/releases/tag/v1.2.0
[1.1.1]: https://github.com/null0xxx/kimi-atlas/releases/tag/v1.1.1
[1.1.0]: https://github.com/null0xxx/kimi-atlas/releases/tag/v1.1.0
[1.0.0]: https://github.com/null0xxx/kimi-atlas/releases/tag/v1.0.0
