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
python3 - <<'PY'
import os, re, fnmatch
from scripts import ctxstore, difftool, langfloor, runcheck
run = "$ATLAS_SESSION_ID"
st = ctxstore.get_state(".atlas", run)
review_root = (ctxstore.read_artifact(".atlas", run, "review_root") or ".").strip() or "."
# E-1 -- BASELINE RESOLVABILITY, established BEFORE the evidence is taken.
# difftool.capture never raises: if the baseline does not resolve, every _tracked_at probe
# returns False and the whole tracked-modification channel is silently DROPPED. The diff then
# holds none of the coder's edits to tracked files -- yet stays NON-empty if it also created one
# new file, so empty_diff_defect cannot see it, while runcheck still executes the modified tree.
# Six lenses would review a diff containing none of the work and the run could print a green.
# This adds NO new blocking predicate and NO new terminal.
# THE CONDITION HAS THREE CLAUSES AND ALL THREE ARE LOAD-BEARING. capture degrades ONLY on the
# git branch: on a NON-git review_root it walks the scope and renders every file as a full
# new-file diff, i.e. COMPLETE evidence. But git_tree_has_baseline returns False on
# `not _is_git_repo(cwd)` ALONE, so a two-clause guard fires on the SKILL's own documented
# ":441 Not a git repo / throwaway task" lane -- a git TARGET (non-empty baseline_sha, recorded
# at :200 from the session cwd) with a NON-git sandbox review_root. Both round-2 judges caught
# that: the two-clause version manufactured a RED on a run whose evidence was whole, which this
# project ranks as WORSE than the bug it closes. `_is_git_repo` is a private pure predicate and
# is used deliberately -- adding a public alias to a runtime module mid-fix is more change for
# the same answer. No path is echoed: the marker is a FIXED literal, because state.json sits in
# the coder's writable root in the interactive lane and this line is read by the root.
_baseline = (st.get("baseline_sha") or "").strip()
if (_baseline and difftool._is_git_repo(review_root)
        and not difftool.git_tree_has_baseline(review_root, _baseline)):
    print("BASELINE_UNRESOLVABLE")
    raise SystemExit(3)
# scope_paths are relative to review_root; baseline_sha resolves inside a worktree
# because it shares the parent repo's object DB.
diff = difftool.capture(st["baseline_sha"], st["scope_paths"], review_root)
ctxstore.write_artifact(".atlas", run, "diff.patch", diff)
# The WHOLE-tree capture is persisted for the HUMAN at OUTPUT (R3): the scope-
# restricted diff above is the lenses' evidence, but the coder's real blast
# radius is review_root. Never put these bytes in a critic packet -- token cost
# stays O(files), not O(bytes).
full_diff = difftool.capture_full(st["baseline_sha"], review_root)
ctxstore.write_artifact(".atlas", run, "diff.full.patch", full_diff)
# Split the changed files into non-test vs test by the frozen test_glob, reading each
# from review_root, so quality.lint_deliverable(changed_files, test_files, config) can run.
# Language-aware default (C6). Explicit override wins; else derive from the runner
# discovered from verify_cmd, rediscovered HERE (Step 2's `cmd` is a different process).
_verify = runcheck.discover_verify_cmd(st.get("verify_cmd", ""), review_root)
_tags = langfloor.resolve_runner_tag(_verify, review_root)
test_glob = st.get("test_glob") or langfloor.test_glob_for_runner(_tags[0] if _tags else "")
paths = [p.strip() for p in re.findall(r"^\+\+\+ (?:b/)?(.+)$", diff, re.M)]
changed_files, test_files = {}, {}
for rel in dict.fromkeys(p for p in paths if p and p != "/dev/null"):
    full = os.path.join(review_root, rel)
    if not os.path.isfile(full):
        continue
    try:
        text = open(full, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    (test_files if fnmatch.fnmatch(os.path.basename(rel), test_glob) else changed_files)[rel] = text
ctxstore.write_artifact(".atlas", run, "changed_files.json", changed_files)
ctxstore.write_artifact(".atlas", run, "test_files.json", test_files)
print("DIFF_BYTES=%d CHANGED=%d TESTS=%d" % (len(diff), len(changed_files), len(test_files)))
PY
```

> **If that block printed `BASELINE_UNRESOLVABLE` (exit 3), STOP VERIFIED HERE.** The review_root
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

**Step 2a — Launch.** Call the `Bash` tool with **`run_in_background:true`** and the block below,
UNCHANGED except that the final `det_evidence.json` write now uses
`ctxstore.write_artifact_atomic` (write-to-`.tmp`-then-`os.replace`) instead of plain
`write_artifact`, so 2b's poll can never observe a torn/partially-written file as "done":
```
# Memory guard: runcheck launches an arbitrary build (unbounded RSS) — require >=3 GB available.
avail=$(free -m | awk '/^Mem:/ {print $7}')
echo "AVAIL_MB=${avail}"; [ "${avail:-0}" -lt 3072 ] && echo "LOW_MEM — wait/serialize before launching runcheck"
python3 - <<'PY'
import json, pathlib
from scripts import ctxstore, runcheck, astlens, syntaxlens, quality, reqcoverage, pathcheck, check_artifact_naming, sast, lintlens, presnap
from scripts import difftool, doesitrun
run = "$ATLAS_SESSION_ID"
st = ctxstore.get_state(".atlas", run)
review_root = (ctxstore.read_artifact(".atlas", run, "review_root") or ".").strip() or "."
diff = ctxstore.read_artifact(".atlas", run, "diff.patch")
changed_files = ctxstore.read_artifact(".atlas", run, "changed_files.json")
test_files = ctxstore.read_artifact(".atlas", run, "test_files.json")
try:
    ctx = ctxstore.read_artifact(".atlas", run, "context.json")   # scout grounding digest (may be absent -> degraded)
except Exception:
    ctx = {}

# R1 -- THE WHOLE-TREE CHANGE LIST IS TAKEN BEFORE THE BUILD, NOT AFTER.
# runcheck below executes verify_cmd, which writes into review_root: a rewritten
# package-lock.json, committed codegen, any artefact the project does not gitignore.
# Step 4+5 used to re-derive this list AFTER that, so everything the BUILD wrote was
# attributed to the CODER and fired a blocking HIGH out-of-scope defect the coder cannot
# resolve -- it did not create those files, and the fix text (correctly) forbids touching
# files it did not author. Taking the list here is not a workaround but the right moment:
# the coder finished at CODED, so its blast radius is complete and nothing it does can
# change this list, while the build has not run yet -- and note _RESIDUE_SEGMENTS was only
# ever a 14-entry denylist standing in for this ordering.
#
# THE TRUST BOUNDARY IS REAL, and an earlier draft of this comment denied it. The capture
# below shares a process with runcheck, but the CONSUMER is a different heredoc (Step 4+5),
# reached only AFTER runcheck has executed the target's own build in review_root. So these
# bytes -- a list of target-controlled filenames -- do cross from before-target-code to
# after-target-code, and in interactive mode .atlas/ sits inside the coder's writable root.
# Hence write_artifact_confined (O_NOFOLLOW, no symlinked component, no traversal) and a
# baseline stamp the consumer must match. On ANY confinement failure we write nothing at
# all: Step 4+5 then re-derives, which is exactly today's behaviour, so the degraded path is
# never worse than before -- and this block never aborts a run over it.
_baseline = (st.get("baseline_sha") or "").strip()
# H2/R3: ask "what did the CODER change?", not "what differs from HEAD?". Those are
# the same question only in a clean tree. In a tree the user was working in, every
# file they had modified, staged or left untracked also differs from HEAD, and
# out_of_scope_defects attributes all of it to the coder -- measured live, four
# ordinary dirty paths produced 3 blocking HIGH on an honest run. presnap.changed
# diffs the pre-coder snapshot against one taken NOW (post-coder, PRE-build, so the
# build's own artifacts are never counted), and the user's dirt appears on both
# sides and cancels. A DELETION by the coder still survives -- A6 proved losing that
# is a false green. Any failure returns None and the original path below runs
# unchanged, so this can only ever NARROW a finding set, never substitute for it.
# P3: either record may be absent (a failed snapshot, a skipped CODED step); that is
# "no evidence" and takes the original path below, never a FileNotFoundError.
_snap_before, _fs_before = presnap.recorded_before(".atlas", run)
_snap_after = presnap.snapshot(review_root) if _snap_before else None
_snap_paths = (presnap.changed(_snap_before, _snap_after, review_root)
               if _snap_after else None)
if _snap_paths is None:
    # R4's lane. `full_paths` decides out_of_scope_defects, and a NON-git
    # review_root leaves it empty -- measured: scope=["src"], coder writes
    # ./danger.py, and full_paths=[], out_of_scope=[], danger.py absent from the
    # scope-restricted diff, while runcheck executes it. The digest walk restores
    # the whole-tree view git cannot give here. Note this does NOT decouple
    # scope-for-review from scope-for-writing, which R4 proposed and THE ONE
    # GUARANTEE disqualifies: it closes the hole that made the proposal look
    # attractive.
    _snap_paths = (presnap.changed_files_between(
                       _fs_before, presnap.snapshot_files(review_root))
                   if isinstance(_fs_before, dict) else None)
full_paths_pre_build = (_snap_paths if _snap_paths is not None
                        else (difftool.change_paths(_baseline, review_root)
                              if difftool.git_tree_has_baseline(review_root, _baseline) else []))
try:
    ctxstore.write_artifact_confined(".atlas", run, "full_paths.json",
                                     {"baseline": _baseline, "paths": full_paths_pre_build})
except Exception as _e:
    print("R1_CAPTURE_UNCONFINED: %s -- Step 4+5 will re-derive" % _e)

# Lens 5 DOES-IT-RUN -- fully deterministic, root Bash, mem-capped + hard timeout. cwd = review_root
# so it exercises the coder's ACTUAL tree, not the untouched main checkout.
# P4: ONE call writes runcheck.json and then ALWAYS attempts the B5 (#44) red-to-green
# differential (advisory: its failure never blocks the gate or changes rc). Never split
# it back into runcheck + redgreen: a condensed Step 2a that kept only runcheck is the
# measured way redgreen.json and the tdd observed record went missing.
# The memory cap and the wall-clock budget are NOT arguments here: run_lens5 resolves them
# from `st` (the packet's `mem_limit_mb` / `timeout_s` inside their bounds, else the defaults
# 2048 MB / 1500 s) and returns what it used under "limits". Never pass a number yourself.
_lens5 = doesitrun.run_lens5(".atlas", run, st, review_root, repo_root=".")
cmd, rc = _lens5["verify_cmd"], _lens5["runcheck"]

# Lens 4 TEST-ADEQUACY / debug-token floor -- config-driven, language-agnostic, MEDIUM-capped (V6).
config = {"debug_tokens": st.get("debug_tokens", []), "test_glob": st.get("test_glob", "")}
lint_defects = quality.lint_deliverable(changed_files, test_files, config)

# Lens 5b DOES-IT-RUN / CODE-QUALITY -- deterministic ast SYNTAX/PARSE floor (NOT a type-check):
# ast.parse + compile() (py_compile) + a conservative unused-import/undefined-name pass over the
# changed .py source. A syntax/parse or undefined-name hit is a HIGH DOES-IT-RUN defect (blocking).
astlens_defects = astlens.lint(changed_files)

# Lens 5c DOES-IT-RUN -- the universal SYNTAX floor for NON-Python source (astlens's non-.py peer):
# syntaxlens.check dispatches each changed .rb/.php/.go/.sh/.bash file through a hermetic, argv-only,
# parse-ONLY native checker (ruby -cw / php -l / gofmt -e / bash -n via nativefloor) and parses STRICT
# config (package.json / composer.json / *.lock / pyproject.toml / Cargo.toml) in-process. A confirmed
# syntax error is a HIGH DOES-IT-RUN defect (blocking). FAIL-OPEN: a tool that is absent/errors/times
# out is a no-op (never a defect); non-strict .json/.toml (tsconfig.json / opaque *.lock / data) are
# advisory-only (never blocked). JS (.js/.mjs/.cjs) and .jsx/.ts/.tsx are NOT dispatched -- node --check
# cannot distinguish valid JSX/Flow from invalid JS, so it would false-block valid React/Flow .js; JS is
# verified via the run-signal floor instead. cwd=review_root is currently UNUSED by syntaxlens.check
# (node's nearest-package.json ESM/CJS resolution was removed with JS) but is kept for call-site stability.
syntaxlens_defects = syntaxlens.check(changed_files, review_root)

# Advisory linter (P3, spec Component 2) -- NON-BLOCKING. Stored under its OWN key;
# NEVER added to script_defects/gate_results, so the pure gate cannot see or block on
# it. safe-AUTO {ruff,shellcheck,gofmt} + GATED operator lint_cmd; never-raise.
lintlens_advisory = lintlens.check(changed_files, review_root, st.get("lint_cmd"))

# Lens 6 REQUIREMENTS-COVERAGE -- FROZEN success_criteria vs the diff + scope-creep; MEDIUM-capped (V6).
reqcoverage_defects = reqcoverage.coverage(st.get("success_criteria", []), diff, st.get("scope_paths"))

# Grounding backstop for lenses 1/6 -- a cited path that does not exist is a CRITICAL CORRECTNESS defect.
pathcheck_defects = pathcheck.cross_check(diff, ctx, review_root)

# Lens 3 SECURITY -- DETERMINISTIC FLOOR (semgrep SAST). FAIL-OPEN: if semgrep is
# absent/errors/times out/the --config p/default rule-fetch fails, scan() returns [] and
# the SECURITY lens silently degrades to judgment-only (exactly today's behavior).
# A semgrep ERROR maps to a HIGH SECURITY defect (blocking); WARNING->MEDIUM, INFO->LOW.
# Restricted to the change's scope_paths so only the diff is scanned. This AUGMENTS
# the SECURITY critic (Step 3) -- it never replaces it; both run.
sast_defects = sast.scan(st.get("scope_paths") or [], review_root)

# PASS-bar item 5: naming/inventory clean for any DOCS touched (.md only -- check_file errors on non-.md).
# R1: this naming convention is THIS repository's, so it may only BLOCK this
# repository. Against a foreign target the same findings go to the advisory
# channel, because `synth_docs`'s fix string reaches the coder as a TRUSTED
# instruction and obeying it there renames the user's CONTRIBUTING.md /
# SECURITY.md -- names GitHub recognises only exactly. 6-lens challenge:
# docs/superpowers/plans/2026-09-12-defect-closure-and-gentle-ai-adoption.md S10.
_owns_convention = check_artifact_naming.convention_is_owned_by(review_root)
docs_clean = True
docs_naming_advisory = []
for rel in list(changed_files) + list(test_files):
    if rel.endswith(".md"):
        errs, _ = check_artifact_naming.check_file(pathlib.Path(review_root), rel)
        if errs:
            if _owns_convention:
                docs_clean = False
            else:
                docs_naming_advisory.extend(errs)
evidence = {"verify_cmd": cmd, "runcheck": rc, "runcheck_green": runcheck.green(rc),
            "lint_defects": lint_defects, "reqcoverage_defects": reqcoverage_defects,
            "pathcheck_defects": pathcheck_defects, "sast_defects": sast_defects,
            "astlens_defects": astlens_defects, "syntaxlens_defects": syntaxlens_defects,
            "lintlens_advisory": lintlens_advisory,
            "docs_naming_advisory": docs_naming_advisory,
            "docs_clean": docs_clean}
ctxstore.write_artifact_atomic(".atlas", run, "det_evidence.json", evidence)
print(json.dumps({"runcheck_green": evidence["runcheck_green"], "docs_clean": docs_clean,
                  "lint": len(lint_defects), "reqcov": len(reqcoverage_defects),
                  "pathcheck": len(pathcheck_defects), "sast": len(sast_defects),
                  "astlens": len(astlens_defects), "syntaxlens": len(syntaxlens_defects),
                  "lintlens": len(lintlens_advisory), "redgreen": _lens5["redgreen"],
                  "limits": _lens5["limits"]}))
PY
```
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
   python3 - correctness-critic - <<'PY'
   import json, os, sys
   from scripts import ctxstore, review_axis
   run = "$ATLAS_SESSION_ID"
   st = ctxstore.get_state(".atlas", run)
   host_id = None if sys.argv[2] == "-" else sys.argv[2]
   retry = sys.argv[3:] == ["retry"]    # the one sanctioned re-dispatch (Step 3.4)
   try:
       rec = review_axis.record_critic_dispatch(
           ".atlas", run, sys.argv[1], ctxstore.get_refine_passes(".atlas", run),
           host=os.environ.get("ATLAS_HOST", "antigravity"),
           archetype=st.get("archetype", "feature"), host_dispatch_id=host_id, retry=retry)
   except ValueError as exc:
       print("DISPATCH_ID_INVALID: %s" % exc)
       raise SystemExit(2)
   print("CRITIC_DISPATCH_RECORDED " + json.dumps(rec, sort_keys=True))
   PY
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
(invariant 5). It arrives at the interpreter as a **path in `argv`**; the block below contains no
interpolated model text at all, so a critic quoting a `'''` docstring persists normally and a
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
- **(b) Run the block below**, passing that path as the **argument** (the block reads it from
  `sys.argv[1]`; nothing is interpolated into the source). **The scratch path's `<lens>` is the
  ONLY lens-specific token** — change `correctness` in the launch line to this lens and nothing
  else. The block derives the artifact it persists (`critic_correctness.json` /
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
    it takes the same single re-dispatch. When the set cannot be established the block prints
    `LOCATION_CHECK_SKIPPED` and judges the shape only:

```
python3 - "$(python3 -m scripts.scratch .atlas "$ATLAS_SESSION_ID" correctness.raw.json)" <<'PY'
import json, os, pathlib, sys
from scripts import ctxstore, floorsynth, quality, review_axis
run = "$ATLAS_SESSION_ID"
SRC = pathlib.Path(sys.argv[1])       # the critic's text arrives as a PATH, never as source
try:
    # P1: the artifact is the path's <lens>, never a second hand-edited literal
    NAME = review_axis.critic_artifact_from_raw(SRC)
except ValueError as exc:
    print("CRITIC_PATH_INVALID: %s" % exc)
    raise SystemExit(2)

def _no_dupes(pairs):
    seen, out = set(), {}
    for k, v in pairs:
        if k in seen:
            raise ValueError("duplicate key: %s" % k)
        seen.add(k)
        out[k] = v
    return out

try:
    # utf-8-sig: a BOM-prefixed body is honest JSON and must never manufacture a RED.
    # The read is INSIDE the try, so a decode/IO failure lands on the documented
    # CRITIC_INVALID line and the sanctioned re-dispatch -- never a bare traceback.
    RAW = SRC.read_text(encoding="utf-8-sig")
    obj = json.loads(RAW, object_pairs_hook=_no_dupes)
except (OSError, ValueError, TypeError) as exc:
    print("CRITIC_INVALID: %s" % exc)
    raise SystemExit(2)
finally:
    try:
        SRC.unlink()       # a stale scratch file must never be re-read as a fresh lens
    except OSError:
        pass
# H4: a RAW critic may not claim an id the orchestrator synthesizes -- those ids
# are fenced OUT of the coder re-dispatch, so claiming one would delete the
# critic's own CRITICAL from the refine loop. ONLY the orchestrator namespace is
# reserved: `runcheck`/`docs-naming`/`empty-diff`/`out-of-scope:*` stay legal,
# because a critic is handed `runcheck` evidence BY NAME and reserving it would
# burn the one sanctioned re-dispatch on an honest lens.
errors = quality.enforce_critic_schema(
    obj, reserved_ids=floorsynth.ORCHESTRATOR_DEFECT_IDS)
if errors:
    print("CRITIC_SCHEMA_ERRORS: " + json.dumps(errors))
    raise SystemExit(2)
# #69 (e): every defect must open with a file this run changed -- a path the captured
# diff.patch names (the diff the critic was shown), plus the Step-2 pre-build list when
# its baseline stamp matches (quality.changed_path_set). A set that cannot be
# established SKIPS the check, said on its own line; a rejection names only the
# rejected path, never the set.
try:
    _root = (ctxstore.read_artifact(".atlas", run, "review_root") or ".").strip() or "."
except (OSError, ValueError):
    _root = "."
changed = quality.changed_path_set(".atlas", run)
if changed is None:
    print("LOCATION_CHECK_SKIPPED: the run's changed-path set could not be established")
errors = quality.critic_location_errors(obj, changed, os.path.abspath(_root))
if errors:
    print("CRITIC_SCHEMA_ERRORS: " + json.dumps(errors))
    raise SystemExit(2)
# S5: stamp with the current refine pass AFTER validation (orchestrator
# metadata, never part of the validated object -- CF-0). Step 4+5 requires
# the stamp to match the then-current pass, so a clean artifact from an
# earlier pass can never read as a fresh lens.
p = ctxstore.get_refine_passes(".atlas", run)
obj["pass"] = p
# #28: claimed = the axis this critic itself reported, on the dispatch recorded at
# selection; observed = the axis verifier's check against the axis the root assigned,
# on review_axis.current_axis_dispatch_id(...) -- the retry id once a sanctioned
# re-dispatch is recorded, else critic-<axis>-pass-<p>. P1: the lens -> axis map is
# review_axis.LENS_AXIS, in code; the security lens records nothing. The record is
# advisory, so its own refusal never blocks; the lens check below does.
lens_error = review_axis.lens_axis_error(NAME, obj)
try:
    review_axis.record_critic_axis(".atlas", run, NAME, p, obj)
except ValueError as exc:
    print("AXIS_NOT_RECORDED: %s" % exc)
if lens_error:
    # an object whose own axis names another lens is never stored as this lens
    print("CRITIC_LENS_MISMATCH: %s" % lens_error)
    raise SystemExit(2)
ctxstore.write_artifact(".atlas", run, NAME, obj)
print("PERSISTED " + NAME)
PY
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
`selected`/`loaded` rows to the retry id and leaves the original's rows as they are. For those two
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
python3 - <<'PY'
import json
from scripts import ctxstore, difftool, floorsynth, verdict
run = "$ATLAS_SESSION_ID"
st = ctxstore.get_state(".atlas", run)
ev = ctxstore.read_artifact(".atlas", run, "det_evidence.json")
try:
    diff = ctxstore.read_artifact(".atlas", run, "diff.patch")
except Exception:
    diff = ""          # an unreadable diff == no diff == the blocking empty-diff CRITICAL

# Load the three judgment critics. A missing artifact is NOT a clean lens:
# floorsynth.critics_missing_defects synthesizes a BLOCKING defect for each one
# that fails to load, so an undispatched critic can never read as "yes".
critics, loaded_critics = [], []
for name, _dim in floorsynth.CRITIC_ARTIFACTS:
    try:
        critics.append(ctxstore.read_artifact(".atlas", run, name))
        loaded_critics.append(name)
    except Exception:
        pass
loaded_map = dict(zip(loaded_critics, critics))

# script_defects = every deterministic gate() failure condition, synthesized as a
# blocking merged defect so should_refine()/final_status() (which read ONLY the
# merged critic) stay in AGREEMENT with gate(). floorsynth owns this marshalling;
# it is unit-tested over all twelve conditions, and lintlens_advisory is
# DELIBERATELY excluded there (the P3 firewall) so advisory lint can never block.
script_defects = floorsynth.script_defects_from(ev)
script_defects += floorsynth.synth_runcheck(ev.get("runcheck", {}), ev.get("verify_cmd", ""))
script_defects += floorsynth.synth_docs(ev.get("docs_clean", True))
script_defects += floorsynth.empty_diff_defect(diff)
script_defects += floorsynth.critics_missing_defects(loaded_critics)
# S5: artifact currency. A critic artifact stamped for an earlier refine pass
# is NOT a fresh lens (existence was never freshness); one blocking CRITICAL
# per stale artifact. Unstamped == stale, except at pass 0 (upgrade-resume).
current_pass = ctxstore.get_refine_passes(".atlas", run)
script_defects += floorsynth.critics_stale_defects(loaded_map, current_pass)
# S4: a critic's judgment reaches the gate ONLY through defects[]. One blocking
# HIGH per critic that reports dimensions[d]=="no" or verdict=="FAIL" WITHOUT a
# corresponding blocking defect -- a dissent in prose can never merge as "yes".
script_defects += floorsynth.dimension_dissent_defects(loaded_map)
# R3: the reviewed tree must equal the executed tree. One blocking HIGH per file
# changed OUTSIDE scope_paths (machine-derived path list, never patch bytes), so a
# change beyond the lenses' scope-restricted diff can no longer hide. Gated on a
# git tree with a resolvable baseline -- elsewhere (non-git tarball, no baseline)
# the fold contributes [] rather than flagging every pre-existing file. NOTE the
# adjudicated honest-false-positive: an untracked-at-baseline file outside scope
# fires too (git cannot timestamp untracked files) -- that is intended (it is
# unreviewed executed surface; the human gate resolves it), and the fix forbids
# deleting a pre-existing file.
review_root = (ctxstore.read_artifact(".atlas", run, "review_root") or ".").strip() or "."
baseline = (st.get("baseline_sha") or "").strip()
# R1: READ the list Step 2 took BEFORE the build; never re-derive it here. Re-deriving at
# this point attributes every file the build wrote to the coder. If the artifact is absent
# (an older run, or a crash between Step 2 and here) fall back to re-deriving -- that is
# exactly today's behaviour, so the degraded path is never WORSE than before. It must never
# fall back to [], which would silently disable the S3(a) control and open a false green.
#
# THE STAMP IS THE LOAD-BEARING PART. These bytes were written before the target's build ran
# and are read after it. A stale artifact lists FEWER paths than reality, so consuming one
# would make out_of_scope_defects MISS a real out-of-scope change -- a FALSE GREEN, the one
# direction this project never accepts. So the artifact is honoured only when it is the
# expected shape AND its baseline is the baseline this fold is judging; anything else
# re-derives.
# The acceptance rule is difftool.pre_build_paths -- the one rule the Step-3.4 location
# check applies to the same artifact.
try:
    _art = ctxstore.read_artifact(".atlas", run, "full_paths.json")
except Exception:
    _art = None
_pre_build_paths = difftool.pre_build_paths(_art, baseline)
if _pre_build_paths is None and _art is not None:
    print("R1_STAMP_REJECTED: artifact does not match baseline %r -- re-deriving" % baseline)
full_paths = _pre_build_paths if _pre_build_paths is not None \
    else (difftool.change_paths(baseline, review_root)
          if difftool.git_tree_has_baseline(review_root, baseline) else [])
script_defects += floorsynth.out_of_scope_defects(full_paths, st["scope_paths"])

merged, schema_errors = floorsynth.merge_and_validate(critics, script_defects)

# gate() reads these EXACT keys (verdict.gate): runcheck, schema_errors, lint_defects,
# reqcoverage_defects, pathcheck_defects, docs_clean. This is the full PASS bar.
# lintlens_advisory is deliberately ABSENT -- the pure gate stays blind to it.
gate_results = {"runcheck": ev.get("runcheck") or {}, "schema_errors": schema_errors,
                "lint_defects": ev.get("lint_defects", []),
                "reqcoverage_defects": ev.get("reqcoverage_defects", []),
                "pathcheck_defects": ev.get("pathcheck_defects", []),
                "docs_clean": ev.get("docs_clean", True)}
status = verdict.gate(merged, gate_results)                 # PURE -- "OK" | "UNVERIFIED"
ctxstore.write_artifact(".atlas", run, "merged_critic.json", merged)
ctxstore.write_artifact(".atlas", run, "gate_results.json", gate_results)
blocking = [d for d in merged["defects"] if d.get("severity") in ("CRITICAL", "HIGH")]

# ATLAS-CHECKPOINT-CARRIER: VERIFIED
# B10: VERIFIED is recorded HERE, in the process that just computed the gate, with exactly
# that verdict -- never by a separate step a root can skip or reorder (measured on OpenCode:
# CODED -> REFINE with no VERIFIED). Only a passing VERIFIED is a green checkpoint;
# checkpoint.updates never raises and needs no git identity, and None is simply omitted.
# Re-running this block for the same pass AND the same diff.patch (a sanctioned critic
# re-dispatch) appends no second log line: state takes the new verdict's checkpoint (a
# non-OK re-run drops the green ref it superseded) and hooks.jsonl a stage_repeat event;
# the log line keeps the first run's verdict. A new diff appends (RunLedger.transition).
from scripts import checkpoint
upd = checkpoint.updates(".atlas", run, "VERIFIED") if status == "OK" else None
ctxstore.advance(".atlas", run, "VERIFIED", verdict=status, updates=upd)
print(json.dumps({"provisional_status": status, "schema_errors": schema_errors,
                  "critics_loaded": "%d/3" % len(loaded_critics), "blocking": blocking,
                  "verified_recorded": True,
                  "checkpoint": ((upd or {}).get("checkpoints") or {}).get("VERIFIED")}))
PY
```
This block **records VERIFIED itself** (its last lines) with the verdict it just computed, and
the green checkpoint when that verdict is `OK` — there is no separate VERIFIED step to run. What
it writes, in order: `.atlas/<run_id>/merged_critic.json` and `.atlas/<run_id>/gate_results.json`, then the VERIFIED advance
(`.atlas/<run_id>/log.jsonl` line, then the `.atlas/<run_id>/hooks.jsonl` event, then `.atlas/<run_id>/state.json`). If it fails before the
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

