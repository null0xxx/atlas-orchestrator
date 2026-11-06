# Engineering rules

Every rule here was **paid for**. Each one names the incident that produced it, because a
rule without its incident is the first thing a hurried editor deletes. Rules that are only
good ideas are not in this file.

Where a rule is enforced by something mechanical, the gate is named. Where it is not, the
row says so — this project does not claim enforcement it does not have.

---

## 1. Verification

### 1.1 Re-execute before you act on a claim

A finding recorded yesterday is a hypothesis today. Re-run the measurement at `HEAD`
before you build on it, including — especially — your own.

**Paid for:** R5 was filed as *"grep the transcripts for whether the coder runs
`verify_cmd` in `review_root`."* Reading the role file first showed **no working
directory was ever specified**, in either runtime. There was no compliance rate to
measure; the item was filed against a line that did not say what it was believed to say.
R3's *"needs a 14th heredoc (bumps the pinned 13)"* and R2's *"owner decision"* both
dissolved the same way.

### 1.2 A pin is not load-bearing until a mutation kills it

For every guard, break the thing it guards and watch the guard fail; then revert and watch
it pass. Both directions, recorded.

**Paid for:** `test_a_malformed_sha_is_refused_before_it_reaches_git` asserted only that
the result was `None` — which git produces unaided, so the test passed with the validation
deleted. It now asserts that **git is never invoked**, which is what its name claims. A
test that cannot fail is documentation with a green tick.

### 1.3 Name the proof boundary in the same breath as the proof

Say what the evidence does **not** establish, next to what it does.

**Paid for:** `presnap` does not close T4-F8. The coder runs at uid 0 with `Bash`, so it
can forge the snapshot. Forgery cost rises from "edit a JSON file" to "forge a git object
graph and the record naming it" — a cost increase, not a boundary. Written into the
module's own docstring, where the next reader cannot miss it.

### 1.4 `None` and `[]` are different answers

"No evidence" and "no findings" must never collapse into one value. One means *ask
somewhere else*; the other is itself a finding.

**Paid for:** `floorsynth.empty_diff_defect` blocks on "the coder changed nothing". A
`presnap` that returned `[]` on a git failure would convert every git failure into a
silent clean bill.

---

## 2. Gates

### 2.1 Never loosen a gate to accommodate your own prose

When your own writing trips a pin, reword the writing.

**Paid for:** three times in one session — a `/app/` path in a note, the phrase "static
grep" in a correction, and `print(… or "<digest-walk>")`, which the sink gate reads as an
interpolation slot. The gate was right every time. Gate: `make ci`.

### 2.2 A gate whose normal answer is "no" has stopped being a gate

A permanently-red check trains everyone to ignore red. Fix it or delete it; do not live
beside it.

**Paid for:** `test_at_least_one_discovered_shell_rejects_pipefail` required a shell that
rejects `set -o pipefail`. Dash acquired it in 0.5.12, busybox in 1.33, POSIX.1-2024
standardised it — so `make ci` went permanently red on the maintainer's host. Within the
hour a tag was pushed over it. The fix was an **addition**: an environment-independent
static floor that no shell release can erode, with the behavioural test kept at full
strength.

### 2.3 A rule that only exists in prose loses to a shell pipeline

If it matters, put it somewhere the action must pass through.

**Paid for:** `make ci 2>&1 | grep -E "…" ; git push origin main vX`. The pipe hands the
pipeline `grep`'s exit status, destroying CI's verdict before anything can read it — `&&`
would not have saved it — and the `;` pushes unconditionally. Gate: `.githooks/pre-push`
(opt-in, `make install-hooks`). See [`release-policy.md`](release-policy.md).

### 2.4 Never judge a command by the shape of its output

Read the exit status. Empty output means nothing on its own.

**Paid for:** `git stash create` exits **0** with empty stdout on a clean tree;
`git rev-parse` of an absent sha exits **128** with empty stdout. A caller reading
emptiness calls both "nothing changed". This is rule 2.3's incident seen from the other
side — the same mistake, one in a shell and one in Python.

### 2.5 Pin the population before you judge it

An assertion over an empty collection is vacuously true. Assert that the collection is not
empty, and that it contains the thing you care about, first.

**Paid for:** `test_no_shipped_shell_script_uses_a_non_portable_set_option` asserts
`_HOOK in scripts` before judging any script. A glob that matched nothing would otherwise
pass — which is the exact failure the surrounding class is named after.

### 2.6 A convention may only block the repository that declares it

**Paid for:** R1. This project ran its own naming rules over `.md` files in the *target*
repository and returned a blocking CRITICAL whose `fix` string reached an autonomous coder
as a trusted instruction — to rename `CONTRIBUTING.md` and `SECURITY.md`, which GitHub
recognises only at those exact names. **A gate must never ask for damage.** Gate:
`tests/test_docs_naming_scope.py`.

---

### 2.8 A defect is behaviour that is wrong; a limitation is behaviour that is absent

The test is falsifiable and must be applied literally: **is there any input for which the
system produces a wrong result, silently or otherwise?** If yes, it is a defect, whatever it
is called. If the system declines, loudly, and says what to do instead — it is a limitation.

This is a narrow door and it is written down precisely so it cannot be widened. It does NOT
cover anything that produces a result at all: a manufactured RED is a wrong result, and so is
a green that was not earned. It covers only a refusal that is loud, correct, and actionable.

**Paid for:** H5 — and the way it was paid for is the more important half.

A second `/atlas` request in one session used to inherit the first request's frozen packet
in silence. That was a defect and was closed as one. What remained — a second review could
not *run* — was classified a limitation under this rule, and a 6-lens challenge returned
`DO NOT BUILD` on solid measurements: every design had to re-key `$ATLAS_SESSION_ID` at 150
sites, five of them hand-built paths no `ctxstore` change could reach.

**And then it was closed anyway, within the hour,** by a design nobody had tried: archive the
*first* run instead of re-keying the second. The measurements were right; the search was
incomplete.

So the rule stands, with the lesson attached: **classifying it must never end the search.**
A limitation is a statement about today's behaviour, never a verdict on what is possible. Both
records are kept — §12 of the 2026-09-12 plan carries its own `SUPERSEDED` marker rather than
being rewritten, because a challenge that quietly edits its conclusion teaches nothing.

**Folded 2026-11-06 (A1, #29).** The archive design closed the silent half only for a
*finished* first run; a new request beside an *interrupted* run was still absorbed. It is
superseded by giving every request its own run id after all, without re-keying the 150 sites:
the ledger resolves the session handle through a validated active-run pointer. The search the
rule asks for was again not finished when it first looked finished.

## 3. Records

### 3.1 Fold in place; never quietly close over a mistake

Strike it through, keep it visible, and write what replaced it and why.

**Paid for:** A6 struck through this project's own recommendation to demote
`out_of_scope_defects`, rather than deleting it — because deleting it would hide that the
project once preferred a false green.

### 3.2 A receipt must say what it closed

A closure is `closed:<git-sha>` where the sha resolves **and** that commit's message names
the item. Editing the ledger is not a closure.

**Paid for:** a `sed` that rewrote "open" to "closed" produced *"0 still open"*, exit 0 and
a green suite. Later, a receipt pointed at a commit naming C1 and C4 but not C2 or C3, and
the gate refused it — correctly. Gate: `make check-open-defects`.

### 3.3 The population may shrink, never grow

A ratchet. Adding an item is how a register becomes a wishlist.

### 3.4 An inventory pin forbids *silent* change, not change

When a pinned count must move, move it and write the reason into the pin.

**Paid for:** R3 recorded *"needs a 14th heredoc (bumps the pinned 13)"* as a blocker. The
pin's own comment already recorded two prior deliberate increments. It was never a wall.

---

## 4. Building

### 4.1 Design, then adversarial challenge, then build

Six lenses on the plan, on the page, before a line is written. `DO_NOT_BUILD` is a
successful outcome.

**Paid for:** S3 v2 — six lenses returned four blockers and one `DO_NOT_BUILD` with no code
written. R1 and R3 each got the same treatment in this programme, and R3's challenge
**killed two cheaper designs by measurement** before either was implemented.

### 4.2 Fix the class, not the instance

**Paid for:** R1 changed `verdict.gate`'s input. That was not the fix. `agents/elite-coder.md`
carried the same instruction, and **a role file is read by an agent as an order** — so the
coder was still being told to rename the user's files. Both readers, both runtimes.

### 4.3 Make the new path additive and fail-safe to the old one

A new mechanism that returns "no answer" on any doubt, falling through to the existing
code, cannot regress a lane it was not designed for.

**Paid for:** `presnap` can only ever *narrow* a finding set. Every failure returns `None`
and the untouched `difftool` path runs — which is byte-for-byte today's behaviour.

### 4.4 Move both runtimes in the same commit

`skills/atlas/` and `runtimes/opencode/skill/atlas/` are one change, always.

### 4.6 A challenge must ask whether its candidate set is complete

Six lenses applied to three options tell you which of those three is best. They tell you
nothing about a fourth. Before concluding `DO NOT BUILD`, state the candidate set explicitly
and ask what is *not* in it.

**Paid for:** H5's challenge examined every design that gave the **second** run a different
id, measured each correctly, and concluded the cost was prohibitive — 150 sites across two
runtimes, five of them unreachable from `ctxstore`. It was right about all of them. The
option it never listed was to move the **first** run: archive it and take the id back. One
function, no re-keying, no platform assumption. H5 closed within the hour, and its own
2026-07 acceptance gate now passes un-skipped.

The challenge is kept with a `SUPERSEDED` marker rather than rewritten, because *"rigorous
about every option it listed, wrong about the one it did not"* is a failure worth being able
to point at.

The archive design that closed it was itself superseded by A1 (#29): the option set still
lacked "keep the sites, change what the handle resolves to" (see §2.8's fold).

### 4.5 Skip loudly; never pass quietly

A test that cannot run must say so. A test that passes for the wrong reason is worse than
one that fails.

**Paid for:** the unreadable-file case uses mode 000, which does not stop root — and this
suite runs as root inside the plugin's own sandbox. It now probes and `skipTest`s with the
reason.

---

## 5. Releasing

The full procedure is [`release-policy.md`](release-policy.md). The two rules that cost the
most:

- **A bump is a delivery.** `claude plugin update` compares versions, so an untagged bump
  ships users a version they cannot clone. Measured: seventeen bumps, two tags, in one day.
  Gate: `make check-release-discipline`.
- **`make ci` runs alone**, in its own command, and you read its exit status. See 2.3.
- **A green local run is not evidence about the remote.** Read `gh run list` after every
  push. Measured 2026-09-12: CI ran red on **four consecutive pushes** and nobody looked.
  The cause was invisible locally by construction — `actions/checkout` clones shallow, so
  `check-open-defects` could not resolve any closure sha and called every honest receipt
  forged. A local clone has full history and can never reproduce it.

### 2.7 "Cannot verify" and "is false" are different findings

Both may fail. Only one of them tells the operator what to do, and reporting the wrong one
hides the real cause.

**Paid for:** the shallow-clone case above printed `UNBACKED CLOSURE CLAIM(S)` and accused
twenty-odd genuine receipts of forgery. It now prints `CLOSURE RECEIPTS COULD NOT BE
VERIFIED` and names the remedy. It still exits non-zero — an unverifiable ledger is not a
passing one, and treating "cannot check" as "checked" is the false green the gate exists to
prevent.
