# The honest-RED workstream — what is measured, what is decided, and what is left

> **Read this before touching `floorsynth.out_of_scope_defects`, `scripts/difftool.py`, or the
> PRE-CODE gate in `skills/atlas/SKILL.md`.** It supersedes the framing in
> `docs/superpowers/plans/2026-07-27-h2-dirty-tree-plan.md`, which remains valid as a *design* for
> one half of the problem but was written before the measurements in §2 and §3 existed.

**State (2026-07-27; corrected twice on 2026-07-30):** branch `fix/v154-judgment-round1` · `make ci`
EXIT 0.

**Build status — read this before trusting any section below.** Three fixes were built as the
v1.5.4 candidate and put through two blind judges on an immutable target. The judgment was
**ESCALATED**, and the disposition is:

| | |
|---|---|
| **R1** (§2) | **BUILT and KEPT.** The ordering is right. Its `CLOSED` claim is retracted — see the correction at the head of §2. |
| **S3** (§4) | **BUILT, then REVERTED.** The mechanism recorded the human's approval with an out-of-order `advance(…,"TRIAGED",…)`, producing two illegal adjacencies and a blocking `stale-verdict` CRITICAL on *every honest interactive run* — the exact anti-pattern `skills/atlas/SKILL.md:1123-1127` already forbids. The **inversion** S3 argues for is correct and stands; the implementation does not. |
| **H2** (§3) | **BUILT, then REVERTED.** It rested on S3's reachability claim, and the *Adjust scope* remedy it advertised to the human is inert: `scope_paths` has no writer after `ctxstore.init_run`. §3's own item **H-d** had already recorded and rejected this. |

Full findings, with the executed proofs:
[the v1.5.4 frozen judgment ledger](2026-07-30-v154-judgment-ledger.md).

---

## 0. The one-paragraph summary

`floorsynth.out_of_scope_defects` asks *"what differs from the baseline commit?"* when what it wants
to know is *"what did the coder change outside scope?"*. Those two questions differ by exactly two
populations: **pre-existing user dirt (H2)** and **build output the verification run itself writes
(R1)**. Both are honest REDs — the failure this project's governing rule calls *worse than the bug it
closes*. Neither is closed. A third finding (§4) is independent of both and may be more urgent than
either.

> **AMENDED 2026-07-30.** This paragraph used to assert *"R1 is the larger of the two"*. That rested
> on the 7-defect figure §2 has now withdrawn, and **the ranking does not survive the correction**:
> both populations require a narrow `scope_paths`, and which one bites more often depends on facts
> nobody here has measured — how often a user's tree is dirty versus how often a project's build
> rewrites a tracked file. **No ordering between H2 and R1 is claimed.** §6 still lists R1 first,
> now on the grounds that its remedy is far cheaper and shares §5's decision, not on frequency.

---

## 1. The governing rule, restated because everything here is measured against it

> **A fix that manufactures a RED on an honest repository is worse than the bug it closes.**

And the constraint that bounds every remedy:

> **THE ONE GUARANTEE — never report a green that cannot be substantiated.**

The predicate exists to close **S3(a)**: `diff.patch` is scope-restricted and feeds every lens, but
`runcheck` executes the **whole tree**, so a change outside `scope_paths` — including deleting the
very test that would catch the bug — is executed but unreviewed. **Do not delete this predicate.**

---

## 2. R1 — the run's own build output. **NARROWED on pass 1, still OPEN on refine passes.**

> **CORRECTED AGAIN 2026-07-30, after the v1.5.4 dual judgment.** This heading previously read
> **CLOSED**. Both judges rejected that, and they are right. The capture is "pre-build" only
> relative to the CURRENT pass's `runcheck`. On a REFINE re-dispatch the loop re-enters CODED and
> then VERIFIED, so pass 2's Step-2 capture is taken **after pass 1's build already wrote into
> `review_root`** — the rewritten lockfile, the un-gitignored junit XML, the committed codegen are
> all still in pass 2's "pre-build" list. So every run that refines at least once — i.e. every run
> that found a real defect — retains the manufactured, unresolvable RED. The change strictly
> narrows the window and never worsens it, but *closed* was an overclaim of exactly the kind the
> previous release had to correct. Full ledger:
> `docs/superpowers/plans/2026-07-30-v154-judgment-ledger.md` (F-5).

**CORRECTED 2026-07-30 — the first version of this section overstated the blast radius, and
both blind judges caught it independently.** It reported *"7 blocking HIGH"* from a list including
coverage.xml, build.log and .env. That figure was obtained by calling `out_of_scope_defects`
with a **constructed path list**, bypassing `difftool.change_paths` — which is exactly the weakness
§7 already named as the weakest link here. Going through the real function changes the answer:
`change_paths`' untracked channel is `git ls-files --others --exclude-standard`, which **honours
`.gitignore`**, so in any project that ignores its build output those names never reach the lens.

**Re-measured end to end** on a git repo whose `.gitignore` lists coverage.xml, build.log, .env,
with a build that writes all three, adds a non-ignored junit-results.xml, and rewrites the tracked
package-lock.json:

```
difftool.change_paths(baseline, tree)  ->  ['junit-results.xml', 'package-lock.json']
out_of_scope_defects(those, ['src'])   ->  2 blocking HIGH
```

**So R1 is real but narrower than claimed.** What genuinely fires is (a) **tracked files the build
rewrites** — package-lock.json, poetry.lock, *.snap, committed codegen — which the
`git diff --name-only` channel reports regardless of any ignore rule, and (b) new files the project
does not ignore. `floorsynth._is_residue` returns **False** for all of those.

**The mechanism, verified by line number:** `runcheck.run` executes `verify_cmd` at
`skills/atlas/SKILL.md:666`; `difftool.change_paths` re-derives the changed-path list at
`skills/atlas/SKILL.md:906` — **240 lines later**. Everything the build writes is therefore captured
and attributed to the coder. **The coder cannot resolve it**, because it did not create those files
and the fix text (correctly, per H2's interim) forbids touching files it did not author.

**A narrow `scope_paths` is the documented normal usage** — `README.md`'s own first example is
`scope: api/pagination.py`. So this is the main path, not an edge case.

### 2a. The 0-of-12 fire count is a false comfort, and this is the most important measurement here

The 12-run dogfood corpus shows `out-of-scope` firing **0 times**. That number is worthless:

| | |
|---|---|
| runs whose `scope_paths` was narrow | **12 of 12** (file-level in every run; zero used `["."]`) |
| the only real out-of-scope change that occurred | `__pycache__/*.pyc`, from the run's **own** `runcheck` |
| replay with `_is_residue` stubbed to `False` | **22 defects — 2 in every one of 11 evaluable runs** |

**The predicate's scoping logic has never been exercised.** What holds it silent is a hard-coded
14-entry residue list (`floorsynth._RESIDUE_SEGMENTS`) — a **denylist against an open world**. Every
language or tool whose build writes something not on that list is a new manufactured RED.

**The single fire anywhere in the corpus** is `tests/corpus/dirty/changelog-50-57`, a hand-built
fixture that depicts H2. `grep -rl "out-of-scope" tests/corpus/` finds nothing in any recorded run.

---

## 3. H2 — pre-existing user dirt. Designed, NOT built. Deliberately deferred.

**Verified live:**

```
out_of_scope_defects(['notes.txt','data.csv','docs/x.md','scripts/a.py'], ['scripts'])
  ->  3 blocking HIGH   on notes.txt, data.csv, docs/x.md
```

The user's own untracked notes and edited docs fire the lens, both refine passes burn, and the run
ends `UNVERIFIED` on a tree where nobody did anything wrong.

**A full design exists** at `docs/superpowers/plans/2026-07-27-h2-dirty-tree-plan.md` (1,276 lines,
commit `554b63a`): a content-and-mode pre-coder snapshot (**scripts/presnap.py (to be created)**) used
as an **input filter** on the existing predicate. It was produced by a 14-agent panel and challenged
by this project's own six lenses; **15 CRITICAL and 26 HIGH were folded, and three of four candidate
designs were rejected outright.** Read it before re-opening the topic — it will save re-deriving.

### 3a. Why it is DEFERRED rather than built

1. **It is the more expensive remedy, not the more valuable one.** H2 has **zero measured
   exposures** in 12 real runs. R1's replay figure (11 of 11, with `_is_residue` stubbed) measures
   the denylist's load, not R1's real-world rate. **Neither number ranks the two against each
   other** — see the §0 amendment.
2. **It pays with a trusted input that cannot be authenticated.** Measured by the panel: `id -u` is
   `0`, the coder carries `Bash`+`Write`+`Edit`, and path confinement in this system is **prose
   only** — from inside the isolated worktree, `echo … > ../snapshot.json` returns `rc=0`.
   **There is no directory on this machine the coder cannot write.** A key store would be required
   for a real MAC and none can exist at uid 0. The plan states this honestly as residual **R3** and
   says **T4-F8 is NOT closed**.
3. ~~**The plan itself names a cheaper competitor and says to prefer it** — demoting the predicate
   from blocking to coverage closes H2 *and* R1 by **removing** a blocking condition, which is the
   safe direction under this project's own measured diagnosis.~~
   **FALSIFIED 2026-09-12 (A6). Demotion is DO-NOT-BUILD.** See §3b immediately below.

### 3b. The demotion this document used to prefer is a FALSE GREEN — measured twice

> **Correction, 2026-09-12 (A6).** §3a item 3 above recommended demoting `out_of_scope_defects`
> from blocking to "coverage", calling it *"the safe direction under this project's own measured
> diagnosis."* **That sentence was false when written.** It is struck above rather than deleted,
> because deleting it would hide that the project once preferred it. What follows is the evidence.

**One character produces the false green.** `scripts/floorsynth.py:336`, `"HIGH"` → `"MEDIUM"`.
Scenario: the coder changes `src/app.py` and **deletes** the out-of-scope `tests/test_guard.py`,
every other lens clean.

```
severity HIGH    →  merged FAIL   gate UNVERIFIED
severity MEDIUM  →  merged OK     gate OK            ← FALSE GREEN
```

Recorded in the 2026-07-31 sweep and **re-executed independently at HEAD on 2026-09-12** against
`verdict.merge` / `verdict.gate`, reproducing byte for byte. The deletion is invisible to every
other lens, because `diff.patch` is scope-restricted — which is precisely the S3(a) hole this
predicate exists to close.

**And demotion saves nothing, in either direction.** Both halves measured at HEAD:

- **It does not save a refine pass.** Out-of-scope ids carry `category: "CORRECTNESS"`, and V7
  (`skills/atlas/SKILL.md:1142-1143`) forces at least one refine pass on *any* CORRECTNESS or
  SECURITY defect **at any severity**. A MEDIUM costs the same pass a HIGH does.
- **It does not buy coverage.** The human gate filters to blocking severities only
  (`skills/atlas/SKILL.md:1112`: `severity in ("CRITICAL", "HIGH")`). A demoted defect is seen by
  **nobody**. **"Demote to coverage" is a misnomer: there is no coverage surface to demote to.**

So the trade was never cheap-for-safe. It was **a false green for nothing**, and this document
recommended it.

**Blocks any future H2 proposal.** Anyone reopening that conversation must start here.

### 3c. Two further candidates, recorded as DO-NOT-BUILD rather than dropped

- **Path-only subtraction** — measured false green when a coder edits a file the user had already
  dirtied. Not a narrower version of the remedy; a different hole.
- **Residue-widening** — structurally unable to reach a top-level scratch file, and where it *does*
  apply it deletes true positives. **An R1 lever, not an H2 lever**; listing it under H2 was a
  category error.

### 3d. The uncapped arity, recorded because nothing else records it

`safewrap.coder_redispatch_packet` applies **no cap**, and growth is linear in the defect count.
Measured at HEAD 2026-09-12 with short synthetic fix strings:

```
  1 defect  →    683 chars packet  (   40 chars fix_instructions)
500 defects →  21,533 chars packet (20,890 chars fix_instructions)
```

**The 2026-07-31 sweep recorded 207,780 characters for the same 500-file case. That figure did not
reproduce here** — a ~10× gap explained by the length of the `fix` strings each measurement used,
since the packet is linear in them. The **structural** claim is what survives re-execution and what
this record now asserts: *there is no cap, and the trusted `fix_instructions` surface grows without
bound with the number of dirty files.* The sweep's specific number is reported as **its** measurement
with **its** inputs, not re-verified here.

That is not an argument for demotion — see §3b — but it is a real, unbounded input surface no gate
bounds, and it belongs in the record next to the remedy it tempts.

### 3e. A THIRD honest-RED source

H2 and R1 were treated as the two sources of an honest RED. There is a third: the **`docs-naming`
trap** (`check_artifact_naming` / `inventory-drift` reaching `docs_clean`, a gate key). It fired
against this very programme on 2026-09-12 — a new plan document, unlinked, turned `make ci` red.
Any accounting of honest-RED sources that names only two is incomplete.

**Revisit condition:** build it if H2 is observed on a real run, or if §5's storage question is
settled for another reason and the marginal cost drops.

---

## 4. S3 — the run mode is UNDEFINED. **BLOCKED ON H2. v2 WITHDRAWN 2026-07-30.**

> **Two attempts, both dead. Read
> [the S3 v2 challenge ledger](2026-07-30-s3v2-challenge-ledger.md) before writing a third.**
>
> **v1** was built and reverted: it recorded the approval with an out-of-order
> `advance(…,"TRIAGED",…)`, manufacturing a blocking `stale-verdict` CRITICAL on every honest
> interactive run.
>
> **v2** never left the page. A 6-lens challenge run *before* any code was written returned four
> independent BLOCKERs and one `DO_NOT_BUILD`. Its premise is false on the shipped runtime:
> `kimi -p` forces `permission: "auto"` and installs a null question handler, so
> `AskUserQuestion` **never errors** — it returns either *"make a reasonable decision and continue
> without asking the user"* or a success payload claiming a **User** dismissed it. Branching on
> *"did an answer come back?"* would therefore hand **every** headless run the real tree,
> deterministically. `references/live-validation.md:34` already recorded this from a measured live
> run; `references/kimi-runtime.md:79` and `bench/runner.py:93` assert the opposite. **That
> three-way contradiction is now its own work item.**
>
> **THE ORDERING IN §6 WAS WRONG: S3 must not land before H2.** Measured on one git fixture with
> two ordinary untracked files — `review_root='.'` yields **2 blocking HIGH → UNVERIFIED**, the
> isolated worktree yields **0**. Making the interactive arm deterministic routes ~100% of
> answered runs into that lane, where improvisation sends only 4 of 12 today. It authors no new
> emitter; it makes an existing one fire — the exact pattern the v1.5.4 ledger named as the
> hazard, which v2 cited as its defence.
>
> **A third attempt starts from the work item as recorded at §6, not from re-keying the gate:**
> *name the auto-permission mode and make the mode deterministic.* All four observed
> `review_root="."` runs were auto-permission — a lane the SKILL does not name, since its branch
> is a binary Interactive/Headless and auto is neither.

**Measured:** the word `dirty` appears **0 times** in `skills/atlas/SKILL.md`. There is no
`git status` anywhere in the PRE-CODE gate. **The gate never consults tree state at all**, and the
Interactive arm sets `review_root = "."` **unconditionally**. So there is no partial mitigation for
H2 to subtract — what is left of H2 is all of it.

Worse: **all four `review_root="."` runs were auto-permission mode**, which `skills/atlas/SKILL.md`
does not name — its branch at `:423-443` is a binary Interactive/Headless, and auto is neither. The
orchestrator improvised, and in `before-t3-b` it **reasoned its way to an isolated worktree and then
reversed to `"."` three paragraphs later, within one run**.

**Consequence: which mode atlas runs in is non-deterministic.** That is a SKILL under-specification,
independent of H2, and it changes H2's reachable surface without anyone choosing it. The
investigating agent called it *"arguably more urgent"* than H2. **No snapshot fixes this.**

---

## 5. The storage question — the fork both remedies share

The obvious cheap fix for R1 is to **derive the changed-path list before the build instead of after**:
`difftool.capture_full` already runs at `skills/atlas/SKILL.md:576`, *before* `runcheck` at `:602`.

**But it cannot simply be moved, and the reason is structural.** Verified by locating the heredoc
boundaries: `:576` lives in the Python block spanning `skills/atlas/SKILL.md:539-599`, and `:906`
lives in the block beginning at `skills/atlas/SKILL.md:853`. **They are separate processes.** A
pre-build path list therefore has to be *persisted*, and in the `review_root="."` lane `.atlas/` is
inside the coder's writable root — the same T4-F8 exposure that made the naive H2 snapshot produce a
demonstrated silent false GREEN.

**So R1's cheap fix and H2's expensive fix converge on one decision: where does pre-coder /
pre-build state live?** The H2 panel's answer, reached independently and worth reusing:

> `${KIMI_CODE_HOME:-$HOME/.kimi-code}/atlas-runs/wd_<sha256(realpath review_root)[:12]>/<run_id>/`

This is a **reuse, not an invention** — `PLAN.md` OD-3 already sanctions that base and naming, and
real run ledgers already exist under `/root/.kimi-code/atlas-runs/`. It is outside the reviewed tree
in **both** lanes, is never named in the coder's packet, and cannot dirty `git status` or fire the
lens on itself. It does **not** make tampering impossible (nothing can, at uid 0) — it makes it
require a deliberate escape from `review_root` rather than a permitted write.

**Whatever is chosen, the failure direction must be pinned to today's RED, never to GREEN:** an
absent, unreadable, stale or mismatched record must fall back to current behaviour.

---

## 6. What is left to do, in the order the evidence supports

| # | Item | Size | Why this order |
|---|---|---|---|
| ~~1~~ | ~~**Settle §5**~~ **MOOT for R1** — the Step-2 block runs `change_paths` and `runcheck` in ONE process, so the list never crosses a trust boundary. Still open for H2, which needs pre-CODER state | small, design | Was thought to block both; blocks only H2 |
| ~~2~~ | ~~**R1** — derive the changed-path list **before** `runcheck`~~ **DONE** — taken in the Step-2 block, before the build, in the SAME process, so §5's storage question never arose | small | Cheapest remedy of the three, shares item 1's decision, and removes most of the denylist's load. **Not** ranked first on frequency — see the §0 amendment |
| **3** | **S3** — name the auto-permission mode in `skills/atlas/SKILL.md` and make the mode deterministic | small–medium | Independent of both; today the run mode is decided by improvisation |
| **4** | **`_RESIDUE_SEGMENTS`** — reconsider once §2 lands; much of its load disappears | small | It is a denylist against an open world and should not be the thing holding the predicate silent |
| **5** | **H2** — build `docs/superpowers/plans/2026-07-27-h2-dirty-tree-plan.md` **only** if its revisit condition (§3a) is met | large | Smaller half; forgeable trusted input; plan preserved either way |

**Not on this list, deliberately:** deleting or wholesale-demoting the predicate. It is the cheapest
option and it is named in §3a as the plan's own preferred competitor, but it trades toward a false
GREEN and that decision belongs to the owner, not to a work item.

---

## 7. What would make this document wrong

- **~~If R1's 7-defect result does not reproduce…~~ IT DID NOT, and §2 is corrected.** This section
  named that figure as the weakest link because it came from a constructed path list rather than an
  end-to-end run. A dual blind review found the same thing independently, and re-measuring through
  `difftool.change_paths` gave **2**, not 7 — `--exclude-standard` honours `.gitignore`. R1 stays on
  the list because the tracked-file half is untouched by any ignore rule, but it is a narrower
  problem than this document first claimed. **The falsification worked; the claim was wrong; the
  record is amended rather than defended.**
- **If H2 is observed firing on a real user run**, §3a's deferral is wrong and item 5 moves up.
- **If the 12-run corpus is a poor proxy** — and it is: 3 tiny tasks, 1 repository, 1 model, one
  afternoon, and `tests/corpus/` records **terminal evaluations only** — then every frequency claim
  here is bounded in neither direction. Nothing in §2 or §3 rests on frequency; both rest on
  mechanism and severity.
