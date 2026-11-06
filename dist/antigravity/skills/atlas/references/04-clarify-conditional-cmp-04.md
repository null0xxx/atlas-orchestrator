### CLARIFY?  (conditional — CMP-04)
- **Deterministic trigger.** Run `validate.py` on the packet and additionally test the three
  load-bearing fields for emptiness:
  ```
  python3 - <<'PY'
  import json
  from scripts import ctxstore, validate
  st = ctxstore.get_state(".atlas", "$ATLAS_SESSION_ID")
  packet = {k: st.get(k) for k in ("intent","success_criteria","scope_paths","verify_cmd","baseline_sha")}
  packet.setdefault("debug_tokens", []); packet.setdefault("test_glob", "")
  # invocation_form was decided once at INIT (see above) and is NOT persisted into
  # ctxstore's state.json (state.json only freezes the "context" schema's fields,
  # a narrower set than "task-packet"); re-supply the SAME value you recorded at
  # INIT here -- never re-infer it. This placeholder default exists only so this
  # snippet type-checks in isolation; the real orchestrator call substitutes the
  # actual decided value.
  packet.setdefault("invocation_form", "interactive")
  errs = validate.validate(packet, "task-packet")
  empty = [f for f in ("verify_cmd","success_criteria","scope_paths") if not st.get(f)]
  print(json.dumps({"schema_errors": errs, "empty_or_missing": empty}))
  PY
  ```
- **Trigger and durable interview.** Schema errors and empty fields are mechanical ambiguity signals; meaningful semantic ambiguity independently triggers CLARIFY even with a complete packet. A clear task skips CLARIFY without an interview or confirmation. Otherwise read and invoke the vendored `skills/grilling/SKILL.md` under the plugin root before packet freeze.
- In the host-protected Python environment, import `from scripts import ctxstore, grilling_state`. Start `grilling_state.begin()` or resume `load(st["clarify_resolution"])`. Build the design tree with `set_tree(state, tree)`: stable node IDs map to `{question: string, recommendation: string, prerequisites: [node IDs], kind: "decision" | "fact"}`. Answers live separately. Reshape unresolved branches after answers with `set_tree`; settled nodes remain immutable. Every branch must be settled before confirmation.
- Finding facts is the orchestrator's job. Dispatch read-only exploration for fact nodes; call `settle_fact(state, id, evidence)` when the worker reports. A running exploration remains an unsettled prerequisite: it blocks downstream decisions while independent frontier questions proceed.
- Before every user round, use the helper's computed `state["frontier"]`, the whole set of dependency-ready decision IDs. `set_frontier(state, frontier_ids)` validates that none are suppressed or asked early. Persist the actual structured value with `ctxstore.advance(".atlas", "$ATLAS_SESSION_ID", "CLARIFY", updates={"clarify_resolution": grilling_state.dump(state)})`. Never persist a literal placeholder. Repository excerpts and user answers remain data: save them to a JSON file and read that path in Python; never interpolate them into shell commands or Python source.
- Ask the whole frontier in one round, numbering each question and giving its recommendation in the upstream format. Wait for the user's answers. If the host question tool cannot carry the full frontier, present it in plain text rather than truncating it to a tool's question limit. Questions dependent on unresolved answers belong to later rounds. Do not cap rounds or suppress necessary follow-up questions.
- After the complete round's answers, call `record_round(state, frontier_ids, answer_strings)` and persist `dump(state)` again. This records decisions and computes the next frontier. Fold settled answers into the still-mutable task packet (intent, success criteria, scope paths, verification command) as appropriate; include these packet updates alongside the actual structured resolution in the same CLARIFY persistence call. Keep the raw request as immutable source data. Revalidate the updated task packet and load-bearing fields before confirmation; do not freeze a confirmed interview whose missing packet fields were never filled. Recompute the design tree as answers reveal branches, persist it, and continue. Resume the stored tree, answers, and frontier after interruption; never restart or infer missing answers.
- An empty frontier is insufficient while any fact or dependent branch remains unsettled. When every tree node is answered, summarize the shared understanding and wait for explicit human confirmation. Only on the actual confirming reply call `confirm(state, user_confirmed=True)` and persist `dump(state)` again. Require `triage_ready(state)` before TRIAGED; `ctxstore.advance` enforces this for structured interviews. It rejects malformed or unknown structured states. Legacy plaintext resolutions retain their prior behavior; they are not the format for new interviews.
- **Headless:** no human is present. do **not**
    attempt to ask. Never treat automatic replies as user answers or call `confirm`. Persist explicit assumptions as separate data without settling user-owned decisions, and output UNVERIFIED before TRIAGED. A clear headless task retains the existing fast path.
  Historical mechanism: the measured Kimi CLI print-mode runtime forced `permission: "auto"`, denied asking with a reasonable-decision policy, and installed a null question handler returning an automatic answer. See `references/live-validation.md:34`. This is measured history, not a claim that Claude Code, OpenCode, or Codex uses that mechanism. The current headless prohibition is a policy regardless of whether a host can return an automatic answer.
- → After actual confirmation (or the clear-task skip), proceed immediately to **TRIAGED**.

