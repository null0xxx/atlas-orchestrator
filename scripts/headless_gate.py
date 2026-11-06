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
"""
from __future__ import annotations

import json
import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:  # CLI shim: `python3 scripts/headless_gate.py ...`
    sys.path.insert(0, str(_ROOT))

from scripts import ctxstore  # noqa: E402

PROCEED_CATEGORIES = frozenset({"naming", "style", "implementation", "test-placement"})
STOP_CATEGORIES = frozenset({"scope", "acceptance", "permission", "verification"})
AWAITING, ANSWERED = "awaiting_input", "answered"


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
        seen.add(aid)
        out.append(a)
    return out


def evaluate(packet: dict, ambiguities: list) -> dict:
    """``{"decision": "proceed"|"stop", "questions": [...], "assumptions": [...]}`` (pure)."""
    items = _validated(ambiguities)
    questions, assumptions = [], []
    if not packet.get("scope_paths"):
        questions.append({"id": "scope-paths", "category": "scope",
                          "question": "Which files or paths may this change touch?"})
    if not packet.get("success_criteria"):
        questions.append({"id": "success-criteria", "category": "acceptance",
                          "question": "What observable behaviour must be true when this is done?"})
    if not str(packet.get("verify_cmd") or "").strip():
        questions.append({"id": "verify-cmd", "category": "verification",
                          "question": "Which command verifies the change?"})
    for a in items:
        if a["category"] in PROCEED_CATEGORIES:
            assumptions.append({"id": a["id"], "category": a["category"], "question": a["question"],
                                "assumed": a.get("recommendation", "")})
        else:  # STOP_CATEGORIES, and any unknown category: never guess
            q = {"id": a["id"], "category": a["category"], "question": a["question"]}
            if a.get("recommendation"):
                q["recommendation"] = a["recommendation"]
            questions.append(q)
    return {"decision": "stop" if questions else "proceed",
            "questions": questions, "assumptions": assumptions}


def stop(base: str, key: str, decision: dict) -> None:
    """Persist a stop: CLARIFY with ``awaiting_input`` and ``questions.json``."""
    if decision.get("decision") != "stop" or not decision.get("questions"):
        raise ValueError("only a stop decision with questions can be persisted as a stop")
    ctxstore.write_artifact(base, key, "questions.json", {"questions": decision["questions"],
                                                          "assumptions": decision.get("assumptions", [])})
    ctxstore.advance(base, key, "CLARIFY", updates={"clarify_status": AWAITING})


def status(base: str, key: str) -> str:
    """``awaiting_input``, ``answered`` or ``none``."""
    st = ctxstore.get_state(base, key)
    value = st.get("clarify_status")
    return value if value in (AWAITING, ANSWERED) else "none"


def answer(base: str, key: str, answers: dict) -> None:
    """Record answers for every outstanding question; the run then continues at CLARIFY."""
    if status(base, key) != AWAITING:
        raise ValueError("run %r is not awaiting input" % (key,))
    asked = ctxstore.read_artifact(base, key, "questions.json")
    ids = {q["id"] for q in asked.get("questions", [])}
    if not isinstance(answers, dict) or set(answers) != ids:
        raise ValueError("answers must cover exactly the questions %s" % sorted(ids))
    if not all(isinstance(v, str) and v.strip() for v in answers.values()):
        raise ValueError("every answer must be a non-empty string")
    ctxstore.write_artifact(base, key, "answers.json", answers)
    ctxstore.advance(base, key, "CLARIFY", updates={"clarify_status": ANSWERED})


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
            st = ctxstore.get_state(base, key)
            decision = evaluate(st, _load(amb))
            if decision["decision"] == "stop":
                stop(base, key, decision)
            elif decision["assumptions"]:
                ctxstore.write_artifact(base, key, "assumptions.json", decision["assumptions"])
            sys.stdout.write(json.dumps(decision, sort_keys=True) + "\n")
            return 3 if decision["decision"] == "stop" else 0
        if len(args) == 4 and args[0] == "answer":
            answer(args[1], args[2], _load(args[3]))
            return 0
        if len(args) == 3 and args[0] == "status":
            sys.stdout.write(status(args[1], args[2]) + "\n")
            return 0
    except (OSError, ValueError, KeyError) as exc:
        sys.stderr.write("headless_gate: %s\n" % exc)
        return 2
    sys.stderr.write("usage: headless_gate check <base> <key> <ambiguities.json> | "
                     "answer <base> <run_id> <answers.json> | status <base> <key>\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
