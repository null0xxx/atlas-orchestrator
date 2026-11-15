### PRE-CODE HUMAN GATE  (SAFE-1 / OPS-4 — before any mutation of a real tree)
This is the one place you look *before* leaping. Synthesize a concise **change plan preview**
inline from the frozen intent + `success_criteria` + the grounding digest: which files under
`scope_paths` will change, the approach, and the `verify_cmd` that will judge it — and, on a bugfix
run, the GROUNDED reproduction from `repro.json` (command, exit code and observed failure, or
`repro-missing` / `deferred-to-coder`), so the change is approved against the failure it fixes. A preview is
multi-line prose quoting file names and code, so it **cannot** live in a one-line Python literal
(invariant 5): **`Write`** it verbatim to this run's scratch path for the preview (**Scratch
paths**; the `$(...)` in the command below prints it) with the native
`Write` tool, then persist it from that path:
```
python3 - "$(python3 -m scripts.scratch .atlas "$ATLAS_SESSION_ID" plan.md)" <<'PY'
import pathlib, sys
from scripts import ctxstore
ctxstore.write_artifact(".atlas", "$ATLAS_SESSION_ID", "plan.md",
                        pathlib.Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
print("PLAN_PERSISTED")
PY
```

> **Set the `review_root` HERE, once — it is load-bearing.** The coder writes to exactly one tree,
> and **VERIFIED must capture the diff *and* run `runcheck` against that same tree.** If VERIFIED
> instead hard-coded `.`, then in headless mode (where the coder writes an isolated worktree, not
> the main checkout) the captured diff would be **empty** and `runcheck` would test the **unchanged**
> main tree — so the gate would emit ✅/⚠️ for a change it never inspected, defeating "never ships
> unverified" exactly where SAFE-1 isolation is mandatory. Determine `review_root` per the branch
> below and **persist it now** so CODED (the coder's only writable root) and VERIFIED (the `cwd` for
> both `difftool.capture` and `runcheck.run`) all read the one value:
> `ctxstore.write_artifact(".atlas","$ATLAS_SESSION_ID","review_root", "<root>")`.

Then branch on the run mode:
- **Interactive (a human is present):** present the plan preview and call **one**
  `AskUserQuestion` — **Approve / Adjust plan / Cancel — or type anything else to cancel**. On
  *Adjust*, revise the plan (still pre-CODE) and re-present once. On *Cancel*, record the sanctioned
  jump —

  > **A3 — the option was labelled "Adjust scope" and the branch revises the PLAN.** `scope_paths`
  > has exactly one writer in the whole system (`ctxstore.init_run`); nothing here or at OUTPUT can
  > widen it. A human choosing "Adjust scope" expecting the frozen scope to change got a plan
  > revision instead. The label now names what the branch does.
  >
  > **A9 — every answer that is not one of the three offered options routes to Cancel.** The host
  > appends a free-text option to *every* `AskUserQuestion` (Claude Code: *"Users will always be
  > able to select 'Other' to provide custom text input"*; the same was measured on the precursor
  > runtime). The gate had arms for Approve, Adjust and Cancel only, so a dismissal or a typed
  > answer matching none of them had **no defined behaviour at a consent gate**. Two complementary
  > closures, both prose-only: the label states it (*"or type anything else to cancel"*), and the
  > rule states it — **an unmatched, empty, or dismissed answer is a Cancel.** Never re-present, and
  > never proceed: the gate's own contract is to call **one** `AskUserQuestion`, and proceeding
  > without a matched approval is the one outcome a consent gate must not have.
  > *(Deliberately fenced: this adds an arm; it does not create a fall-through. The checkpoint
  > below remains predicated on an explicit approval.)*

  `ctxstore.advance(".atlas","$ATLAS_SESSION_ID","OUTPUT", verdict="UNVERIFIED", cancelled=True)` —
  and go straight to **OUTPUT** with status `⚠️ UNVERIFIED` and no code change (no final-status
  recompute: the `cancelled=True` marker sanctions the machine jump past CODED/VERIFIED, and the
  stage-order fold skips a ledger that carries it). This `AskUserQuestion` is a **sanctioned
  pause** (Completion Invariant gate 2). The
  coder edits the real tree directly, so **`review_root = "."`**.
- **Headless (`-p`, no human):** you **must not** ask — the ask does not fail, it returns a fake
  "User dismissed" answer (see CLARIFY above) — so you **must isolate**. Never apply to the
  user's working tree or default branch. Confine the coder:
  - **Target is a git repo:** create an isolated worktree/branch off `baseline_sha` and give the
    coder that path as its only writable root —
    `RUN_DIR="$(python3 -m scripts.ctxstore run-dir .atlas "$ATLAS_SESSION_ID")" && git worktree add -B "atlas/$(printf %s "${RUN_DIR#.atlas/}" | tr / -)" "$RUN_DIR/worktree" <baseline_sha>`
    (the branch is keyed by the RUN — the root run id, plus `-tasks-<node>` for a weave node — not the session; A1: an interrupted earlier run of this
    session may still have its own `atlas/<run_id>` branch checked out in its own worktree, and
    must not be reset. `-B` only resets this run's scratch branch on a retry of this block.)
    — then **`review_root` = the printed `$RUN_DIR/worktree`**, a path of the form `.atlas/<run_id>/worktree`. The worktree shares the parent
    repo's object DB, so `baseline_sha` still resolves inside it and `scope_paths` stay relative to
    it — VERIFIED's `difftool.capture`/`runcheck.run` against this root see the coder's real change.
  - **Not a git repo / throwaway task:** confine the coder to a throwaway sandbox dir and set
    **`review_root = "<that sandbox dir>"`**; unattended coder runs are permitted **only** against
    throwaway fixtures/sandboxes, never a real tree.
- → After approval (or after isolation is set up) **and** after `review_root` is persisted, proceed
  immediately to **CODED**. Do not stop.

