### TRIAGED
- Classify the task (bugfix / feature / refactor / test) and confirm the target is a code tree.
  This is bookkeeping — no subagent, no pause.
- `ctxstore.advance(".atlas","$ATLAS_SESSION_ID","TRIAGED", archetype="<class>")`.
- **External-fact flag (derived, #28).** That same TRIAGED call freezes the packet, and the Run
  Ledger derives `external_fact_question` into `state.json` from the intent as it freezes, by one
  deterministic rule (`scripts/grounding.py` `external_fact_question`): the request flags a question
  with the label `external-fact question:`; the question is the text after the first label, up to
  and including the first `?` (or the end of that line). No label: the field is `""`. You never
  write or edit this field — the ledger refuses it after the freeze. A non-empty flag selects the
  GROUNDED `research` row.
- → After that call returns, proceed immediately to **GROUNDED**.

