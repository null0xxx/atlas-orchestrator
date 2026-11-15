"""Headless stop rule — A4 (#32): when a headless run may assume, and when it must stop.

A headless run has no human to ask, so an open question has two possible outcomes:

- **Proceed on a recorded assumption** only when the answer cannot change what the
  run delivers or how it is judged: ``naming``, ``style``, ``implementation`` (choice
  between equivalent implementations) and ``test-placement``. Each assumption is
  persisted (``assumptions.json``) and surfaced at OUTPUT.
- **Stop at CLARIFY** — before TRIAGED, so before any worktree exists and before the
  user's tree can change — when the question concerns ``scope`` (which files or
  paths), ``acceptance`` behaviour (success criteria missing, unfalsifiable or in
  conflict), a required ``permission`` (network, secrets, writes outside scope,
  destructive operations), or ``verification`` (a code change with no ``verify_cmd``).
  Empty ``scope_paths``/``success_criteria`` and an empty ``verify_cmd`` are mechanical
  stops; an unknown category is treated as blocking. The run records
  ``clarify_status: awaiting_input`` and a ``questions.json`` artifact, stays
  non-terminal, and is continued by ``/atlas-resume`` once answers are supplied
  (``answer``), without asking again.

Pure core: ``evaluate``. Ledger I/O: ``stop``, ``answer``, ``status``. The gate is a
policy over what the ORCHESTRATOR classified; it never reads target content itself.

Activation record (B10, #28). Every headless run that reaches CLARIFY owes the activation
contract's CLARIFY/root row -- ``grilling`` SKIPPED by the headless stop rule. ``stop``
records it (``record_headless_clarify_skip``) under the declared root id ``clarify-root``,
as a ``selected`` row built from ``activation_contract.get_contract_entries`` (so the writer
cannot drift from the contract) plus the gate's own ``observed`` reading. It is written
BEFORE the status flips and is idempotent: a second stop of the same run (a new question
after ``answer``) never duplicates it. A ``proceed`` never reaches CLARIFY and records none.
"""
from __future__ import annotations

import json
import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:  # CLI shim: `python3 scripts/headless_gate.py ...`
    sys.path.insert(0, str(_ROOT))

from scripts import activation_contract, ctxstore, dispatchlog  # noqa: E402

_OPEN_STAGES = frozenset({"INIT", "INTENT_CAPTURED", "CLARIFY"})
_RESERVED = frozenset({"scope-paths", "success-criteria", "verify-cmd"})
PROCEED_CATEGORIES = frozenset({"naming", "style", "implementation", "test-placement"})
STOP_CATEGORIES = frozenset({"scope", "acceptance", "permission", "verification"})
AWAITING, ANSWERED = "awaiting_input", "answered"

#: The mechanical question an empty load-bearing packet field raises, keyed by the field,
#: in the order the gate asks them.
_MECHANICAL_QUESTIONS: dict[str, dict[str, str]] = {
    "scope_paths": {"id": "scope-paths", "category": "scope",
                    "question": "Which files or paths may this change touch?"},
    "success_criteria": {"id": "success-criteria", "category": "acceptance",
                         "question": "What observable behaviour must be true when this is done?"},
    "verify_cmd": {"id": "verify-cmd", "category": "verification",
                   "question": "Which command verifies the change?"},
}
#: The packet fields an empty value of which is a mechanical stop, in that order.
LOAD_BEARING_FIELDS: tuple[str, ...] = tuple(_MECHANICAL_QUESTIONS)


def empty_load_bearing(packet: dict) -> list[str]:
    """The :data:`LOAD_BEARING_FIELDS` that are empty or missing in ``packet`` (pure).

    The ONE emptiness rule (#63): this gate's mechanical questions (``evaluate``) and the
    CLARIFY trigger's ``empty_or_missing`` (``grounding.clarify_trigger``) are both built
    from it, so "the trigger recorded an empty field" and "the gate stops on it" cannot
    drift apart. ``verify_cmd`` is empty when it is blank after stripping; the two lists
    when they are falsy.
    """
    empty = []
    for field in LOAD_BEARING_FIELDS:
        value = packet.get(field)
        if not (str(value or "").strip() if field == "verify_cmd" else value):
            empty.append(field)
    return empty


def _validated(ambiguities) -> list[dict]:
    if not isinstance(ambiguities, list):
        raise ValueError("ambiguities must be a list")
    seen, out = set(), []
    for a in ambiguities:
        if not isinstance(a, dict):
            raise ValueError("each ambiguity must be an object")
        aid, cat, q = a.get("id"), a.get("category"), a.get("question")
        if not (isinstance(aid, str) and aid and isinstance(cat, str) and cat
                and isinstance(q, str) and q):
            raise ValueError("each ambiguity needs a non-empty id, category and question")
        if aid in seen:
            raise ValueError("duplicate ambiguity id %r" % aid)
        if aid in _RESERVED:
            raise ValueError("ambiguity id %r is reserved for the mechanical checks" % aid)
        seen.add(aid)
        out.append(a)
    return out


def evaluate(packet: dict, ambiguities: list) -> dict:
    """``{"decision": "proceed"|"stop", "questions": [...], "assumptions": [...]}`` (pure)."""
    items = _validated(ambiguities)
    questions = [dict(_MECHANICAL_QUESTIONS[field]) for field in empty_load_bearing(packet)]
    assumptions = []
    for a in items:
        if a["category"] in PROCEED_CATEGORIES:
            assumed = a.get("recommendation", "")
            assumptions.append({"id": a["id"], "category": a["category"], "question": a["question"],
                                "assumed": assumed if isinstance(assumed, str) else ""})
        else:  # STOP_CATEGORIES, and any unknown category: never guess
            q = {"id": a["id"], "category": a["category"], "question": a["question"]}
            if isinstance(a.get("recommendation"), str) and a.get("recommendation"):
                q["recommendation"] = a["recommendation"]
            questions.append(q)
    return {"decision": "stop" if questions else "proceed",
            "questions": questions, "assumptions": assumptions}


def _require_open(base: str, key: str) -> dict:
    st = ctxstore.get_state(base, key)
    if st.get("current_state") not in _OPEN_STAGES or st.get("final_status"):
        raise ValueError("run %r is at %s; the headless gate applies only before TRIAGED"
                         % (key, st.get("current_state")))
    return st


def _write(base: str, key: str, name: str, data) -> None:
    ctxstore.write_artifact_atomic(base, key, name, json.dumps(data, sort_keys=True, indent=2))


def record_headless_clarify_skip(base: str, key: str) -> bool:
    """Record the contract's headless CLARIFY/root ``grilling`` SKIPPED row once; True on success.

    The ``selected`` row is the contract row itself plus ``dispatch_id: clarify-root``;
    the ``observed`` row is this gate's reading of it (skill, id, role, stage, status,
    reason). A layer that already holds the row is left alone (idempotent). An empty
    contract (no row to record) returns False -- fail closed, nothing written.
    """
    did = dispatchlog.CLARIFY_ROOT_ID
    rows = activation_contract.get_contract_entries("CLARIFY", "root", interactive=False)
    if not rows:  # fail closed: a contract with no row to record is never a successful record
        sys.stderr.write("headless_gate: the contract yields no CLARIFY/root grilling row\n")
        return False
    ok = True
    for row in rows:
        selected = dict(row, dispatch_id=did)
        observed = {k: selected[k] for k in ("skill", "dispatch_id", "role", "stage", "status", "reason")
                    if k in selected}
        ledger = activation_contract.load_activations(base, key)
        for layer, entry in (("selected", selected), ("observed", observed)):
            if any(isinstance(e, dict) and all(e.get(k) == v for k, v in entry.items())
                   for e in ledger.get(layer, [])):
                continue
            ok = activation_contract.record_activation(base, key, layer, entry) and ok
    return ok


def stop(base: str, key: str, decision: dict) -> None:
    """Persist a stop: CLARIFY with ``awaiting_input`` and ``questions.json``.

    The artifacts -- and the contract's ``grilling`` SKIPPED activation record -- are
    written FIRST and the status LAST, so a crash or a refused record in between never
    leaves a run marked as awaiting input without its questions or its record.
    """
    if decision.get("decision") != "stop" or not decision.get("questions"):
        raise ValueError("only a stop decision with questions can be persisted as a stop")
    _require_open(base, key)
    _write(base, key, "questions.json", {"questions": decision["questions"]})
    _write(base, key, "assumptions.json", decision.get("assumptions", []))
    _write(base, key, "headless_gate.json", {"decision": "stop"})
    if not record_headless_clarify_skip(base, key):
        raise ValueError("could not record the headless CLARIFY grilling SKIPPED activation")
    ctxstore.advance(base, key, "CLARIFY", updates={"clarify_status": AWAITING})


def status(base: str, key: str) -> str:
    """``awaiting_input``, ``answered`` or ``none``."""
    st = ctxstore.get_state(base, key)
    value = st.get("clarify_status")
    return value if value in (AWAITING, ANSWERED) else "none"


#: Mechanical questions whose answers are folded into the packet by ``answer``.
_FOLD = {"scope-paths": "scope_paths", "success-criteria": "success_criteria",
         "verify-cmd": "verify_cmd"}


def answer(base: str, key: str, answers: dict) -> None:
    """Record answers for every outstanding question and fold the mechanical ones.

    ``scope-paths`` (whitespace/comma separated) and ``success-criteria`` (one per
    line) become lists, ``verify-cmd`` the command; the folded packet must then pass
    the mechanical checks, or nothing is recorded. The run continues at CLARIFY.
    """
    if status(base, key) != AWAITING:
        raise ValueError("run %r is not awaiting input" % (key,))
    asked = ctxstore.read_artifact(base, key, "questions.json")
    ids = {q["id"] for q in asked.get("questions", [])}
    if not isinstance(answers, dict) or set(answers) != ids:
        raise ValueError("answers must cover exactly the outstanding questions %s" % sorted(ids))
    if not all(isinstance(v, str) and v.strip() for v in answers.values()):
        raise ValueError("every answer must be a non-empty string")
    st = ctxstore.get_state(base, key)
    updates = {}
    for qid, field in _FOLD.items():
        if qid in answers:
            raw = answers[qid].strip()
            if field == "scope_paths":
                # One path per line or comma; a path never contains whitespace.
                parts = [x.strip() for x in raw.replace(",", "\n").splitlines() if x.strip()]
                if not parts or any(len(x.split()) != 1 for x in parts):
                    raise ValueError("scope paths: one path per line or comma, no spaces")
                updates[field] = parts
            elif field == "success_criteria":
                updates[field] = [x.strip() for x in raw.splitlines() if x.strip()]
            else:
                if "\n" in raw or "\r" in raw:
                    raise ValueError("verify command must be a single line")
                updates[field] = raw
    folded = dict(st, **updates)
    if [q for q in evaluate(folded, [])["questions"]]:
        raise ValueError("the answers do not complete the packet (scope, criteria and "
                         "verify_cmd must all be non-empty)")
    try:
        previous = ctxstore.read_artifact(base, key, "answers.json")
    except (OSError, ValueError):
        previous = {}
    merged = dict(previous if isinstance(previous, dict) else {}, **answers)
    _write(base, key, "answers.json", merged)
    updates["clarify_status"] = ANSWERED
    ctxstore.advance(base, key, "CLARIFY", updates=updates)


def _load(path: str):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))


def main(argv=None) -> int:
    """CLI.

    ``check <base> <key> <ambiguities.json>``: evaluate the run's packet; on a stop,
    persist it and exit 3; on proceed, persist any assumptions and exit 0. Prints the
    decision JSON. ``answer <base> <run_id> <answers.json>``; ``status <base> <key>``.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if len(args) == 4 and args[0] == "check":
            _, base, key, amb = args
            st = _require_open(base, key)
            ambiguities = _load(amb)
            if st.get("clarify_status") == ANSWERED:
                # Already answered questions are never asked again (resume).
                answered = set(ctxstore.read_artifact(base, key, "answers.json") or {})
                ambiguities = [a for a in ambiguities
                               if not (isinstance(a, dict) and a.get("id") in answered)]
            decision = evaluate(st, ambiguities)
            if decision["decision"] == "stop":
                stop(base, key, decision)
            else:
                _write(base, key, "assumptions.json", decision["assumptions"])
                _write(base, key, "headless_gate.json", {"decision": "proceed"})
            sys.stdout.write(json.dumps(decision, sort_keys=True) + "\n")
            return 3 if decision["decision"] == "stop" else 0
        if len(args) == 4 and args[0] == "answer":
            answer(args[1], args[2], _load(args[3]))
            return 0
        if len(args) == 3 and args[0] == "status":
            sys.stdout.write(status(args[1], args[2]) + "\n")
            return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.stderr.write("headless_gate: %s\n" % exc)
        return 2
    sys.stderr.write("usage: headless_gate check <base> <key> <ambiguities.json> | "
                     "answer <base> <run_id> <answers.json> | status <base> <key>\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
