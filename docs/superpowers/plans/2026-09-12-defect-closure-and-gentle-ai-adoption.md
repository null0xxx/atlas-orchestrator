# Defect closure and the gentle-ai adoption — ordered programme

> **Status: CHALLENGED 2026-09-12 — PROCEED_WITH_CHANGES, and the changes are applied below.**
> Six isolated lenses attacked this plan before a line of it was executed. None returned
> `DO_NOT_BUILD` for the programme; **one returned `DO_NOT_BUILD` for a single item (G3)**, and four
> of the plan's own factual claims were measured false. Everything the challenge found is in §7,
> including what it refuted. Original status note, kept for the record:
>
> > **DRAFT, awaiting its 6-lens challenge.** Per the S3 v2 precedent
> (`2026-07-30-s3v2-challenge-ledger.md`), a plan is challenged *before* a line is written, and
> `DO_NOT_BUILD` is a legitimate outcome. Nothing here is authorised until §7 is filled in.

Written 2026-09-12, at `v3.1.0`. Baseline re-executed at HEAD:

```
clean-env `make ci`                     → 2182 tests, 1 failure (host-dependent pipefail)
make check-open-defects                 → 16 item(s), 16 still open
python3 scripts/skillextract.py --verify → VERIFY ok skills=114 files=657
```

> **This block was wrong when first written and the challenge caught it.** It claimed *2180 tests,
> 1 failure*; the tree had **2182 and 3** — and two of the three were caused by **this document's own
> existence**: unlinked, it tripped `inventory-drift`, which in turn moved the tracked-doc count
> `AGENTS.md` pins. A plan whose header block was never executed verbatim (`-v` is not a
> `skillextract` flag) is a plan asserting numbers it did not measure. Both CI failures are fixed;
> the numbers above are re-executed.

---

## 1. The organising finding

This project does not have a defect *discovery* problem. It has a defect **visibility** problem.

A 13-agent sweep on 2026-07-31 produced 63 findings, refuted 24 of them adversarially, and collapsed
the 39 survivors into nine buildable units. **A1 was completed. A2–A9 have sat "ready" ever since** —
analysed, planned, risk-assessed, never executed — because the work pivoted to the Kimi → Claude Code
migration and nothing carried the remainder forward. A second document holds D1–D7 — **and the challenge measured that all seven are ALREADY IMPLEMENTED
at HEAD.** `os.replace` is in `skillregistry.py`, `_MIN_SIGNAL_LEN = 2` is defined, `_is_safe_entry`
rejects empty parts, the dead `out_name` parameter is gone. The D register is a list of finished work
nobody marked finished — the same visibility failure, one layer deeper. **R-4 as originally written
would have re-implemented seven completed items.**

Neither list was counted by anything. Neither would have grown visibly. **An item nobody counts is an
item nobody closes**, and that is the mechanism this programme exists to break, not the individual
defects.

## 2. Root cause, sharpened

The proximate cause is a pivot that dropped its tail. The structural cause is that **this repository
had no way to express "known, tolerated, and must not get worse."** Its gates are binary: a check
passes or it fails. There is no third state, so open work has nowhere to live except prose — and
prose is exactly what this project's own history shows drifting from code, repeatedly (H2's inert
`Adjust scope` remedy, advertised at four sites and live since v1.5.3.1; the four v1.5.2.1
documentation fictions; the retracted "migration complete" claim).

`make check-open-defects` (v3.1.0) supplies the missing third state. This programme is what it is
*for*.

## 3. Constraints and non-goals

**Constraints — inherited, not negotiable here.**

- **No LLM computes pass/fail.** `verdict.merge`/`gate` are FROZEN. Nothing in this plan may put a
  model in the gating path.
- **Dated documents are immutable.** `docs/superpowers/plans/**` written at a point in time must go
  on naming what they named. This is why the ratchet's state lives in `.open-defects-baseline.txt`
  and a dated plan supplies only an item's identity — see §4, R-0.
- **Vendored skill bytes are anchored.** Any `skills/<name>/` edit re-anchors the manifest and is a
  local patch a re-import will clobber.
- **Stdlib-only Python.** No new runtime dependency may enter the plugin.
- **Stage before CI.** The residue gates read `git ls-files`; an unstaged file is invisible to them.

**Non-goals, stated so they are not silently assumed.**

- The blueprint audit's remaining PARTIAL/NOT DONE rows (30 + 39, an unknown number already closed)
  are **out of scope**. "Most closed" is not a measurement, and folding an unmeasured population into
  this plan would reproduce the exact failure of 2026-07-31. Measuring it is the *next* programme.
- "Zero defects" is not the goal and is not claimable. **Nor is "zero declared-open items, with the
  ratchet as the proof"** — that was this plan's original wording and the challenge falsified it two
  ways. First, `sed -i 's/\topen\t/\tclosed\t/'` over the frozen baseline printed *"0 still open"*,
  exit 0, suite green: the terminal state was one `sed` away, so the ratchet proved nothing about
  closure. Fixed — `closed` now requires `closed:<git-sha>` whose commit resolves and names the item.
  Second, the ratchet's denominator reads two markdown tables and **structurally cannot see** R1–R5,
  `AGENTS.md`'s four pending decisions, or this plan's own G1–G3. Closing all sixteen counted items
  would print "0 still open" while at least a dozen declared-open items remained.
  **The honest goal: every item the ratchet counts is closed with a resolving receipt, and the
  ratchet's denominator is expanded to cover the registries it currently cannot see.** The second
  half is now item **R-6**.

## 4. The register

Order within a tier is by dependency, not by importance.

### R-0 — done, recorded here because the rest depends on it

| | Item | State |
|---|---|---|
| ✅ | Open-defect ratchet + `make check-open-defects` + `.open-defects-baseline.txt` | `v3.1.0` |
| ✅ | Ratchet state moved out of the dated documents (identity from the doc, state in the baseline) | `v3.1.0` |

### R-1 — re-verification (blocks everything below)

The A/D analysis is **six weeks old**; its own baseline recorded 1722 tests where HEAD has 2180. A
migration, a rename, a model-tier change and four vendored-skill patches have landed since. Some
items are likely already fixed, some may have multiplied, some may no longer exist.

| | Item | Method |
|---|---|---|
| ☐ | **V1** — re-run each item's recorded proof | cheap filter; a proof that now passes means *fixed or changed*, not *was wrong* |
| ☐ | **V2** — independently re-derive every survivor | expensive confirmation, only for what V1 leaves standing |

Two stages on purpose: the same investigator → adversarial-refuter shape the 2026-07-31 sweep used.
**No item is executed before it has survived V2.**

### R-2 — the evidence-integrity items (highest value)

These three are first because they are the ones where **the system lies to its own agents**.

| | Item | Why first |
|---|---|---|
| ✅ | **A5** — the two fictions a SUBAGENT reads — CLOSED `f5a1bfa73170` | a fiction in a role body is read by the coder/critic *as an instruction*; `test_doc_fictions.py` already establishes that class as non-cosmetic |
| ✅ | **A6** — correct the falsified records — CLOSED | marked HIGHEST-VALUE in its source; falsified records poison every later audit that reads them |
| ☐ | **A7** — the vacuous pins | a pin that pins nothing is a gate we *trust* and that *cannot fire*; until this is closed, every other gate's evidence is weaker than it appears |

### R-3 — the coupled and the structural

| | Item | Note |
|---|---|---|
| ☐ | **A3** — the single `floorsynth.py` commit | governed by the content-sha + ten absolute line numbers coupling; **one line-count-preserving commit, or regenerate fixtures programmatically** |
| ☐ | **A4** — the OUTPUT-gate honesty unit | depends on A3 |
| ☐ | **A2** — `atlas-resume` trailing-REFINE exception | independent |
| ☐ | **A8** — documentation drift | independent |
| ☐ | **A9** — the unmatched-answer arm | **needs one owner decision** — see §6 |

### R-4 — the mechanical set — **REWRITTEN BY THE CHALLENGE**

| | Item |
|---|---|
| ✅ | **D1–D7 — VERIFIED ALREADY DONE, closed `f5a1bfa73170`.** The challenge measured all seven as already present at HEAD. The work here is to confirm each against its stated fix, then close it with a receipt. If any is genuinely absent, it re-enters as ordinary work |

Originally listed as seven fixes and scheduled last. That was wrong in both respects: the work does
not exist, and confirming it is the cheapest way to move the counter honestly.

### R-6 — the ratchet's denominator — **ADDED BY THE CHALLENGE**

| | Item |
|---|---|
| ☐ | **DEN-1** — the ratchet sees two markdown tables. Extend it to the registries it cannot: R1–R5 and C1–C4 in the sweep document, `AGENTS.md`'s pending decisions, and this plan's own G-series. Until then "0 still open" is a statement about the denominator, not the repository |

### R-5 — the remaining gentle-ai adoptions

| | Item | Shape |
|---|---|---|
| ⚠️ | **G1** — OUTPUT completion-receipt | **JUSTIFICATION PARTLY FALSIFIED — re-derive before building.** The *sequence* claim verifies (`SKILL.md:1302` advance, `:1304` print), but the defect quoted as motivation is recorded **closed at both layers in v1.5.2.1**. A real hole may remain; this plan no longer asserts one. G1 does not proceed until the residual gap is stated in its own evidence |
| ☐ | **G2** — claim-binding ratchet | the class neither `test_skill_symbol_resolution.py` (name+arity of *script calls*) nor `test_doc_fictions.py` (four *specific* fictions) covers: prose that promises a **capability or remedy** with no implementation. This is the H2 class. Port gentle-ai's `guard:population` shape — declaration at the claim, AST/symbol-bound, frozen in a baseline, failing in both directions |
| ⛔ | **G3** — engram as optional memory | **`DO_NOT_BUILD` as specified — SECURITY lens, and I verified it.** The fence *"never in the gate"* is false on the shipped runtime. GROUNDING's own artifact `context.json` is consumed by `pathcheck.cross_check(diff, ctx, review_root)` (`SKILL.md:843`), whose `pathcheck_defects` is one of the keys `verdict.gate` reads — `scripts/verdict.py:139` returns `UNVERIFIED` on it. **The fence was scoped by STAGE; the hazard is scoped by SINK.** Cross-session, unversioned, attacker-influenceable text would reach an authoritative gate. Any revival must fence by sink, and must answer the write half separately: an unbounded egress channel into a store whose own docs say its scope *"is not a privacy boundary"* |

## 5. Order of work

```
R-1 (V1 → V2)  ──▶  R-2 (A5, A6, A7)  ──▶  R-3 (A3 → A4; A2, A8 parallel; A9 after §6)
                                       ──▶  R-4 (D1–D7)
G1 ──────────── independent of the A/D series, may run in parallel
G2, G3 ──────── after R-2: both add surface, and adding surface while the
                evidence-integrity items are open is how 2026-07-31 happened
```

## 6. Owner decisions — with a recommendation, as the local standard requires

| # | Decision | Recommendation |
|---|---|---|
| **D-a** | **A9's unmatched-answer arm** — its source marks it NEEDS ONE DECISION | Read A9 in full during R-1 and bring the decision back with evidence rather than pre-committing here |
| **D-b** | **G3 (engram) scope** — read-only, or read + write | Read + write, strictly fenced as in R-5. The write is the half that compounds; the fence is what keeps it out of the gate |
| **D-c** | **Does closing an item require its own atlas run?** | No for D1–D7 (mechanical, local). **Yes for A3/A4** (they touch the floor synthesis and the OUTPUT gate) |
| **D-d** | **What happens if V1+V2 refute an item?** | Mark it `refuted` in the baseline, not `closed` — the distinction is the record. A refuted item means the 2026-07-31 sweep was wrong there, which is itself a finding |

## 7. What the challenge killed — recorded, not dropped

Six isolated lenses, 2026-09-12, against this document at `3b2d414`. Verdicts: six
`PROCEED_WITH_CHANGES`, **one item-level `DO_NOT_BUILD`**. Every finding below was independently
re-executed by the author before being accepted; nothing here is taken on a lens's word.

### Killed outright

| Item | Killed by | Why |
|---|---|---|
| **G3 — engram at GROUNDING** | SECURITY | `context.json` → `pathcheck.cross_check` → `pathcheck_defects` → `verdict.gate` → `UNVERIFIED`. The stage fence does not reach the sink. **Re-executed and confirmed: `SKILL.md:843`, `verdict.py:139`** |
| **R-4 as seven fixes** | CORRECTNESS | all seven D items already implemented at HEAD. **Re-executed: `os.replace`, `_MIN_SIGNAL_LEN = 2`, `if not pure.parts`, `out_name` absent** |
| **"the ratchet as the proof"** | SECURITY · TEST-ADEQUACY · DOES-IT-RUN, independently | `sed s/open/closed/` → "0 still open", exit 0, suite green. **Re-executed and confirmed.** The mechanism is fixed; the *claim* is what was killed |

### Wounded, not killed

| Item | Finding | Response |
|---|---|---|
| **G1** | its motivating defect is recorded closed in v1.5.2.1 | justification withdrawn; item held until a residual gap is evidenced |
| **§4 R-2/R-3 ordering** | inverts dependencies the source document states three times | ordering is re-derived during R-1 from the sources, not asserted here |
| **A1's "DONE"** | its receipt `2871bfd` does not resolve in this repository | **A1 returned to open.** Its evidence exists (`tests/test_output_missing_stage_is_reported_not_written.py`), so the *record* is what is broken — R-1's first case, and an instance of A6 |
| **the header block** | claimed 2180/1 where the tree had 2182/3, two caused by this file | re-measured; both CI failures fixed |
| **G1–G3 generally** | the only register rows with no source, no evidence, no falsifying test | each must carry one before it proceeds |

### Refuted — recorded because nothing is dropped silently

- **"§3's immutability rule forbids the edits A6 and A3 consist of"** (TEST-ADEQUACY). Refuted: the
  rule forbids *rewriting a dated record to match today*. A6 is the correction of records that were
  false **when written**, which the rule does not cover and `A6` exists to perform.
- **"a fourth overlapping list would be the disease this plan diagnoses"** (CODE-QUALITY, raised and
  self-limited). Partly refuted: this document is a *programme over* the existing registries, not a
  fifth registry — it declares no items of its own except the G-series, which R-6 folds into the
  counted population precisely so the overlap cannot persist.

### What the challenge could not check

Two lenses noted that R-0 was **uncommitted working-tree diff** when they ran — the ratchet's
state-ownership fix existed on disk but not at HEAD. They were right, and it is why a challenge
must be re-run against committed state before the programme's *next* stage, not only its first.

## 8. What no sweep could see

- The ratchet proves **declaration agreement**, never completeness. Its source says so: *"This is a
  lower bound, not a total. Twice in the preceding session a census said 'three sites' and the true
  counts were five and four."*
- The blueprint audit's residue (§3) is **unmeasured**, not absent. Closing all 15 declared items
  will not mean the repository has no open defects, and this plan must not be cited as if it did.
- Six lenses find what six lenses look for. This programme inherits that ceiling from the sweep it
  is finishing.

## 9. Reproducibility — the debt this document still carries

- R-1's V1 stage depends on proofs recorded six weeks ago whose environments are gone. Where a proof
  cannot be re-run, that must be recorded as **unverifiable**, never silently promoted to *passed*.
- The `floorsynth.py` coupling (A3) is pinned by **absolute line numbers** in ten fixtures. Any
  line-count-changing edit requires regenerating them **programmatically by `branch_source` match**,
  never by hand. This is the single highest-risk mechanical step in the programme.
- `.open-defects-baseline.txt` is regenerated by an env-gated command. The original text here said
  the failure mode "is social, not technical". **The challenge falsified that**: it required no
  regeneration at all — editing the frozen file directly was enough. The technical hole is now closed
  (closure receipts), and the residual risk really is social: receipts can be written for commits
  that do not fix what they claim. **No mechanism here proves a fix is correct**, only that a human
  action stands behind the word `closed`.
- The ratchet's executable surface — `main`, `load_baseline`, `write_baseline` — was covered by **zero
  tests** when the challenge ran, so the whole `make check-open-defects` path could have been mutated
  green. Closure-receipt tests now reach `verify_closure`; `main` itself is still untested end to end,
  and that is recorded debt, not a solved problem.

---

## 10. R1's own 6-lens challenge — held before a line was written

R1 was carried with the note *"the remedy changes the blocking set and needs its own
6-lens challenge."* This is that challenge, run against the **candidate remedy** on the
page, in the S3-v2 order: design → adversarial challenge → build.

### The defect, re-executed at this HEAD

`SKILL.md:876-881` runs **this plugin's own** `check_artifact_naming` over every `.md`
the coder changed **in the target repository**, and a single finding sets
`docs_clean = False` → `floorsynth.synth_docs` → a **CRITICAL** → `final_status`
UNVERIFIED. Measured now, not recalled:

| target file | atlas's verdict |
| --- | --- |
| `CONTRIBUTING.md` | must be all lowercase; must be kebab-case |
| `SECURITY.md`, `CODE_OF_CONDUCT.md` | same |
| `docs/api_reference.md` | must be kebab-case |
| `docs/notes.md` | generic filename not allowed |
| `docs/adr/0001-record.md`, `README.md` | clean |

### The fact the original note missed, and it decides the remedy

GitHub recognises `CONTRIBUTING.md`, `SECURITY.md` and `CODE_OF_CONDUCT.md` **only at
those exact uppercase names**. So the defect's `fix` string —
*"fix artifact naming … so check_artifact_naming passes"* — is handed to the REFINE loop
as a **trusted instruction to an autonomous coder**, and obeying it **breaks the target
repository's community-health files**. This is not a noisy predicate. It is a predicate
that *instructs damage in someone else's repo*, which ranks it with the manufactured-RED
class this project treats as its worst (`S3 v2`, `H2`).

### The candidate remedy

`docs_clean` keeps its place in the PASS bar. **`verdict.gate` is FROZEN and is not
touched.** What changes is the question `docs_clean` answers: the naming convention is
enforced **only against the repository that declares it**, and against a foreign target
the same findings go to the existing **P3 advisory channel** — reported to the human,
never merged into the gate, never reaching `fix_instructions`. Separately,
`EXCLUSION_SET` gains the GitHub community-health names, because this repo's *own*
`make check-strict` would otherwise reject a correctly-named `SECURITY.md` if one were
ever added here.

### The six lenses

**1 · CORRECTNESS.** Does the remedy answer an answerable question? Searched for a naming
rule that is safe to impose on an arbitrary repo: there is none. `lowercase` is wrong for
GitHub health files, `kebab-case` is wrong for the `snake_case` convention most Python
projects use, and `non-generic` is wrong for the many repos that ship `docs/notes.md`
deliberately. **A foreign repo's naming convention is not knowable from outside it**, so
the only correct blocking scope is the repo that owns the convention. ✅ SURVIVES.

**2 · CODE-QUALITY.** The alternative — widening `EXCLUSION_SET` until the false
positives stop — was rejected: it treats three symptoms and leaves `api_reference.md` and
`notes.md` red, and it makes *this* repo's checker less honest to buy silence in someone
else's. The chosen shape adds no new mechanism: the advisory channel, its `safewrap`
rendering and its firewall tests already exist for `lintlens`. ✅ SURVIVES.

**3 · SECURITY.** Does moving a predicate out of the blocking set open a hole? `docs-naming`
inspects `.md` *filenames*; it carries no security property, and `sast`, `pathcheck` and
the SECURITY critic are untouched. The change strictly **reduces** attack surface in one
respect: a naming finding derived from target-controlled paths no longer becomes a
*trusted* instruction to the coder. Advisory text keeps the `safewrap.wrap_untrusted`
treatment `lintlens` established. ✅ SURVIVES — and improves.

**4 · TEST-ADEQUACY.** `docs_clean` is in `MANDATORY_FLAG_KEYS`, so it may never simply
disappear: an absent-or-NULL key is itself a blocking defect, and that must stay true. The
remedy therefore keeps the key always present and always computed. Both arms must be
pinned — enforced when the convention is owned, advisory when it is not — or the remedy
installs exactly the **A7 vacuous pin** this programme exists to remove. ⚠️ **CONDITION,
not a refutation:** the build is not done until both arms have killing mutations.

**5 · DOES-IT-RUN.** The edit stays inside an existing heredoc; no fourteenth heredoc is
introduced, so R3's pinned count of thirteen is unaffected. The opencode mirror must move
in the same commit or the two runtimes diverge — a failure mode this repo has already paid
for. ⚠️ **CONDITION:** mirror in the same commit.

**6 · REQUIREMENTS-COVERAGE.** The requirement was *"naming/inventory clean for any DOCS
touched."* It was written when atlas only ever reviewed itself, and it silently generalised
when atlas gained foreign targets. The remedy restores the requirement's original, true
scope rather than deleting it. ✅ SURVIVES.

### Verdict

**BUILD**, with the two conditions from lenses 4 and 5 binding.

**Proof boundary, stated rather than implied.** Self-review is detected by comparing the
real path of `review_root` with `ATLAS_PLUGIN_ROOT`. A review of this repo inside an
**isolated worktree** (H2's shape) has a different real path and so is classified foreign:
the naming findings degrade to advisory there. That is a **loss of enforcement, never a
manufactured RED**, and it is the safe direction. The alternative — matching on repository
identity rather than path — needs the git remote, which `make ci` may not reach and the
review path must not depend on.

---

## 11. R3's 6-lens challenge — the design survives, two cheaper forms do not

R3 was carried as *"the git-object snapshot for H2. Measured to pass the h2 plan's own
killing test with zero hashing code. Not buildable today … **Unchallenged.**"* This is
that challenge. Everything below was executed, not reasoned about.

### The blocker that was not one

> *"needs a 14th heredoc (bumps the pinned 13)"*

`tests/test_skill_floor_contract.py::TestEveryHeredocParses` asserts the count is 13, and
its own comment records the history: *"11 at plan time; 12 with the Step-3.4 block; 13
with the v1.5.2.1 plan-preview block."* It is an **inventory pin** — it forbids adding a
heredoc *silently*, not at all. Two deliberate increments are already recorded in it.
**Refuted:** this never blocked R3.

### The residual that closed itself

> *"take the snapshot once per run (H2's freshness rule is inverted relative to R1's)"*

A snapshot re-taken on a REFINE pass captures the coder's own work as the baseline, making
that work invisible — a false green. This residual is **already closed** by C1's fix
earlier in this programme: `baseline_sha` is in `ctxstore.FROZEN_PACKET_FIELDS` and the
packet freezes at `TRIAGED`, so a second write raises `FrozenPacketError`. The snapshot is
taken before `TRIAGED` and cannot be re-taken. Two items that looked unrelated were the
same item.

### The residual that is real, and generalises

> *"gate on the git return code exactly as `difftool._run` does (`rc in (0,1)`, never on
> empty stdout — an absent sha exits 128 with empty stdout = a FALSE GREEN)"*

Confirmed and **sharper than filed**: `git stash create` on a clean tree exits **0** with
**empty stdout**. So empty output is ambiguous between "nothing to snapshot" and "the call
failed", and only the return code separates them. This is the same lesson that produced
this session's release rule — *never infer a verdict from the shape of the output* — and
it was re-learned the hard way while running these very measurements: a `git … | head -2`
pipeline reported `rc=0` for a command that had printed `fatal:`.

### Two cheaper forms, both REFUTED by measurement

**Form A — `git stash create` as the baseline.** It captures modified *tracked* files and
**not untracked files**. Measured: a repo with a dirty tracked file and an untracked
`notes.txt` produces a snapshot whose tree holds only the tracked file. H2's measured case
*is* untracked files (`notes.txt`, `data.csv` → 3 blocking HIGH), so Form A does not
address the defect at all. **DEAD.**

**Form B — one temp-index snapshot used as the diff baseline.** A temporary index
(`GIT_INDEX_FILE=<temp> git read-tree HEAD && git add -A .`) *does* capture untracked
files, leaves the user's real index and worktree untouched, and yields a commit via
`git commit-tree`. Measured, and then measured again as a baseline:
`git diff --name-only <snapshot>` reports `notes.txt` and `data.csv` as **deletions** —
because they exist in the snapshot commit and are untracked in the worktree, so git's
tracked-file comparison sees them disappear. Form B does not merely fail to help; it
**manufactures new findings**. **DEAD.**

### Form C — two snapshots, `diff-tree` between them. SURVIVES.

Snapshot **A** pre-coder, snapshot **B** post-coder, both via a temporary index, and
`git diff-tree -r A B` for the change set. Measured on the full H2 case — user's staged
file, user's unstaged edit, two untracked files, plus a coder that modifies one file, adds
one, and deletes an out-of-scope test:

| | reported |
| --- | --- |
| today (`HEAD` baseline + untracked walk) | `M src/app.py`, **`A src/staged.py`**, `D tests/test_a.py`, **+ `notes.txt`, `data.csv`** |
| Form C (`diff-tree A B`) | `M src/app.py`, `A src/new.py`, `D tests/test_a.py` |

Exactly the coder's three changes. The user's dirt is invisible; **the out-of-scope
deletion stays visible**, so A6's false-green scenario is still caught; the user's index is
byte-identical afterwards. No hashing code, no worktree mutation, no cleanup.

### The six lenses on Form C

**1 · CORRECTNESS.** Answers the right question — "what did the coder change?" — instead of
today's proxy "what differs from the last commit?", which is only the same question in a
clean tree. ✅

**2 · CODE-QUALITY.** `git commit-tree … -p HEAD` writes unreferenced objects. `git gc`
keeps loose objects for two weeks by default, far beyond a run. No refs, no cleanup path,
nothing to leak. ✅

**3 · SECURITY.** It does **not** close T4-F8, and must not claim to: the coder runs at uid 0
with `Bash`, so it can write into `.git/objects` and into the `.atlas/` record of the sha.
It raises the cost of forgery from "edit a JSON file" to "forge a git object graph AND the
record naming it" — an improvement, not a boundary. The H2 plan's own residual stands
unchanged. ⚠️ **Stated, not solved.**

**4 · TEST-ADEQUACY.** This is the evidence pipeline that feeds the FROZEN gate, and this
repo's two worst regressions (v1.5.3's silent false green, S3's manufactured RED) both
lived here. Every existing lane — non-git target, unresolvable baseline, sandbox
`review_root`, monorepo subdirectory — must be pinned **byte-identical** before the new
path is switched on. ⚠️ **CONDITION.**

**5 · DOES-IT-RUN.** Ordering is load-bearing: `.atlas/` must be in `.git/info/exclude`
*before* snapshot A, or the run's own state enters the snapshot. ⚠️ **CONDITION.**

**6 · REQUIREMENTS-COVERAGE.** H2's requirement is *"the user's pre-existing dirt must not
be attributed to the coder."* Form C satisfies it directly rather than by suppressing the
predicate — which is what A6 falsified. ✅

### Verdict

**BUILD Form C**, conditions from lenses 4 and 5 binding, and lens 3's boundary recorded
rather than closed.

---

## 12. H5's remaining half — 6-lens challenge. Verdict: DO NOT BUILD, and reclassify

> ### ⚠️ SUPERSEDED, 2026-09-12, within the hour — and left standing on purpose
>
> **H5 was closed.** Everything below is measured and still true as far as it goes; the
> conclusion it draws is not. Every option considered here tried to give the SECOND run a
> different id, and each therefore had to reach `$ATLAS_SESSION_ID` at 150 sites, five of
> them hand-built paths no `ctxstore` change can see. That analysis is correct. **The option
> nobody listed is to move the FIRST run:** `init_run` archives the finished run to
> `<sid>.1` and takes the id back, so request 2 runs under the id every one of those 150
> sites already writes — one function, no re-keying, no platform assumption, no edit to the
> resume check. H5's own 2026-07 acceptance gate is now un-skipped and passes.
>
> This section is kept rather than rewritten because the failure it demonstrates is worth
> more than the verdict it reached: **a challenge can be rigorous about every option it
> listed and still be wrong about the ones it did not.** Six lenses examined the candidates;
> none asked whether the candidate set was complete. See `docs/engineering-rules.md` §2.8
> and §4.6.

H5's silent half is closed: a second request on a finished run raises
`StaleRunCollisionError` instead of inheriting the first request's frozen packet. What
remains is *making a second review in one session actually work*. This is the challenge
of that, held before building, because the original deferral is years stale and deserved
re-deciding rather than re-copying.

### The seam I thought existed, refuted by checking

`ctxstore._run_dir` is the single function every state, ledger and artifact path passes
through, so resolving the effective run id there would re-key all 29 `ctxstore` call sites
at once with no SKILL edits. **That is false.** Measured: the SKILL builds run paths BY
HAND at sites `_run_dir` never sees —

| site | what it builds |
| --- | --- |
| `SKILL.md:444`, `:647` | `ctxevents.record('.atlas/$ATLAS_SESSION_ID', …)` — the run *directory*, not base+id |
| `SKILL.md:556` | `git worktree add -b atlas/$ATLAS_SESSION_ID .atlas/$ATLAS_SESSION_ID/worktree` |
| `SKILL.md:977` | `test -f ".atlas/$ATLAS_SESSION_ID/det_evidence.json"` |
| `SKILL.md:1333` | `rollback_driver --run-id $ATLAS_SESSION_ID --cwd .atlas/$ATLAS_SESSION_ID/worktree` |
| `SKILL.md:1423` | the documented diff location |

A `_run_dir`-only change would silently split a run in two: `ctxstore` writing to the new
directory while the worktree, the events and the rollback driver all still address the old
one. That is worse than the defect.

### The only design that reaches every site at once

Re-export `$ATLAS_SESSION_ID` itself at INIT, so all **150** occurrences across the two
runtimes follow. It depends on a platform behaviour — whether a mid-session write to
`$CLAUDE_ENV_FILE` is re-sourced by subsequent `Bash` calls — that **cannot be verified
from inside this repository**, and opencode has no such file at all. Building on an
unverified platform assumption is what produced S3 v2's `DO_NOT_BUILD`.

### The six lenses

**1 · CORRECTNESS.** The remedy is achievable in principle and unverifiable in practice here.
A design whose central mechanism cannot be tested is not ready. ❌

**2 · CODE-QUALITY.** 150 sites across two files that must stay AST-identical
(`test_runtime_parity`), plus five hand-built paths needing individually-reasoned changes.
The blast radius is the whole state layer. ❌

**3 · SECURITY.** `.atlas/` is inside the coder's writable root in the interactive lane. Any
indirection — a pointer file, a highest-numbered-directory scan — becomes a mechanism the
coder can aim. It adds no capability it does not already have (it can write `state.json`
today, T4-F8), but it adds a *second* way, and a second way is a second thing to reason
about. ⚠️

**4 · TEST-ADEQUACY.** The failure this must not cause was already *proven* once: getting
the re-keying wrong made a compacted session adopt **another session's** frozen packet. A
test for that needs real compaction, which this suite cannot produce. The one scenario that
matters most is the one that cannot be pinned. ❌

**5 · DOES-IT-RUN.** Resume selects among on-disk runs by `run_id == session_id` first, then
newest mtime. Suffixed ids fall to the mtime branch on every resume — a path that currently
runs only as a fallback would become the normal one, in the code path least covered by tests. ❌

**6 · REQUIREMENTS-COVERAGE.** The requirement is *"a second review in one session."* The
workaround — start a new session — satisfies the user's actual need completely, costs one
action, and is now printed at the exact moment it is needed. The gap is convenience. ✅ for the
need, ❌ for the spend.

### Verdict: DO NOT BUILD

**What would change it:** a measured answer to whether a mid-session `$ATLAS_SESSION_ID`
re-export is honoured by subsequent `Bash` calls on each runtime. That is one probe, and it
is cheap — it is simply not available from inside this repository. Until then the cost lands
on the resume/compaction path that has already burned this project once.

### And the reclassification, with the criterion stated so it cannot be stretched

> **A defect is behaviour that is wrong. A limitation is behaviour that is absent.**
> The test is falsifiable: *is there any input for which the system produces a wrong result,
> silently or otherwise?*

For H5 today: a second request yields `SESSION_ALREADY_USED`, an instruction to start a new
session, and an untouched record of the first run. Nothing is wrong, nothing is silent, and
nothing is inherited. **There is no input that produces a wrong result.** It is a limitation.

This is deliberately a narrow door. It does NOT apply to anything that produces a result at
all — a manufactured RED is a wrong result, and so is a green that was not earned. It applies
only where the system declines, loudly, and says what to do instead.
