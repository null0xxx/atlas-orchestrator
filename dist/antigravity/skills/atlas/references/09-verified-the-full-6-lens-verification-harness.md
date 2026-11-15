### VERIFIED  — the full 6-lens verification harness
The 6 named lenses are scored here (rubric `${ATLAS_PLUGIN_ROOT}/references/rubric.md`): **3 fully-/advisory-deterministic
lenses** run at root `Bash` (5 DOES-IT-RUN = `runcheck` **+ `astlens.lint` Python syntax/parse floor + `syntaxlens.check` universal syntax floor** for non-Python source (Ruby/PHP/Go/shell + strict JSON/TOML config), hermetic/argv-only/parse-ONLY; 4 TEST-ADEQUACY = `quality.lint_deliverable`;
6 REQUIREMENTS-COVERAGE = `reqcoverage.coverage`; plus `pathcheck.cross_check` grounding), and **3
judgment lenses** run as isolated `Agent(subagent_type="atlas-orchestrator:<lens>-critic")` critics (1 CORRECTNESS, 2
CODE-QUALITY, 3 SECURITY). `verdict.merge` normalizes the 3 critic JSONs + the deterministic
defect-lists into one canonical `merged_critic.json`; `verdict.gate` computes the PASS bar. **`merge`
and `gate` are PURE — you (the LLM) never compute pass/fail;** you only marshal inputs into them.

> **SECURITY has a PARTIAL deterministic floor now (SAST, fail-open).** Lens 3 is still a judgment
> critic, but Step 2 also runs `sast.scan(scope_paths, review_root)` (semgrep). A semgrep `ERROR`
> becomes a **HIGH SECURITY defect** that is merged into `script_defects` **before** `verdict.merge`,
> so a mechanically-detectable vulnerability (e.g. `subprocess(shell=True)`, `child_process` on
> untrusted input) **blocks the gate regardless of whether the critic notices it**. This is
> **fail-open and OPTIONAL**: if semgrep is not installed, errors, times out, or its `--config p/default`
> rule-fetch fails, `sast.scan` returns `[]` and the SECURITY lens degrades to **exactly today's
> judgment-only behavior** — SAST never breaks the harness or manufactures a false failure. The
> SECURITY judgment critic **still runs** either way; SAST **augments** it, it does not replace it.

> **Memory safety (peak of the whole run).** The 3-critic wave is the run's **peak concurrency =
> exactly 3** (the cap). CODED **finished** before VERIFIED begins, so `coder` and critics **never
> coexist**. `runcheck` launches an arbitrary target build (unbounded RSS), so it is mem-capped and
> re-guarded on `available` immediately before launch. Every spawn/launch below is preceded by a
> `free -m` ≥3 GB guard.

> **Note (P3b).** The red-team negative-fixture matrix that PROVES each judgment eye has teeth
> (`tests/fixtures/{good,bad_correctness,bad_security,bad_quality}` + `make negative-gate`) is built
> in **P3b**; this block is the harness those fixtures exercise.

**Step 1 — Capture the one deterministic diff** every lens reviews, and build the `{path: text}`
file maps lens 4 needs — from **`review_root`** (the tree the coder actually wrote to, persisted at
the pre-CODE gate), **never** a hard-coded `.`, or a headless worktree diff is empty and every lens
reviews nothing:
```
python3 -m scripts.atlasrun capture-diff "$ATLAS_SESSION_ID"
```

It prints `DIFF_BYTES=<n> CHANGED=<n> TESTS=<n>` and writes `.atlas/<run_id>/diff.patch`, the
whole-tree `.atlas/<run_id>/diff.full.patch` (for the human at OUTPUT — never put those bytes in a
critic packet) and the changed-file maps lens 4 reads.

> **If that step printed `BASELINE_UNRESOLVABLE` (exit 3), STOP VERIFIED HERE.** The review_root
> **is** a git tree and a baseline **was** recorded, but it does not resolve there — so **no diff
> taken against it can be trusted to be complete**. `difftool.capture` degrades silently on that
> branch, and a diff that is merely non-empty is not evidence that it is whole. Do **not** run the
> lenses on it; a lens that reviews an incomplete diff and finds nothing produces a green that
> cannot be substantiated, which is the one outcome THE ONE GUARANTEE forbids.
>
> Record the **sanctioned early exit** and go to **OUTPUT**:
> `ctxstore.advance(".atlas","$ATLAS_SESSION_ID","OUTPUT", verdict="UNVERIFIED", cancelled=True)`
>
> **Do not marshal a verdict from `merged_critic.json`.** On a first pass it does not exist; on a
> REFINE pass it *does* — written by pass 1 — and it describes a **different tree**, so reading it
> would present stale judgment as this run's. Status is `⚠️ UNVERIFIED` by construction here; there
> is nothing to compute. *(An earlier draft of this paragraph justified the skip by claiming the
> artifact "does not exist"; a judge showed that is false on any refine pass. The reason is
> staleness, not absence.)*
>
> **Everything the human is owed still happens.** Present the labelled **STOP block** with the
> `⚠️ UNVERIFIED` header, and state plainly that the recorded baseline no longer resolves in the
> reviewed tree (a deleted branch or a pruned worktree is the ordinary cause) and that **re-running
> against a resolvable baseline is the whole remedy**. **In the interactive lane the coder has
> already written the user's real tree** (`review_root = "."`, and CODED completed before this
> block), so the residual change is live on disk: **call the `AskUserQuestion` gate — Apply /
> Discard — exactly as OUTPUT does**, and never merge or reset without an explicit
> answer. Headless has nothing to gate; its work is confined to the isolated worktree or sandbox.
> *(Both round-3 judges found the earlier draft skipped this gate and left an interactive user with
> a modified tree, a bare status line and no sanctioned choice. The pre-CODE Cancel route it cited
> as precedent is safe to shortcut only because that route has **no code change**; this one runs
> after CODED.)*
>
> **`cancelled=True` is required and is not decoration.** It is the existing marker that sanctions a
> jump past `CODED`/`VERIFIED` — `floorsynth.stale_verdict_defects` returns `[]` early on a ledger
> whose last record carries it (`scripts/floorsynth.py:550-551`), and the pre-CODE Cancel route at
> `:427-430` uses it for the same reason. **A round-2 judge found the first version of this route
> omitted it**, which made the ledger edge `CODED → OUTPUT` — illegal under `fsm.legal_transition`
> — and emitted a blocking CRITICAL `stale-verdict` into `merged_critic.json`, the exact opposite of
> what this paragraph promised. Verified: without the marker `stale_verdict_defects` returns 1
> CRITICAL; with it, 0. `budget_exhausted` is deliberately **not** passed: it is log-only telemetry
> at `advance`, and OUTPUT derives the real flag from the ledger, so setting it here would mislead
> without doing anything. No new defect id, no new gate condition, nothing in `merged_critic.json`.

**Step 2 — Run the 3 DETERMINISTIC lenses at root `Bash`, BACKGROUNDED** (mem-guarded before
`runcheck`). Collect their defects into `det_evidence.json` — the evidence the judgment critics
also receive.

> **Why this must never be one synchronous `Bash` call.** `runcheck.run` (inside `doesitrun.run_lens5` below) is invoked with
> the run's wall-clock budget — `timeout_s=1500` (25 minutes) unless the packet set its own
> `timeout_s` (60-3600 s) — its OWN internal wall-clock budget for the target's `verify_cmd`,
> enforced by `runcheck`'s own process-group kill. The `Bash` tool's per-call ceiling (2 minutes
> default, 10 minutes max) is strictly BELOW the default 1500s budget. Run this block as one plain
> synchronous `Bash` call and any legitimately slow `verify_cmd` gets killed by the OUTER tool
> timeout — silently, with no chance for `runcheck`'s own inner timeout logic to ever fire — long
> before the budget elapses. That outer kill is a false RED **indistinguishable from a real `verify_cmd`
> failure**: no `runcheck.json`/`det_evidence.json` is ever written, and a later step would either
> hang re-reading a file that never appears or misread the silence as a genuine failed build. The
> fix is procedural, not a code change to `runcheck.py` itself: launch this block backgrounded
> (2a) and poll for its completion (2b) instead of waiting on it synchronously.

**Step 2a — Launch.** Call the `Bash` tool with **`run_in_background:true`** and the block below.
The step writes `det_evidence.json` last and atomically (`ctxstore.write_artifact_atomic`:
write-to-`.tmp`-then-`os.replace`), so 2b's poll can never observe a torn/partially-written
file as "done":
```
# Memory guard: runcheck launches an arbitrary build (unbounded RSS) — require >=3 GB available.
avail=$(free -m | awk '/^Mem:/ {print $7}')
echo "AVAIL_MB=${avail}"; [ "${avail:-0}" -lt 3072 ] && echo "LOW_MEM — wait/serialize before launching runcheck"
python3 -m scripts.atlasrun det-lenses "$ATLAS_SESSION_ID"
```
Its last line is the Step 2 summary: one JSON object with `runcheck_green`, `docs_clean`, the
defect count of each deterministic lens, `redgreen` and the `limits` it ran under. A line
starting `R1_CAPTURE_UNCONFINED` before it is informational: the pre-build path list could not
be written safely, so Step 4+5 re-derives it — never a reason to stop.
Note the shell/task id the `Bash` tool returns for this backgrounded call — 2b polls it.

**Step 2b — Poll; never wait synchronously.** `runcheck`'s own hard bound is the run's wall-clock
budget — 1500s, or the packet's `timeout_s` when it set one (the `VERIFY_LIMITS` line of the
coder packet states it); the other
lenses in the same process add at most low tens of seconds on top. Budget the poll loop generously
above that ceiling — e.g. up to 40 polls, ~45s apart (≈30 minutes) for the default budget, and
for a raised one enough polls to cover the budget plus 5 minutes (a 3600s budget: 87 polls) —
before treating silence as a
genuine stall rather than a still-running build:
- **Preferred:** call **`BashOutput`** on 2a's shell/task id. Its `status` field turns `completed`
  (or `failed`) when the launched command has exited; its captured stdout then carries the `Step 2`
  summary line printed above — informational only, never load-bearing (the artifact on disk is the
  only proof).
- **Equivalent fallback** (no `BashOutput` needed): a SEPARATE, SHORT plain `Bash` call —
  `test -f "$(python3 -m scripts.ctxstore run-dir .atlas "$ATLAS_SESSION_ID")/det_evidence.json" && echo READY || echo PENDING`;
  each such
  poll is near-instant, so it never itself risks the outer per-call ceiling. Repeat, spaced apart,
  until it reports `READY`.
- **Do not proceed to Step 3 until `det_evidence.json` is confirmed present** (`READY`/`completed`).
  If every poll in the budget above still reports `PENDING`/`running`, that is a genuine stall — a
  hung `verify_cmd` surviving `runcheck`'s own process-group kill, or a crashed launcher before it
  could write the artifact — surface it explicitly; never silently treat exhausted polling as
  either a PASS or a `runcheck` RED, because neither was actually observed.

**Step 3 — Dispatch the 3 judgment critics as ONE ≤3 wave** of
`Agent(subagent_type="atlas-orchestrator:<lens>-critic", …)` (a critic must be read-only ⇒ its own
`tools:` frontmatter carries no `Write`/`Edit`). **Free-mem guard:** read `available` from
`free -m`; **if
≥3 GB, dispatch all THREE concurrently as one wave (≤3 — the cap); else DOWNGRADE to sequential**
(one critic, wait, next). Never exceed 3 concurrent agents. For **each** critic — correctness
(→CORRECTNESS lens 1, `subagent_type="atlas-orchestrator:correctness-critic"`), code-quality
(→CODE-QUALITY lens 2, `subagent_type="atlas-orchestrator:code-quality-critic"`), security (→SECURITY
lens 3, `subagent_type="atlas-orchestrator:security-critic"`):
1. The runtime already auto-loaded that critic's own `${ATLAS_PLUGIN_ROOT}/agents/<lens>-critic.md` as its role —
   a critic reads **only its own** lens file because it was dispatched by its own distinct
   `subagent_type`, never any other lens's; invariant 9 (critic isolation) is enforced by dispatch
   identity, not by a prompt reference.
2. Then the **isolated packet — ONLY** (built via `scripts/review_axis.py`, #28, #42, #57):
   - **correctness (Spec axis)**: `{frozen intent + success_criteria, originating_issue (if present), captured diff.patch, CORRECTNESS lens 1 from rubric.md, spec evidence slice, absolute `review_root`}`. Built via `review_axis.build_spec_packet`. Strictly isolated: never contains standards documents or Fowler smells. The per-lens evidence slice:
     - **correctness** ← `runcheck` (`ok`/`test_count`/`new_tests_collected`/tails) + `reqcoverage_defects` + the `TEST-ADEQUACY` `lint_defects`,
   - **code-quality (Standards axis)**: `{root-computed standards sources + Fowler code smells baseline (or baseline_only if no repo standards), captured diff.patch, CODE-QUALITY lens 2 from rubric.md, lint evidence slice, absolute `review_root`}`. Built via `review_axis.build_standards_packet`. Strictly isolated: never contains frozen intent, success_criteria, or originating issue. The per-lens evidence slice:
     - **code-quality** ← the full `lint_defects`,
   - **security**: `{captured diff.patch, SECURITY lens 3 from rubric.md, sast_defects from semgrep SAST floor (Step 2), absolute `review_root`}`. Built via `review_axis.build_security_packet`. It has no `axis`: the security critic has no review axis. The per-lens evidence slice:
     - **security** ← the `sast_defects` from the semgrep SAST floor (Step 2). If it is **non-empty**, hand the critic each finding (id/severity/location/fix) as confirmed static evidence to corroborate and extend. If it is **empty** (semgrep found nothing, or is absent/failed — the floor is fail-open), say so explicitly so the critic knows the deterministic floor caught nothing and this lens rests on its own reading. Either way the SECURITY critic **still runs** — SAST augments the judgment eye, it never replaces it.
   **Every packet carries `review_root`** (#57) — the ABSOLUTE path of the tree the coder wrote
   to, the one Steps 1–2 captured the diff from and ran the build in. A critic that runs in the
   session cwd is, on an isolated run, sitting in the main tree, which does **not** hold the
   change: with no root (or with `.`) it reads stale files and misses or invents defects. Compute
   the value ONCE for the wave from the persisted artifact, never from memory:
   ```
   python3 -m scripts.review_axis review-root .atlas "$ATLAS_SESSION_ID"
   ```
   The one line it prints goes into all three packets as `review_root`: the isolated worktree
   (`.atlas/<run_id>/worktree`, made absolute) on an isolated run, the session tree's own absolute
   path on an interactive one — never `.` and never a relative path (each builder refuses a value
   that is not absolute). Exit 2 prints nothing on stdout: the run has no readable `review_root`
   artifact, or the run key is wrong. Never dispatch a critic with a guessed root, and never
   rewrite the artifact here — it was set once at the pre-CODE gate. Each critic's role tells it
   that every path it opens or searches must be under `review_root`; a defect `location` stays
   repo-relative (next paragraph).
   Every packet, the security one included, also carries the location rule
   `review_axis.LOCATION_RULE` (all three builders put it in `location_rule`): each defect
   `location` opens with the repo-relative path of a changed file, because Step 3.4 rejects any
   other location. That includes a confirmed `reqcoverage_defects` entry, which the floor locates
   at `success_criteria[i]`: a requirements-coverage or missing-behaviour defect opens with the
   changed file where that criterion belongs, e.g. `src/mod.py (success_criteria[2] not implemented)`.
   Hand over **nothing else** (no orchestrator state, no other critic's output) — isolation is prompt-level (F6), it buys anti-anchoring.
3. Call `Agent(subagent_type="atlas-orchestrator:<lens>-critic", prompt=<packet ONLY>)`
   — the task packet from step 2, never a role reference or role body: the role is already loaded
   by dispatch identity (§2). The `Agent` tool exposes no `temperature` parameter (confirmed
   platform fact, §4) — the distinct adversarial framing already baked into each role file is what
   carries diversity across lenses, not a per-lens temperature.
   **Record the `code-review` activation at dispatch** (#28) for each of the two axis critics —
   `correctness-critic` (Spec) and `code-quality-critic` (Standards); the security critic has no
   contract row. Run it right before you dispatch the wave; on a host whose bootstrap section
   records host dispatch ids, right after the host returns that critic's id, passing the id as the
   second argument in place of `-` (`-` means: no host id, the dispatch is
   `critic-<axis>-pass-<n>`). It records `selected` and `loaded` (the bundled skill's
   provenance-verified file hashes) bound to that dispatch. The upstream `code-review` text is
   **not** injected into either critic packet: it describes both axes, and its two sub-agents
   are these two dispatches, so each packet keeps only its own axis inputs from step 2:
   ```
   python3 -m scripts.atlasrun critic-dispatch "$ATLAS_SESSION_ID" correctness-critic -
   ```
   Run it once with `correctness-critic` and once with `code-quality-critic`. On
   `DISPATCH_ID_INVALID` nothing was recorded: re-run with the id the host returned.
   **Record each critic dispatch** in `dispatches.json` right after its dispatch call returns (all
   three; see **Record every role dispatch** at CODED for the host-id form):
   ```
   python3 -m scripts.dispatchlog record .atlas "$ATLAS_SESSION_ID" --role correctness-critic --host "${ATLAS_HOST:-claude}" --assign
   python3 -m scripts.dispatchlog record .atlas "$ATLAS_SESSION_ID" --role code-quality-critic --host "${ATLAS_HOST:-claude}" --assign
   python3 -m scripts.dispatchlog record .atlas "$ATLAS_SESSION_ID" --role security-critic --host "${ATLAS_HOST:-claude}" --assign
   ```
   Each critic record also stores `packet_bytes`, the byte size of the captured `diff.patch` its
   packet carries (measured by `dispatchlog`, never claimed), for the advisory low-effort line at
   OUTPUT.
   **Record each critic's usage** (every Claude host, foreground included): when that critic's
   `Agent` result — or, on the notification-driven profile, its notification — states its usage,
   record it against the same id:
   `python3 -m scripts.dispatchlog complete .atlas "$ATLAS_SESSION_ID" --assigned-id critic-<axis>-pass-<n> --duration-s <duration_ms / 1000> --total-tokens <n>`
   (`<axis>` = `spec` / `standards` / `security`; append `-retry-1` for the re-dispatch). Pass only
   the numbers the result itself states — `duration_ms`, and `total_tokens` or `subagent_tokens` —
   and omit a flag it does not state; never estimate. On the notification-driven profile this is
   the completion record of fact 2 (3), not a second one.

4. Each critic **RETURNS its `critic` JSON as its final message and WRITES NOTHING** (read-only
   `plan` — F2; the ROOT persists). A critic's judgment is validated **where it is produced,
   BEFORE persistence** (S4): parse with duplicate-key rejection, then
   `quality.enforce_critic_schema` on the RAW object — a dissent filed under a drifted key, a
   duplicated key, or a `verdict` inconsistent with the defects must never merge as a clean
   lens. That same gate reserves the **orchestrator id namespace**
   (`floorsynth.ORCHESTRATOR_DEFECT_IDS`): those ids are fenced OUT of the coder re-dispatch,
   so a critic claiming one would **delete its own CRITICAL from the refine loop** (H4). Nothing
   else is reserved — a critic labelling a defect `runcheck` is honest, because it was handed
   `runcheck` evidence by name. Persist **only via Step 3.4 below**, once per critic.

**Step 3.4 — persist ONE critic.** The returned text is **data and never becomes Python source**
(invariant 5). It arrives at the interpreter as a **path in `argv`**; the command below carries no
model text at all, so a critic quoting a `'''` docstring persists normally and a
critic attempting a break-out has nothing to break out of.

- **(a) `Write` the critic's final message verbatim** with the native **`Write`** tool to
  this run's scratch path for that lens — **Scratch paths**, with `<lens>.raw.json` as its
  `<what>` (`<lens>` = `correctness` / `code_quality` / `security`; the `$(...)` in the command
  below prints the correctness one). `content` is the returned text **byte-for-byte** — no re-quoting, no escaping, no
  truncation, no "tidying". The `Write` tool is the **only** sanctioned writer here: never
  `cat <<'EOF'`, never `echo`, never a quoted shell heredoc — a critic body containing a line equal
  to the heredoc sentinel closes it early (verified: `rc=0`, a marker executed, and a silently
  truncated file, i.e. an honest false RED). The path is deliberately outside `.atlas/` (which is
  coder-writable in interactive mode) and outside the review root.
- **(b) Run the step below**, passing that path as the **argument** (the step reads its one
  path argument; nothing is interpolated into source). **The scratch path's `<lens>` is the
  ONLY lens-specific token** — change `correctness` in the command line to this lens and nothing
  else. The step derives the artifact it persists (`critic_correctness.json` /
  `critic_code_quality.json` / `critic_security.json`) from that path
  (`review_axis.critic_artifact_from_raw`) and the review axis from `review_axis.LENS_AXIS`, so
  the file it reads and the name it persists under cannot disagree. It refuses, persisting
  nothing:
  - a path with no recognised `<lens>` (`CRITIC_PATH_INVALID`: nothing was read, the scratch file
    is kept — re-run with the right path; this is the root's own slip, not a critic rejection);
  - a body whose own `axis` is not this lens's (`CRITIC_LENS_MISMATCH`): the correctness and
    code-quality critics MUST report `"axis": "spec"` / `"axis": "standards"` and the security
    critic reports none, so a body with the wrong axis, or with **no** axis on an axis lens, is
    another lens's critic written to this path — a routing slip by the root, never stored as
    this lens's judgment;
  - a defect located outside this run's change (#69): each defect's `location` must open with
    a path in the run's changed-path set (`quality.critic_location_errors`; `Makefile:42`,
    `x.py:L42`, `tests/test_x.py::TestA::test_b`, `x.py#L4`, `x.py(42)`, `a.py,b.py` and an
    absolute path under the review root all reach their file; a bare `success_criteria[2]` names
    no file and is rejected with the requirements-coverage guidance below). The set is built by `quality.changed_path_set` from the
    headers of the captured `diff.patch` the critic was shown, plus the pre-build path list
    Step 2 wrote when its baseline stamp matches (`difftool.pre_build_paths`, the rule Step 4+5
    applies too). A failure prints the `CRITIC_SCHEMA_ERRORS` line naming the rejected path, so
    it takes the same single re-dispatch. When the set cannot be established the step prints
    `LOCATION_CHECK_SKIPPED` and judges the shape only. It validates **where the judgment is
    produced, before persistence**: a duplicate-key-rejecting parse (`CRITIC_INVALID`), then
    `quality.enforce_critic_schema` with the orchestrator id namespace reserved and the
    location check (`CRITIC_SCHEMA_ERRORS`), then the lens check; only then does it stamp the
    object with the current refine pass and persist it, printing `PERSISTED` and the artifact
    name. It consumes the scratch file whatever the outcome, so a stale one is never re-read
    as a fresh lens:

```
python3 -m scripts.atlasrun persist-critic "$ATLAS_SESSION_ID" "$(python3 -m scripts.scratch .atlas "$ATLAS_SESSION_ID" correctness.raw.json)"
```

On `CRITIC_INVALID` / `CRITIC_SCHEMA_ERRORS`, re-dispatch that **one** critic **once**,
quoting the exact errors and the required shape (for a location error, the rejected path and
the rule that a `location` opens with the repo-relative path of a file in the diff — never a
list of allowed paths; for a requirements-coverage or missing-behaviour defect, that it opens
with the changed file where the criterion belongs, e.g.
`src/mod.py (success_criteria[2] not implemented)`). On `CRITIC_LENS_MISMATCH`, fix the routing
first: `Write` each critic's own final message to its own `<lens>` path and re-run; only if this
lens's own message is no longer available does it take that single re-dispatch.
`CRITIC_PATH_INVALID` is **exempt** from the re-dispatch, because no critic was at fault: re-run
with the right path. **Any other** exit than `PERSISTED` —
including the block itself failing to run, or the scratch file being absent (`CRITIC_INVALID`
with a `FileNotFoundError`, which is what a skipped or failed `Write` looks like) —
counts as a rejection and follows the same single re-dispatch. If it still fails, **do NOT
persist** it:
a missing artifact is not a clean lens — Step 4+5 synthesizes the blocking
`critic-missing:<lens>` CRITICAL and the run degrades to `⚠️ UNVERIFIED` rather than
adopting a judgment the schema rejected. Never persist invalid JSON to "refresh" an older
artifact (that would arm the stale-artifact hole, not close it).

**Record every sanctioned critic re-dispatch under its own id** (#28). A re-dispatch is a
dispatch of its own, never a reuse of the rejected call's record: each critic gets at most
**one** per pass, and its id is `critic-<axis>-pass-<n>-retry-1` (`<axis>` = `spec` /
`standards` / `security`). Right after the re-dispatch call returns, before Step 3.4 persists
its output, record it in `dispatches.json` with `--retry` (with `--dispatch-id <host id>
--source host` on a host whose bootstrap section records host dispatch ids), e.g. for the
code-quality critic:
```
python3 -m scripts.dispatchlog record .atlas "$ATLAS_SESSION_ID" --role code-quality-critic --host "${ATLAS_HOST:-claude}" --assign --retry
```
**Order matters: this `dispatchlog` record comes FIRST.** Only then, for `correctness-critic` /
`code-quality-critic`, run the `code-review` activation block of Step 3 with a third argument
`retry` (e.g. `code-quality-critic - retry`, or the host id in place of `-`): it binds the retry's
`selected`/`loaded` rows to the retry id and leaves the original's rows as they are. The argument
is the bare word `retry`, not `dispatchlog`'s `--retry` flag: any other third argument is a usage
error (exit 2) that records nothing. For those two
axis critics (spec, standards), Step 3.4 then claims and verifies the re-dispatched output under
`review_axis.current_axis_dispatch_id` — the retry id only when both `dispatches.json` and the
activation rows hold the retry, otherwise the original id. The security critic has no axis: it
records only the `dispatchlog` retry and never claims or verifies one. Every lens's artifact is
stamped with the current pass, as always. What is refused, nothing written:
`dispatchlog record` (`DISPATCH_INVALID`) refuses a critic record whose `assigned_id` that role
already has recorded (a second original or a second retry of the pass, whatever the host id) and
a retry with no original record of that role and pass; the activation block
(`DISPATCH_ID_INVALID`) refuses rows for an axis id that already has them, and retry rows without
the original's rows or before the retry's `dispatches.json` record exists. So each critic records
at most one original and one retry per pass; a further host call would have no record at all.
**Crash between the records.** If the run is interrupted after the `dispatchlog --retry` record
but before the activation block (or the reverse), on resume run only the record that is missing
(`dispatchlog show` and `activations.json` say which exists). Re-running one that already recorded
is refused with "already recorded" and writes nothing — the safe direction, never a duplicate.

**Step 4 + 5 — Merge (PURE) → enforce schema on the merged shape → Gate (PURE)** the full PASS bar:
```
python3 -m scripts.atlasrun gate "$ATLAS_SESSION_ID"
```
This block **records VERIFIED itself** (the tail of the `gate` step) with the verdict it just computed, and
the green checkpoint when that verdict is `OK` — there is no separate VERIFIED step to run. It
prints one JSON line: `provisional_status`, `schema_errors`, `critics_loaded` (`3/3` when every
critic artifact loaded), `blocking` (the CRITICAL/HIGH defects of the merged critic),
`verified_recorded` and `checkpoint`. What
it writes, in order: `.atlas/<run_id>/merged_critic.json` and `.atlas/<run_id>/gate_results.json`, then the VERIFIED advance
(`.atlas/<run_id>/log.jsonl` line, then the `.atlas/<run_id>/hooks.jsonl` event, then `.atlas/<run_id>/state.json`). A leading
`R1_STAMP_REJECTED` line is informational: the pre-build path list did not carry this
baseline's stamp, so the step re-derived it. If it fails before the
advance, the two artifacts may be written but no VERIFIED is recorded; if it is killed inside the
advance, the log line can exist without its state (the ledger's ordinary log-before-state
window). Either way, fix the cause and re-run the block. Re-running it after any re-dispatch
below is safe when the diff is unchanged: that pass keeps ONE VERIFIED `.atlas/<run_id>/log.jsonl` line, which
keeps the verdict of the FIRST run; `.atlas/<run_id>/state.json` takes the checkpoint of the re-run (a
non-`OK` re-run drops the green VERIFIED checkpoint it superseded) and `.atlas/<run_id>/hooks.jsonl`
records a `stage_repeat` event with the verdict of the re-run. OUTPUT re-takes the status from `.atlas/<run_id>/merged_critic.json`, never
from that log line. A re-run over a NEW diff without `REFINE` and `CODED` in between appends a
second VERIFIED, which the OUTPUT floor blocks as a skipped refine pass.
If `critics_loaded` is not `3/3`, re-dispatch the missing critic(s) **once** (Step 3; record it as
a sanctioned critic re-dispatch, Step 3.4) and re-run this block. This is a decision, not a pause — **do not end your turn**. If a critic is still
missing after one retry, the synthesized `critic-missing:<lens>` CRITICAL keeps
`merged_critic.json` blocking and the run degrades to `⚠️ UNVERIFIED`.

If `schema_errors` is non-empty, re-dispatch the offending critic **once** (recorded as a sanctioned
critic re-dispatch, Step 3.4) quoting the exact errors + the required shape; still malformed → the synthesized `SCHEMA` CRITICAL keeps `merged_critic.json`
blocking, so the run degrades to `⚠️ UNVERIFIED` rather than presenting a false ✅. Because
`merged_critic.json` now carries every deterministic gate() failure (runcheck, lint, reqcoverage,
pathcheck, docs-naming, schema), the downstream steps that read **only** the merged critic stay
consistent with `gate()`.

If `blocking` carries a `dimension-dissent:<lens>` defect, re-dispatch **that** critic **once**
(Step 3; recorded as a sanctioned critic re-dispatch, Step 3.4), instructing it to articulate the dissent as a blocking defect with evidence **or** change
the dimension verdict to `yes`, then re-run this block. This happens BEFORE the REFINE? decision —
the dissent defect is orchestrator-facing (its `fix` is never a coder task), so the REFINE loop
must not burn a coder pass on it. If the dissent persists after one re-dispatch, the synthesized
HIGH keeps `merged_critic.json` blocking and the run degrades to `⚠️ UNVERIFIED`: a dissent
without a blocking defect is never read as a clean lens.

If `blocking` carries a `critic-stale:<lens>` defect, re-dispatch **that** critic **once** (Step 3;
recorded as a sanctioned critic re-dispatch, Step 3.4) and re-run this block — its artifact was stamped for an earlier refine pass and never reviewed
this tree; the re-dispatch stamps it for the current pass. If it persists, the synthesized
CRITICAL keeps `merged_critic.json` blocking and the run degrades to `⚠️ UNVERIFIED`.

> **V7 — encoded at REFINE? (below).** The PASS bar (`gate`) blocks on CRITICAL/HIGH only, but per
> V7 **any CORRECTNESS or SECURITY defect at ANY severity forces at least one refine pass.** Because
> those defects are already in `merged_critic.json` (critic + `pathcheck`), REFINE? enforces the rule
> by inspecting the merged defects' categories — see its decision block.

- → Once the Step 4+5 block above has printed (VERIFIED is then recorded), proceed immediately
  to **REFINE?**. Do not stop.

