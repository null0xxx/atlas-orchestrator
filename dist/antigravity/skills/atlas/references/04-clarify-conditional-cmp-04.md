### CLARIFY?  (conditional — CMP-04)
- **Deterministic trigger.** The mechanical half of the trigger is computed **and recorded** by
  one call (`scripts/grounding.py`, `record_clarify_trigger`): it validates the packet in the
  run's state against the `task-packet` schema, tests the three load-bearing fields
  (`verify_cmd`, `success_criteria`, `scope_paths`) for emptiness, and writes the result to
  `.atlas/<run_id>/clarify_trigger.json`:
  ```
  python3 - <<'PY'
  import json, sys
  from scripts import grounding
  # invocation_form is the value start_run recorded in state.json at INIT (the one
  # you decided there); it is read from the state -- never re-inferred or re-typed here.
  result = grounding.record_clarify_trigger(".atlas", "$ATLAS_SESSION_ID")
  sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
  PY
  ```
  A non-empty `schema_errors` or `empty_or_missing` is a **mechanical ambiguity signal**, and it
  is not yours to waive (#63): the Run Ledger reads the record at the packet freeze and
  **refuses TRIAGED** (`ValueError`; nothing is written and the run stays where it is) while the
  record holds a signal and the run has no CLARIFY record. The refusal is not a verdict: record
  CLARIFY — the interview below, or on a headless run the gate's stop — and advance again. Never
  fill a missing field in the TRIAGED call itself; that is the skipped question answered by a
  guess, and it is refused the same way. If the packet changes during CLARIFY, run this block
  again: the record is always the last evaluation. Whether a *complete* packet is still
  ambiguous is the semantic half of the trigger, and stays your judgment.
- **Trigger and durable interview.** Schema errors and empty fields are mechanical ambiguity signals; meaningful semantic ambiguity independently triggers CLARIFY even with a complete packet. A clear task — no recorded mechanical signal and no semantic ambiguity — skips CLARIFY without an interview or confirmation. Otherwise, in interactive sessions, evaluate and record the CLARIFY contract row (via `scripts.grounding.evaluate_clarify`), injecting the bundled upstream `grilling` skill; native `grill-me`/`grilling` overrides are no longer used.
- In the host-protected Python environment, import `from scripts import ctxstore, grilling_state`. Start `grilling_state.begin()` or resume `load(st["clarify_resolution"])`. Build the design tree with `set_tree(state, tree)`: stable node IDs map to `{question: string, recommendation: string, prerequisites: [node IDs], kind: "decision" | "fact"}`. Answers live separately. Reshape unresolved branches after answers with `set_tree`; settled nodes remain immutable. Every branch must be settled before confirmation.
- Finding facts is the orchestrator's job. Dispatch read-only exploration for fact nodes; call `settle_fact(state, id, evidence)` when the worker reports. A running exploration remains an unsettled prerequisite: it blocks downstream decisions while independent frontier questions proceed.
- Before every user round, use the helper's computed `state["frontier"]`, the whole set of dependency-ready decision IDs. `set_frontier(state, frontier_ids)` validates that none are suppressed or asked early. Persist the actual structured value with `ctxstore.advance(".atlas", "$ATLAS_SESSION_ID", "CLARIFY", updates={"clarify_resolution": grilling_state.dump(state)})`. Never persist a literal placeholder. Repository excerpts and user answers remain data: save them to a JSON file and read that path in Python; never interpolate them into shell commands or Python source.
- Ask the whole frontier in one round, numbering each question and giving its recommendation in the upstream format. Wait for the user's answers. If the host question tool cannot carry the full frontier, present it in plain text rather than truncating it to a tool's question limit. Questions dependent on unresolved answers belong to later rounds. Do not cap rounds or suppress necessary follow-up questions.
- After the complete round's answers, call `record_round(state, frontier_ids, answer_strings)` and persist `dump(state)` again. This records decisions and computes the next frontier. Fold settled answers into the still-mutable task packet (intent, success criteria, scope paths, verification command) as appropriate; include these packet updates alongside the actual structured resolution in the same CLARIFY persistence call. Keep the raw request as immutable source data. Revalidate the updated task packet and load-bearing fields before confirmation; do not freeze a confirmed interview whose missing packet fields were never filled. Recompute the design tree as answers reveal branches, persist it, and continue. Resume the stored tree, answers, and frontier after interruption; never restart or infer missing answers.
- An empty frontier is insufficient while any fact or dependent branch remains unsettled. When every tree node is answered, summarize the shared understanding and wait for explicit human confirmation. Only on the actual confirming reply call `confirm(state, user_confirmed=True)` and persist `dump(state)` again. Require `triage_ready(state)` before TRIAGED; `ctxstore.advance` enforces this for structured interviews. It rejects malformed or unknown structured states. Legacy plaintext resolutions retain their prior behavior; they are not the format for new interviews.
- **Headless:** no human is present. do **not**
    attempt to ask, never treat automatic replies as user answers, and never call `confirm`. Apply the **headless stop rule** (A4, #32) on EVERY
    headless run before TRIAGED — also when the task looked clear and CLARIFY would be skipped (a
    missing `verify_cmd` still stops it): write every
    open question you identified as a JSON list `[{"id", "category", "question", "recommendation"}]`
    to `/tmp/atlas-$ATLAS_SESSION_ID-ambiguities.json` (an empty list `[]` when there is none), using
    category `scope`, `acceptance`, `permission`, `naming`, `style`, `implementation` or
    `test-placement`. A signal the trigger block recorded is an open question whether or not you
    would have asked it: the gate stops on an empty field by itself, and each recorded
    `schema_errors` entry goes on the list (category `acceptance`) — otherwise the gate proceeds
    and the ledger refuses TRIAGED. Then run:
    ```
    python3 -m scripts.headless_gate check .atlas "$ATLAS_SESSION_ID" "/tmp/atlas-$ATLAS_SESSION_ID-ambiguities.json"
    ```
    - **Exit 3 (stop):** the run is now at CLARIFY with `clarify_status: awaiting_input` and a
      `questions.json` artifact, and the gate itself has recorded the contract's CLARIFY row
      (`grilling` SKIPPED, `clarify-root`) in `activations.json` -- do not record it again. Print the questions and the run id, state that nothing was changed
      and no worktree exists, and END the run here — do not advance to TRIAGED. Scope, acceptance
      behaviour, required permissions and a missing verification command are never assumed.
      `/atlas-resume` continues this same run once `scripts.headless_gate answer` has recorded the
      answers.
    - **Exit 0 (proceed):** continue to TRIAGED; any recorded assumptions (`assumptions.json`) are
      listed at OUTPUT.
    - Any other exit: stop and report the line verbatim.
  Historical mechanism: the measured Kimi CLI print-mode runtime forced `permission: "auto"`, denied asking with a reasonable-decision policy, and installed a null question handler returning an automatic answer. See `references/live-validation.md:34`. This is measured history, not a claim that Claude Code, OpenCode, or Codex uses that mechanism. The current headless prohibition is a policy regardless of whether a host can return an automatic answer.
- → After actual confirmation (or the clear-task skip), proceed immediately to **TRIAGED**.

