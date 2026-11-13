"""Run selection and graph resume for /atlas-resume (pure decision core + one scan).

A2 (#30): ``plan_resume`` decides which run to continue by OWNERSHIP and asks when the
choice is ambiguous; ``scan_runs`` is the one disk read (one level deep, validated run
ids, no modification time). ``run_owner`` is the single ownership rule, also used by
``RunLedger``.

After a turn-kill / compaction the scheduler restarts from the on-disk plan-DAG.
These pure functions re-derive the schedulable state: select the graph ROOT run
among the on-disk runs (never a task sub-run), and reset orphaned RUNNING jobs
(whose in-flight agents died with the turn) back to PENDING so the scheduler
re-dispatches them. Correctness rests on state-as-projection re-derivation, NOT the
unproven resume-by-id. The real .atlas disk scan, atomic plan.dag.json writes,
worktree-reset, and the atlas-resume SKILL prose that sequences them are the ROOT's
deferred I/O (mirrors how prior phases deferred live orchestration).
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys

# Run states past which a run is finished and must not be resumed.
_TERMINAL_RUN_STATES: frozenset[str] = frozenset({"OUTPUT", "DONE"})

#: Public alias. `ctxstore.init_run` needs the SAME set to recognise the H5
#: collision, and a run this module calls resumable while that one calls it
#: finished would be that collision wearing a second face. One definition.
TERMINAL_RUN_STATES = _TERMINAL_RUN_STATES


def is_task_subrun(run_id: str) -> bool:
    """True iff ``run_id`` names a task sub-run (a graph node's isolated run), not the root.

    Sub-runs are keyed ``${SESSION}/tasks/<task_id>`` (P6 hierarchical run_id), so a
    ``/tasks/`` segment marks a subordinate run that resume must never select as root.
    """
    return "/tasks/" in (run_id or "")


#: The single run-id / session-id pattern (also used by ``RunLedger.valid_run_id``).
RUN_ID_RE = re.compile(r"\A(?!-)[A-Za-z0-9._-]{1,128}\Z")
_RUN_ID_RE = RUN_ID_RE


def valid_id(value) -> bool:
    """A safe single path component: matches RUN_ID_RE and is not ``.``/``..``."""
    return isinstance(value, str) and value not in (".", "..") and bool(RUN_ID_RE.match(value))


def run_owner(state, run_id: str) -> str:
    """The session that owns a run; a legacy run (no valid owner recorded) owns itself.

    The single definition of ownership: ``RunLedger.run_owner`` delegates here.
    """
    owner = state.get("owner_session_id") if isinstance(state, dict) else None
    return owner if isinstance(owner, str) and owner else str(run_id)


def _valid_state(state) -> bool:
    return isinstance(state, str) and bool(state)


def _resumable(runs: list[dict]) -> list[dict]:
    """Non-terminal root runs with a valid state (never a weave task sub-run), by run id."""
    return sorted((r for r in runs
                   if _valid_state(r.get("state"))
                   and r.get("state") not in _TERMINAL_RUN_STATES
                   and not is_task_subrun(r.get("run_id", ""))),
                  key=lambda r: r.get("run_id", ""))


def plan_resume(runs: list[dict], session_id: str, adopted_run_id: str | None = None,
                adopted_elsewhere: tuple = ()) -> dict:
    """Decide what ``/atlas-resume`` should do (pure; A2, #30).

    ``runs`` = ``[{run_id, state, has_dag, owner?}]``. ``adopted_run_id`` is the run this
    session adopted with consent (``RunLedger.adoption``); ``adopted_elsewhere`` holds runs
    other sessions adopted, which their original owner may no longer resume silently. Exactly one resumable run owned by
    ``session_id`` -> ``{"action": "resume", "run_id", "kind"}`` (``kind`` is ``"graph"``
    for a run with a plan-DAG, else ``"single"``). Two or more owned, or none owned while
    other sessions' runs are resumable -> ``{"action": "choose", "candidates": [...]}``
    (each ``{run_id, state, kind, owner, foreign}``) so the user decides -- interactive
    resume asks, headless resume stops and lists them. Nothing resumable ->
    ``{"action": "none"}``. Modification time is NEVER an input: guessing the "newest"
    run is how a resume adopted another session's frozen packet (W3-10).
    """
    candidates = _resumable(runs)

    def _owned_by(run: dict) -> bool:
        # A run this session adopted with explicit consent is its to drive; a run
        # another session adopted is no longer the original owner's to drive alone;
        # otherwise the recorded owner decides (the same rule as activate_run).
        rid = run.get("run_id", "")
        if adopted_run_id and rid == adopted_run_id:
            return True
        if rid in adopted_elsewhere:
            return False
        return run_owner({"owner_session_id": run.get("owner")}, rid) == session_id

    owned = [r for r in candidates if _owned_by(r)]

    def describe(r):
        return {"run_id": r["run_id"], "state": r.get("state"),
                "kind": "graph" if r.get("has_dag") else "single",
                "owner": run_owner({"owner_session_id": r.get("owner")}, r["run_id"]),
                "foreign": not _owned_by(r)}

    if len(owned) == 1:
        r = owned[0]
        return {"action": "resume", "run_id": r["run_id"],
                "kind": "graph" if r.get("has_dag") else "single"}
    if owned:
        return {"action": "choose", "candidates": [describe(r) for r in owned]}
    if candidates:
        return {"action": "choose", "candidates": [describe(r) for r in candidates]}
    return {"action": "none"}


def select_graph_run(runs: list[dict], session_id: str) -> str | None:
    """The graph ROOT run to resume, only when the choice is unambiguous (or None).

    Kept for callers of the pre-A2 API: it returns a run only when ``plan_resume``
    restricted to DAG-carrying runs says ``resume``; every ambiguous case is ``None``,
    never an mtime guess.
    """
    plan = plan_resume([r for r in runs if r.get("has_dag")], session_id)
    return plan["run_id"] if plan["action"] == "resume" else None


def scan_runs(base: str) -> list[dict]:
    """Root-level run descriptors under ``base`` (I/O; one level deep, no mtime).

    A directory is listed only if its name is a valid run id, it is a real directory
    (not a symlink, not the session-pointer dir) and its ``state.json`` is an object
    whose ``current_state`` is a non-empty string. ``owner`` is included only when a
    valid owner is recorded. Anything else is skipped, never guessed at.
    """
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        d = os.path.join(base, name)
        if (name == "sessions" or not valid_id(name)
                or os.path.islink(d) or not os.path.isdir(d)):
            continue
        try:
            with open(os.path.join(d, "state.json"), encoding="utf-8") as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or not _valid_state(st.get("current_state")):
            continue
        machine = None
        mp = os.path.join(d, "machine.json")
        # The marker only matters before a weave has its DAG (A4, #32), so it is
        # honoured only in the pre-freeze stages; afterwards plan.dag.json decides.
        if (st["current_state"] in ("INIT", "INTENT_CAPTURED", "CLARIFY")
                and os.path.isfile(mp) and not os.path.islink(mp)):
            try:
                with open(mp, encoding="utf-8") as fh:
                    m = json.load(fh)
                machine = m.get("machine") if isinstance(m, dict) else None
            except (OSError, ValueError):
                machine = None
        # A weave root is a graph run even before its plan-DAG exists (A4, #32).
        run = {"run_id": name, "state": st["current_state"],
               "has_dag": os.path.isfile(os.path.join(d, "plan.dag.json")) or machine == "weave"
               or st.get("machine") == "weave"}   # B10: start_run's first-write stamp
        owner = st.get("owner_session_id")
        if valid_id(owner):
            run["owner"] = owner
        out.append(run)
    return out


def adoptions(base: str) -> dict[str, str]:
    """``{session_id: run_id}`` for every validated adoption recorded under ``base``."""
    from scripts.run_ledger import RunLedger  # lazy: run_ledger imports this module
    out = {}
    try:
        names = sorted(os.listdir(os.path.join(base, "sessions")))
    except OSError:
        return out
    for fname in names:
        sid = fname[:-5] if fname.endswith(".json") else ""
        if valid_id(sid):
            found = RunLedger.adoption(base, sid)
            if found:
                out[sid] = found[0]
    return out


def main(argv=None) -> int:
    """CLI: ``plan <base> <session_id> [--run <run_id>]`` prints the decision as JSON.

    ``--run`` names one run explicitly (e.g. a headless answer to a ``choose``, or a
    run stopped for input by A4): it is resumed when the session owns it, offered as a
    single ``choose`` candidate when it is foreign, and ``none`` when it is not a
    resumable run.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    explicit = None
    if len(args) == 5 and args[3] == "--run":
        explicit = args[4]
        args = args[:3]
    if len(args) != 3 or args[0] != "plan":
        sys.stderr.write("usage: python3 -m scripts.resume plan <base> <session_id> [--run <run_id>]\n")
        return 2
    _, base, session_id = args
    runs = scan_runs(base)
    if explicit is not None:
        runs = [r for r in runs if r["run_id"] == explicit]
    adopted = adoptions(base)
    plan = plan_resume(runs, session_id, adopted.get(session_id),
                       tuple(r for s, r in adopted.items() if s != session_id))
    sys.stdout.write(json.dumps(plan, sort_keys=True) + "\n")
    return 0


def resume(dag: dict) -> dict:
    """Reset orphaned RUNNING jobs to PENDING for a fresh scheduler start (pure).

    After a turn-kill/compaction every RUNNING job is orphaned (its agent died with the
    turn), so reset it to PENDING and clear its lease — the scheduler then re-derives the
    frontier (``plandag.ready_jobs``) and re-dispatches it. Deliberately does NOT
    ``attempts++`` (a compaction is not an agent failure; a genuinely-stuck job is still
    bounded by the live lease-clock ``scheduler.reap_expired``) and NOT refund gas
    (charge-at-dispatch: the interrupted dispatch already spent its fuel, so re-dispatch is
    bounded by the gas budget — halting preserved, fuel never re-lent). Idempotent: a dag
    with no RUNNING jobs is returned unchanged. Terminal (DONE/FAILED) and PENDING jobs are
    untouched, so no job is ever dropped.

    PRECONDITION (for the deferred receipt layer): the lease token f"{job_id}#{attempts}" does
    NOT rotate across a resume (attempts is unchanged), so a killed turn's in-flight receipts
    MUST NOT be delivered after resume — they would pass lease_valid against the re-dispatched
    attempt. This holds because an orphaned agent dies with the turn; the atlas-resume SKILL
    wiring must honor it.
    """
    out = copy.deepcopy(dag)
    for job in out.get("jobs", []):
        if job.get("state") == "RUNNING":
            job.pop("lease", None)
            job["state"] = "PENDING"
    return out


if __name__ == "__main__":
    import sys
    sys.exit(main())
