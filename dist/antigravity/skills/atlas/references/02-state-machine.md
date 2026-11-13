## State machine

Canonical stages (`ctxstore.STAGES`, single source of truth — never invent a stage name):
`INIT → INTENT_CAPTURED → [CLARIFY] → TRIAGED → GROUNDED → CODED → VERIFIED → [REFINE]* → OUTPUT`.
Mandatory (ledger once each, in order): `INIT, INTENT_CAPTURED, TRIAGED, GROUNDED, CODED, VERIFIED,
OUTPUT`. Conditional: `CLARIFY` (iff the ambiguity trigger fires), `REFINE` (count = the authoritative
refine-pass counter).

