"""Run-shape-aware graph resume for ATLAS-WEAVE (pure decision core).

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


def _resumable(runs: list[dict]) -> list[dict]:
    """Non-terminal root runs (never a weave task sub-run), in run-id order."""
    return sorted((r for r in runs
                   if r.get("state") not in _TERMINAL_RUN_STATES
                   and not is_task_subrun(r.get("run_id", ""))),
                  key=lambda r: r.get("run_id", ""))


def _owned_by(run: dict, session_id: str) -> bool:
    """A run is owned by its recorded owner; a legacy run (no owner) by its own id."""
    owner = run.get("owner")
    return owner == session_id if owner else run.get("run_id") == session_id


def plan_resume(runs: list[dict], session_id: str) -> dict:
    """Decide what ``/atlas-resume`` should do (pure; A2, #30).

    ``runs`` = ``[{run_id, state, has_dag, owner?}]``. Exactly one resumable run owned by
    ``session_id`` -> ``{"action": "resume", "run_id", "kind"}`` (``kind`` is ``"graph"``
    for a run with a plan-DAG, else ``"single"``). Two or more owned, or none owned while
    other sessions' runs are resumable -> ``{"action": "choose", "candidates": [...]}``
    (each ``{run_id, state, kind, owner, foreign}``) so the user decides -- interactive
    resume asks, headless resume stops and lists them. Nothing resumable ->
    ``{"action": "none"}``. Modification time is NEVER an input: guessing the "newest"
    run is how a resume adopted another session's frozen packet (W3-10).
    """
    candidates = _resumable(runs)
    owned = [r for r in candidates if _owned_by(r, session_id)]

    def describe(r):
        return {"run_id": r["run_id"], "state": r.get("state"),
                "kind": "graph" if r.get("has_dag") else "single",
                "owner": r.get("owner") or r["run_id"],
                "foreign": not _owned_by(r, session_id)}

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

    Skips the session-pointer directory and anything that is not a real directory
    holding a parsable ``state.json`` object.
    """
    import json
    import os
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        d = os.path.join(base, name)
        if name == "sessions" or os.path.islink(d) or not os.path.isdir(d):
            continue
        try:
            with open(os.path.join(d, "state.json"), encoding="utf-8") as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict):
            continue
        run = {"run_id": name, "state": st.get("current_state"),
               "has_dag": os.path.isfile(os.path.join(d, "plan.dag.json"))}
        owner = st.get("owner_session_id")
        if isinstance(owner, str) and owner:
            run["owner"] = owner
        out.append(run)
    return out


def main(argv=None) -> int:
    """CLI: ``plan <base> <session_id>`` prints the plan_resume decision as JSON."""
    import json
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3 or args[0] != "plan":
        sys.stderr.write("usage: python3 -m scripts.resume plan <base> <session_id>\n")
        return 2
    sys.stdout.write(json.dumps(plan_resume(scan_runs(args[1]), args[2]), sort_keys=True) + "\n")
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
