### OUTPUT  (terminal — the third and last sanctioned gate)
- **Headless assumptions (A4, #32).** If `assumptions.json` exists in the run directory, list every
  assumption (id, question, what was assumed) in the report — the user must see what was decided
  without them.
- **Compute final status, record OUTPUT first, then run the bookkeeping backstop** (recording
  OUTPUT *before* `missing_stages` prevents OUTPUT itself showing as "missing"):
  ```
  python3 - <<'PY'
  import json
  from scripts import ctxstore, floorsynth, verdict
  merged = ctxstore.read_artifact(".atlas", "$ATLAS_SESSION_ID", "merged_critic.json")
  # S10: the tree must not have mutated AFTER verification. Fold the stage-order
  # check over the append-only ledger -- non-raising, single-change machine only
  # (never the weave root ledger) -- and write the folded defect BACK so the STOP
  # block's residual list (which reads merged_critic.json) can show it.
  log_records = list(ctxstore._iter_log_records(".atlas", "$ATLAS_SESSION_ID"))
  stale = floorsynth.stale_verdict_defects(log_records)
  # B10: the REFINE? decision re-taken from the SAME critic and ledger. A VERIFIED the
  # rule says must be followed by a REFINE, and is not, is a skipped pass -- under V7 a
  # LOW/MEDIUM correctness defect would otherwise print a green.
  stale += floorsynth.refine_skipped_defects(merged, log_records)
  if stale:
      merged["defects"] = list(merged.get("defects", [])) + stale
      merged["verdict"] = "FAIL"
      merged.setdefault("dimensions", {})["DOES-IT-RUN"] = "no"
      ctxstore.write_artifact(".atlas", "$ATLAS_SESSION_ID", "merged_critic.json", merged)
  # budget_exhausted is True ONLY in the degraded case where VERIFIED could not be
  # re-run after the last refine (e.g. coder timeout), so no fresh critic exists to
  # trust. DERIVED from the ledger, never a literal the model must remember to flip
  # (H6): "no VERIFIED after the last REFINE" IS that condition, and a hard-coded
  # False turned an honest crash-after-REFINE into a printed green. In the normal
  # path a VERIFIED follows every REFINE, so this stays False and the blocking-ness
  # of the final merged critic decides: a run fixed on its 2nd (last) refine pass is
  # legitimately OK, and residual CRITICAL/HIGH already forces UNVERIFIED via
  # final_status's _has_blocking.
  _stages = [r.get("stage") for r in log_records]
  def _last_index(stage):
      return max((i for i, s in enumerate(_stages) if s == stage), default=-1)
  budget_exhausted = _last_index("REFINE") > _last_index("VERIFIED")
  status = verdict.final_status(merged, budget_exhausted)
  # P3 advisory surface -- SAFE-2-wrapped, NON-BLOCKING. Load det_evidence ourselves
  # (this heredoc otherwise reads only merged_critic.json); a missing artifact omits
  # the note. lint messages are attacker-controllable -> wrap_untrusted (SAFE-2).
  import sys
  from scripts import safewrap
  try:
      _ev = ctxstore.read_artifact(".atlas", "$ATLAS_SESSION_ID", "det_evidence.json")
  except Exception:
      _ev = {}
  adv = _ev.get("lintlens_advisory", [])
  if adv:
      lines = "\n".join("- [%s/%s] %s%s: %s" % (
          a["lane"], a["tool"], a["path"] or "", (":%d" % a["line"]) if a["line"] else "",
          a["message"]) for a in adv)
      sys.stdout.write(safewrap.wrap_untrusted("lintlens-advisory",
          "Advisory lint (NOT a gate -- informational only):\n" + lines) + "\n")
  # R1. Same firewall, same reason: these are filenames from the TARGET repo, so
  # they are untrusted text, and the convention behind them is not the target's.
  # The wording is explicit that nothing should be renamed, because the blocking
  # version of this message used to tell an autonomous coder exactly that.
  docs_adv = _ev.get("docs_naming_advisory", [])
  if docs_adv:
      sys.stdout.write(safewrap.wrap_untrusted("docs-naming-advisory",
          "Advisory doc naming (NOT a gate). This convention is atlas's own and "
          "this repository never adopted it -- do NOT rename anything on this "
          "basis:\n" + "\n".join("- " + str(d) for d in docs_adv)) + "\n")
  ctxstore.advance(".atlas", "$ATLAS_SESSION_ID", "OUTPUT", verdict=status)
  st = ctxstore.get_state(".atlas", "$ATLAS_SESSION_ID")
  print(json.dumps({"status": status, "missing": verdict.missing_stages(st)}))
  PY
  ```
  If `missing` is non-empty, an earlier transition's `advance` was skipped (or its state write
  was lost after the ledger line). When the ledger itself lacks the stage, the fold above has
  already made the status ⚠️ UNVERIFIED (`stale-verdict` names the missing stage). **Record the missing
  mandatory key(s) only** — note them in the status — and do **NOT** re-execute the stage's work:
  re-running CODED would mutate the diff after VERIFIED and void the gate.
  **Never "repair" the gap by calling `advance` for the missing stage.** `ctxstore.advance` has one
  mechanism, `st["current_state"] = stage`, so that call rewinds a terminated, human-gated run to a
  non-terminal state and hands it back to the resume path — and it appends a ledger line out of
  order, which `floorsynth.stale_verdict_defects` folds into a blocking CRITICAL at OUTPUT, after
  REFINE, where nothing can remedy it. Measured: `current_state` `OUTPUT` → `GROUNDED`, the run
  becomes resumable again, and the fold returns one `stale-verdict` CRITICAL. A missing key is a
  reporting fact, never something to write over.
- **Present the labelled STOP block** (this is the deliverable — never the raw diff):
  - Status header: **`✅ VERIFIED`** (status `OK`) or **`⚠️ UNVERIFIED`** (status `UNVERIFIED`).
  - If `⚠️ UNVERIFIED`: list the **residual blocking (CRITICAL/HIGH) defects** from
    `merged_critic.json` and why the gate failed (e.g. `runcheck` red, budget exhausted).
  - The **diff location** (`.atlas/<run_id>/diff.patch`, where `.atlas/<run_id>` is what `ctxstore.run_dir` resolves the session handle to — and the isolated worktree/branch
    path if headless).
  - **Advisory lint (informational, NEVER a gate).** The SAFE-2-wrapped `lintlens-advisory` note
    printed above is shown as a non-blocking hint; if a REFINE pass is already running for a real
    (gate-blocking) defect, the same lines are appended — SAFE-2-wrapped — to the coder's fix-hint,
    but advisory lint **never by itself triggers a REFINE**.
  - **Tool-use completeness (informational, NEVER a gate).** Alongside the `missing_stages`
    completeness reporting above, surface the ContextGraph's *tool-use* completeness so a missing
    dispatch marker is visible to the human. Read the graph the same way CODED does —
    `contextgraph.project(".atlas", "$ATLAS_SESSION_ID")` (base `.atlas`, run_id
    `$ATLAS_SESSION_ID` — the **same** ledger coordinates every `ctxstore`/GRAPH_LOOKUP call uses;
    no invented base/run_id) — and read its `used_tools` and `partial_stages` fields. On a normal
    run every dispatch recorded its stage-tagged `tool_call` marker (the REQUIRED GROUNDED + CODED
    markers above), so `used_tools == "COMPLETE"` and this line is omitted. If
    `used_tools == "PARTIAL"` (equivalently `partial_stages` is non-empty), a **dispatched stage has
    no recorded `tool_call` marker** — a recording gap between that dispatch and its
    `ctxevents.record` (a crash/skip), not a per-run anomaly — so add ONE informational line to the
    summary, e.g. `⚠️ tool-use completeness: PARTIAL — dispatched stage(s) with no recorded tool_call
    marker: <partial_stages>`. This is **DATA about the run** — trusted stage names plus the
    `used_tools` literal — so it is surfaced directly; it is **NOT** the untrusted tool/error node
    text (`untrusted_output`/`untrusted_text` stay SAFE-2-wrapped and are **never** surfaced here).
    It is purely **informational for the human's judgment**: it does **NOT** compute pass/fail, does
    **NOT** gate (the OUTPUT human gate, the COMPLETION INVARIANT and the NO-LLM-verdict rule are
    untouched), and an empty/unreadable graph **degrades to nothing** (omit the line; the summary
    still ships — `used_tools == "COMPLETE"` likewise surfaces no warning):
    ```
    python3 -c \
      "import json,sys; from scripts import contextgraph; g=contextgraph.project('.atlas','$ATLAS_SESSION_ID'); sys.stdout.write('[!] tool-use completeness: PARTIAL - dispatched stage(s) with no recorded tool_call marker: '+', '.join(g['partial_stages'])) if g.get('used_tools')=='PARTIAL' else None" \
      2>/dev/null || true    # empty/unreadable graph -> no line; the summary still ships
    ```
  - **Low-effort critic reviews (informational, NEVER a gate, #69).** List the critic dispatches
    whose recorded duration, or stated tokens against the measured packet size, fall below the
    named thresholds in `scripts/dispatchlog.py` (a record carries the duration and tokens only
    when the host stated them):
    ```
    python3 -m scripts.dispatchlog low-effort .atlas "$ATLAS_SESSION_ID" 2>/dev/null || true
    ```
    When it prints `LOW_EFFORT_CRITIC` lines, add ONE informational line to the summary naming
    each flagged critic by role, assigned id and its numbers — the only tokens the command prints,
    each validated — and add nothing when it prints nothing. It reads only the run's dispatch
    records: it never feeds `verdict.merge`, `verdict.gate` or a floor synthesizer, never changes
    the status, and never triggers a REFINE.
  - **Predicate coverage (informational, NEVER a gate).** Add ONE line to the summary, AFTER
    `status` is computed above, printed verbatim on every run as a **fixed literal**:
    `predicate coverage: not measured for this run — the deterministic floor's blocking predicates
    all execute here, but how often they fire on honest input is measured out of band, against a
    recorded corpus, in the atlas-orchestrator repository itself; a silent floor is therefore not by itself
    evidence that a predicate would have caught anything.` It reads **NO file** — not the ledger,
    not the reviewed tree, not any record in either repository — interpolates nothing, computes
    **NO** pass/fail, and adds **NO** key to `gate_results`. That constraint is the substance of the
    line, not decoration: anything read here would enter the orchestrator's context on the very turn
    it prints the verdict, which is exactly the class of defect this floor exists to close.
- **Do NOT auto-apply** any change to a real tree.
  - **Interactive:** after the block, call `AskUserQuestion` — **Apply / Discard — or type anything
    else to discard** —

    > **A4 — `Refine further` named an edge the state machine does not have.** `OUTPUT` has **no
    > outgoing transitions at all**: `fsm.legal_transition("OUTPUT", *)` is `False` for every stage.
    > Offering it invited the orchestrator to improvise a move the machine refuses, at the one gate
    > where improvising is most expensive. **A further pass requires a new run** — creating a real
    > post-OUTPUT refine would need a declared `OUTPUT → CODED` edge plus a stale-verdict
    > normalization rule, i.e. a machine change with its own challenge, not a menu item.
    >
    > **A9 applies here too**: an unmatched, empty or dismissed answer is a **Discard** — never an
    > Apply. The same host-appended free-text option exists at this gate, and this is the gate that
    > touches the user's tree.
    >
    > **`revert` at this gate is the HUMAN's action, not the tool's.**
    > `rollback_driver.sanctioned_rollback` returns `True` only for a target inside
    > `.atlas/<run_id>/worktree`, so on an interactive run — the one where your real tree was
    > touched — no code path can perform it, and `SKILL.md` forbids the orchestrator from
    > improvising one. State the residual and the exact paths; **do not offer to undo what nothing
    > here can undo.**
    >
    > **The cancelled/discarded OUTPUT record must be the LAST ledger line — append nothing after
    > it.** A record written past a terminal state is what `floorsynth.stale_verdict_defects` exists
    > to catch, and an orchestrator that "tidies up" after the gate manufactures exactly that shape.
    **before any merge**. (Sanctioned pause 3.) Never merge without an explicit answer. If a
    rollback is warranted (the headless-only `git reset` is unavailable on the real tree), the same
    gate offers the human an explicit **revert / keep / discard** choice on the residual change —
    atlas-orchestrator never auto-resets an interactive tree.
  - **Headless (`-p`):** print the block and **halt**. The change sits in the isolated
    worktree/sandbox for a human to review and merge; you never merge it yourself.
- **OUTPUT is terminal.** The run is complete when its ledger records `OUTPUT`
  (`current_state == "OUTPUT"`), which is exactly what the resume rule keys off to skip a finished
  run. Do **not** advance past OUTPUT. This is the one place ending your turn is correct.

---

