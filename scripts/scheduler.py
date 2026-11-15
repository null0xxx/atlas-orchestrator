"""Pure decision core for the ATLAS-WEAVE flat-W=3 work-stealing scheduler.

NO orchestration/LLM/I/O — only deterministic functions over plain dag dicts (+
scalar inputs like ``free_mb`` and a receipt). The ROOT owns the deferred "hands":
the real Agent dispatch, the git-apply union, the suite-runner, the live ``free -m``
sample, and the lease clock. Gas is charged at DISPATCH and attempts incremented at
REQUEUE (both capped) so the §7 lexicographic measure strictly decreases — see §7 of
references/atlas-weave.md. Mirrors P6/P7/P10 (pure cores first; live wiring deferred).

A RAISED MEMORY CAP (#67 c). A packet may raise ``mem_limit_mb`` above the default
the §6 model budgets a build at. That cap applies to every node's own lens 5 and to the
INTEGRATE suite, and nodes verify side by side, so the part above the default
(:func:`verify_excess_mb`) is reserved ONCE PER JOB THAT MAY VERIFY AT THE SAME TIME —
in flight or newly admitted — against the dynamic free floor (:func:`can_admit`). The
SKILL only hands the run's resolved cap to :func:`plan_wave`; it computes nothing. A
run that sets no cap, or one at or below the default, plans exactly the waves it
always planned.
"""
from __future__ import annotations

import copy

from scripts import plandag, runlimits, verdict

# §6 memory model (host-calibrated; the ROOT's live free -m >=FREE_FLOOR_MB is the
# true OOM backstop — a mis-estimate degrades the wave to 1, never OOMs).
ROOT_RSS_MB: int = 1024
CEILING_MB: int = 4608          # 4.5 GB usable (0.5 below the ~5 GB observed-OOM line)
FREE_FLOOR_MB: int = 3072       # keep >=3 GB free at all times
W_MAX: int = 3

RSS_MB: dict[str, int] = {"read_only": 700, "coder": 1300, "build": 2048}

# Map both job kinds and node kinds to an RSS class. INTEGRATION -> build because the
# integration job runs the ~2 GB union-suite build. Unknown -> build (worst-case, so the
# ceiling is never under-counted).
KIND_CLASS: dict[str, str] = {
    "SCOUT": "read_only", "CRITIC": "read_only", "DECOMPOSE": "read_only",
    "DRAFT": "coder", "CODE": "coder", "LEAF": "coder",
    "BUILD": "build", "INTEGRATE": "build", "INTEGRATION": "build",
}


#: The RSS classes that never run ``verify_cmd``. Every other class does (a LEAF node is
#: a whole inner atlas run, lens 5 included; a build IS the suite), so only those
#: reserve the part of a raised memory cap above the default. An unknown kind is
#: ``build`` and therefore reserves it: worst case, never under-counted.
_NON_VERIFYING_CLASSES: frozenset[str] = frozenset({"read_only"})


def job_class(job: dict) -> str:
    """Map a job/node ``kind`` to its RSS class; an unknown/absent kind is ``build`` (worst-case)."""
    return KIND_CLASS.get(job.get("kind", ""), "build")


def class_rss_mb(cls: str) -> int:
    """Return the §6 resident cost (MB) of an RSS class; unknown class -> build cost."""
    return RSS_MB.get(cls, RSS_MB["build"])


def may_verify(cls: str) -> bool:
    """True iff a job of RSS class ``cls`` runs ``verify_cmd`` under the run's memory cap."""
    return cls not in _NON_VERIFYING_CLASSES


def verify_excess_mb(mem_limit_mb: int | None) -> int:
    """MB one verifying job may use ABOVE what §6 budgets, under the run's memory cap.

    ``None`` (the run set no cap) and any cap at or below
    ``runlimits.DEFAULT_MEM_LIMIT_MB`` give 0: a lowered cap frees nothing the model
    counted. A raised cap gives the part above the default — at most 6144 MB at the
    packet ceiling. The cap is judged by the packet's own rule
    (``runlimits.require_value``): a value that is not a plain integer inside the
    bounds raises ``ValueError`` and is never clamped, because an admission decision
    taken from a bad cap is a caller bug, not a degraded mode.
    """
    if mem_limit_mb is None:
        return 0
    cap = runlimits.require_value("mem_limit_mb", mem_limit_mb)
    return max(0, cap - runlimits.DEFAULT_MEM_LIMIT_MB)


def running_jobs(dag: dict) -> list[dict]:
    """Order-stable list of jobs currently ``RUNNING`` — the in-flight footprint source."""
    return [j for j in dag.get("jobs", []) if j.get("state") == "RUNNING"]


def in_flight_acc(dag: dict) -> dict:
    """Seed a budget accumulator from the RUNNING jobs.

    ``{count, rss_mb, new_rss_mb, verifying, has_build, has_coder}``. ``new_rss_mb``
    starts at 0 because the in-flight jobs' RSS is already reflected in the live
    ``free_mb`` sample (so the free-floor gate must not double-count them). ``rss_mb``
    DOES include them, for the absolute ceiling check. ``verifying`` counts the jobs
    that may run ``verify_cmd`` (:func:`may_verify`) and DOES include the in-flight
    ones: the sample is taken before such a job reaches its own lens 5, so the extra a
    raised cap allows it is still to come.
    """
    acc = {"count": 0, "rss_mb": 0, "new_rss_mb": 0, "verifying": 0,
           "has_build": False, "has_coder": False}
    for job in running_jobs(dag):
        cls = job_class(job)
        acc["count"] += 1
        acc["rss_mb"] += class_rss_mb(cls)
        acc["verifying"] += 1 if may_verify(cls) else 0
        if cls == "build":
            acc["has_build"] = True
        elif cls == "coder":
            acc["has_coder"] = True
    return acc


def can_admit(acc: dict, job: dict, free_mb: int, excess_mb: int = 0) -> bool:
    """The full §6 admission conjunction for adding ``job`` to the current wave.

    ``count < W_MAX`` AND ``ROOT_RSS_MB + acc.rss_mb + rss <= CEILING_MB`` (absolute
    ceiling, builds included) AND ``free_mb - (acc.new_rss_mb + rss) - reserved >=
    FREE_FLOOR_MB`` (dynamic free floor over only the NEW jobs) AND the structural rule:
    a build forbids any 2nd build OR any coder; a coder forbids any build. The structural
    rule is load-bearing — ``build+coder`` (1024+2048+1300=4372) passes the numeric
    ceiling and is forbidden ONLY here.

    ``excess_mb`` is :func:`verify_excess_mb` of the run's memory cap (0 for a run that
    did not raise it, which makes ``reserved`` 0 and this the long-standing rule).
    ``reserved = excess_mb * (acc.verifying + 1 if job may verify)``: one share for
    every job that may run ``verify_cmd`` at the same time, in flight or already in
    this wave, plus one for ``job`` itself. It counts against the free floor only — the
    static ceiling models agent RSS on the calibration host and is unchanged.
    """
    cls = job_class(job)
    rss = class_rss_mb(cls)
    verifying = acc.get("verifying", 0) + (1 if may_verify(cls) else 0)
    if acc["count"] >= W_MAX:
        return False
    if ROOT_RSS_MB + acc["rss_mb"] + rss > CEILING_MB:
        return False
    if free_mb - (acc["new_rss_mb"] + rss) - excess_mb * verifying < FREE_FLOOR_MB:
        return False
    if cls == "build" and (acc["has_build"] or acc["has_coder"]):
        return False
    if cls == "coder" and acc["has_build"]:
        return False
    return True


def admit(acc: dict, job: dict) -> dict:
    """Return a NEW accumulator with ``job`` folded in (pure; input untouched)."""
    cls = job_class(job)
    rss = class_rss_mb(cls)
    out = dict(acc)
    out["count"] = acc["count"] + 1
    out["rss_mb"] = acc["rss_mb"] + rss
    out["new_rss_mb"] = acc["new_rss_mb"] + rss
    out["verifying"] = acc.get("verifying", 0) + (1 if may_verify(cls) else 0)
    out["has_build"] = acc["has_build"] or cls == "build"
    out["has_coder"] = acc["has_coder"] or cls == "coder"
    return out


def wave_width(free_mb: int, in_flight_rss_mb: int = 0) -> int:
    """Advisory scalar §6 width for the homogeneous read-only case (docs/tests).

    The AUTHORITATIVE class-aware selector is ``plan_wave`` via ``can_admit``; this is
    the projection: ``max(0, min(W_MAX, ceiling-room//700, free-room//700))``.
    """
    unit = RSS_MB["read_only"]
    by_ceiling = (CEILING_MB - ROOT_RSS_MB - in_flight_rss_mb) // unit
    by_free = (free_mb - FREE_FLOOR_MB) // unit
    return max(0, min(W_MAX, by_ceiling, by_free))


def plan_wave(dag: dict, free_mb: int, mem_limit_mb: int | None = None) -> list[dict]:
    """Pick the next wave: ready jobs greedily admitted under §6, capped at remaining gas.

    ``mem_limit_mb`` is the run's resolved memory cap for ``verify_cmd``
    (``runlimits.resolve(state)["mem_limit_mb"]``); ``None`` or the default leaves every
    decision as it was. A raised cap reserves :func:`verify_excess_mb` per verifying
    job (see :func:`can_admit`), so two nodes are admitted side by side only where both
    raised caps fit. A cap outside the packet bounds raises ``ValueError``.

    Folds ``plandag.ready_jobs(dag)`` through ``can_admit``/``admit`` against the
    in-flight accumulator; the wave is capped at ``min(W_MAX - running, gas_remaining)``
    so it never dispatches more jobs than remaining gas (the charge-on-dispatch bound).
    Progress floor: if the wave would be empty AND nothing is RUNNING AND ready jobs
    exist AND gas remains, admit the single smallest-RSS-class ready job (justified
    against the STATIC ceiling — max single job = root+build = 3072 MB < 4608; the
    root's live ``free -m`` re-check is the true OOM veto). The floor holds under a
    raised cap too: an idle pool always moves, one job at a time, and that one job is
    bounded by the cap itself. Order-stable.
    """
    excess_mb = verify_excess_mb(mem_limit_mb)
    ready = plandag.ready_jobs(dag)
    acc = in_flight_acc(dag)
    gas = dag.get("meta", {}).get("gas_remaining", 0)
    cap = min(W_MAX - acc["count"], gas)
    wave: list[dict] = []
    for job in ready:
        if len(wave) >= cap:
            break
        if can_admit(acc, job, free_mb, excess_mb):
            acc = admit(acc, job)
            wave.append(job)
    if not wave and not running_jobs(dag) and ready and gas > 0:
        wave = [min(ready, key=lambda j: class_rss_mb(job_class(j)))]
    return wave


def _find_job(dag: dict, job_id: str) -> dict | None:
    """Return the job dict with ``job_id`` in ``dag`` (or None)."""
    for job in dag.get("jobs", []):
        if job.get("job_id") == job_id:
            return job
    return None


def stamp_lease(job_id: str, attempts: int) -> str:
    """Deterministic fence token ``f'{job_id}#{attempts}'`` (no clock/random).

    A requeue bumps ``attempts`` -> a new token, so a stale receipt from the prior
    attempt is detectable by ``lease_valid``.
    """
    return f"{job_id}#{attempts}"


def dispatch_wave(dag: dict, wave: list[dict]) -> dict:
    """Charge gas + mark RUNNING + stamp a lease for each PENDING job in ``wave``.

    THE gas driver: for each wave job whose CURRENT state is PENDING, call
    ``plandag.charge_gas`` (the sole gas-charging site) THEN set RUNNING and stamp its
    lease. A non-PENDING job is a no-op (guards against a double-charge on accidental
    re-invocation). Charging at dispatch (not receipt) means a crashed agent has still
    spent its fuel — gas can never be re-lent. Pure (input untouched).
    """
    out = copy.deepcopy(dag)
    for wjob in wave:
        job_id = wjob.get("job_id")
        cur = _find_job(out, job_id)
        if cur is None or cur.get("state") != "PENDING":
            continue
        out = plandag.charge_gas(out)          # deepcopies; charge THEN mark
        cur = _find_job(out, job_id)
        cur["state"] = "RUNNING"
        cur["lease"] = stamp_lease(job_id, cur.get("attempts", 0))
    return out


def lease_valid(job: dict, receipt: dict) -> bool:
    """True iff the job is RUNNING and the receipt's lease matches — fences stale/dup receipts."""
    return job.get("state") == "RUNNING" and receipt.get("lease") == job.get("lease")


def seed_jobs(dag: dict) -> dict:
    """Idempotently append a 1:1 PENDING job for every node lacking one (keyed on node_id).

    ``{job_id: f'{nid}#0', node_id: nid, kind: node.kind, deps: [f'{d}#0' ...], attempts: 0,
    state: 'PENDING'}``. Re-seeding after an ``expand`` graft is a no-op. (Multi-job
    stage-chains are the documented deferred extension.)

    The loud entry check of the SCHEDULE loop: raises ``ValueError`` unless
    ``dag["meta"]["gas_remaining"]`` is an ``int`` (a ``bool`` is not). ``plan_wave``
    and ``plandag.gas_exhausted`` read a missing value as 0, so a DAG that reached
    here without its meta would otherwise look gas-exhausted and the loop would end
    with zero dispatches and no error (#69). A value of 0 is legitimate input.
    """
    meta = dag.get("meta")
    gas = meta.get("gas_remaining") if isinstance(meta, dict) else None
    if not isinstance(gas, int) or isinstance(gas, bool):
        raise ValueError(f"seed_jobs: meta.gas_remaining must be an integer, got {gas!r}; "
                         "seed the DAG's meta from the caps (planstage.coerce_dag does)")
    out = copy.deepcopy(dag)
    jobs = out.setdefault("jobs", [])
    have = {j.get("node_id") for j in jobs}
    for nid, node in out.get("nodes", {}).items():
        if nid in have:
            continue
        jobs.append({
            "job_id": f"{nid}#0", "node_id": nid, "kind": node.get("kind", "LEAF"),
            "deps": [f"{d}#0" for d in node.get("deps", [])], "attempts": 0, "state": "PENDING",
        })
    return out


def apply_receipt(dag: dict, receipt: dict) -> dict:
    """Apply a returned receipt to ``dag`` — THE attempts driver (pure, input untouched).

    Idempotent: an unknown/stale/duplicate receipt (fails ``lease_valid``) returns the
    dag unchanged. Otherwise, via ``plandag.next_job_state``:
    - ``ok`` -> DONE; for a DECOMPOSE node carrying ``children``, ``plandag.expand`` +
      ``seed_jobs`` — but on ``plandag.CapExceeded`` (over-decompose) the node is FAILED,
      NOT DONE, so a refused split can never fabricate a resolved node.
    - non-ok/non-timeout -> FAILED (a malformed receipt fails safe).
    - ``timeout`` -> ``attempts++``; at ``MAX_ATTEMPTS`` -> FAILED (terminal), else PENDING,
      closing the one unbounded backward transition.
    """
    out = copy.deepcopy(dag)
    job = _find_job(out, receipt.get("job_id"))
    if job is None or not lease_valid(job, receipt):
        return out
    nxt = plandag.next_job_state(receipt)
    job.pop("lease", None)
    if nxt == "DONE":
        node = out.get("nodes", {}).get(job.get("node_id"), {})
        if node.get("kind") == "DECOMPOSE":
            if not receipt.get("children"):
                # A decomposer that produced no children is malformed -> FAIL, never a
                # fabricated resolved node with unverified success_criteria_subset.
                job["state"] = "FAILED"
                return out
            try:
                expanded = plandag.expand(out, job["node_id"], receipt["children"])
            except plandag.CapExceeded:
                job["state"] = "FAILED"        # refuse over-decompose -> never a fake DONE
                return out
            out = seed_jobs(expanded)
            done = _find_job(out, receipt.get("job_id"))
            if done is not None:
                done["state"] = "DONE"
            return out
        job["state"] = "DONE"
    elif nxt == "PENDING":                     # timeout -> bounded requeue
        job["attempts"] = job.get("attempts", 0) + 1
        job["state"] = "FAILED" if job["attempts"] >= plandag.MAX_ATTEMPTS else "PENDING"
    else:
        job["state"] = "FAILED"
    return out


def reap_expired(dag: dict, expired_job_ids: list) -> dict:
    """Requeue each RUNNING job whose id is lease-expired (the root's clock supplies the ids).

    Applies the SAME bounded timeout transition as ``apply_receipt``'s requeue
    (``attempts++``; at ``MAX_ATTEMPTS`` -> FAILED; clear lease), closing the lost-receipt /
    agent-crash liveness hole (a crashed RUNNING job would otherwise hang ``is_fixpoint``
    forever). Bounded by ``MAX_ATTEMPTS``, so it always drains. Pure.
    """
    out = copy.deepcopy(dag)
    ids = set(expired_job_ids)
    for job in out.get("jobs", []):
        if job.get("job_id") in ids and job.get("state") == "RUNNING":
            job.pop("lease", None)
            job["attempts"] = job.get("attempts", 0) + 1
            job["state"] = "FAILED" if job["attempts"] >= plandag.MAX_ATTEMPTS else "PENDING"
    return out


def remaining_attempts(job: dict) -> int:
    """``max(0, MAX_ATTEMPTS - job.attempts)`` — the per-job term of the measure's 2nd component."""
    return max(0, plandag.MAX_ATTEMPTS - job.get("attempts", 0))


def measure(dag: dict) -> tuple[int, int, int]:
    """The halting measure ``(gas_remaining, Σ remaining_attempts, non-terminal-job count)``.

    Summed over non-terminal jobs (not DONE/FAILED). STRICTLY DECREASES on every
    DISPATCH step (gas drops) and every receipt/reap step (a job goes terminal, or
    remaining_attempts drops on a requeue). A successful DECOMPOSE-expand keeps gas
    fixed and ADDS bounded work (children), so the lower components may rise on that
    one step — termination therefore rests on the GLOBAL GAS BOUND: every dispatch
    charges exactly 1 gas (floored at 0) and expansion is bounded by
    ``node_max``/``depth_max`` (``plandag.expand``), so total dispatches ≤ the gas
    budget — finite regardless of any receipt sequence. Exposed for the acceptance suite.
    """
    gas = dag.get("meta", {}).get("gas_remaining", 0)
    non_terminal = [j for j in dag.get("jobs", [])
                    if j.get("state") not in plandag.TERMINAL_JOB_STATES]
    return (gas, sum(remaining_attempts(j) for j in non_terminal), len(non_terminal))


def is_terminated(dag: dict) -> bool:
    """The SCHEDULE* loop condition: ``plandag.is_fixpoint`` (no ready jobs AND nothing RUNNING)."""
    return plandag.is_fixpoint(dag)


def unresolved_nodes(dag: dict) -> list[str]:
    """Sorted node_ids whose jobs are not ALL DONE (FAILED / capped / blocked / no job).

    Feeds the synthesized UNVERIFIED defect so a dead or incomplete frontier can never
    fold to OK.
    """
    by_node: dict[str, list[str]] = {}
    for job in dag.get("jobs", []):
        by_node.setdefault(job.get("node_id"), []).append(job.get("state"))
    out = []
    for nid in dag.get("nodes", {}):
        states = by_node.get(nid, [])
        if not states or any(s != "DONE" for s in states):
            out.append(nid)
    return sorted(out)


def final_aggregate(dag: dict, node_verdicts_by_node: dict | None = None,
                    integration_verdict: dict | None = None) -> dict:
    """Fold each node's stored verdict + a synthetic UNVERIFIED defect per unresolved node.

    Reads each node's merged verdict via ``.get`` (missing -> a resolved NON-DECOMPOSE
    node is flagged UNVERIFIED, never KeyError, never a fabricated pass); appends a
    blocking ``CORRECTNESS``/``CRITICAL`` ``unresolved:{nid}`` defect for every
    ``unresolved_nodes`` entry; returns ``verdict.aggregate(critics, integration_verdict)``.
    Because ``verdict.merge`` folds FAIL iff any defect is CRITICAL/HIGH, a single
    unresolved/FAILED node forces the run to FAIL — a passing sibling can never mask it,
    so a dead frontier yields the mandated PARTIAL ⚠️ UNVERIFIED and never a fabricated pass.
    """
    node_verdicts_by_node = node_verdicts_by_node or {}
    unresolved = set(unresolved_nodes(dag))
    critics: list = []
    synth: list = []
    for nid, node in dag.get("nodes", {}).items():
        if nid in unresolved:
            synth.append({"id": f"unresolved:{nid}", "category": "CORRECTNESS",
                          "severity": "CRITICAL", "location": nid,
                          "fix": f"node {nid} did not resolve (failed/blocked/incomplete)"})
            continue
        node_verdict = node_verdicts_by_node.get(nid)
        if node_verdict is not None:
            critics.append(node_verdict)
        elif node.get("kind") != "DECOMPOSE":
            # A resolved LEAF/INTEGRATION with no folded 6-lens verdict was never verified
            # -> UNVERIFIED, never a fabricated pass. A DECOMPOSE resolves via its children,
            # so a missing verdict there is legitimate (it contributes nothing).
            synth.append({"id": f"unverified:{nid}", "category": "CORRECTNESS",
                          "severity": "CRITICAL", "location": nid,
                          "fix": f"node {nid} resolved without a 6-lens verdict"})
    # A resolved DECOMPOSE contributes no verdict, so it is only sound if every criterion
    # it holds is re-covered by a child (else those criteria are credited-but-unverified
    # -> a false green). Unresolved DECOMPOSE nodes already carry an unresolved defect.
    for cd in plandag.criteria_conservation_defects(dag.get("nodes", {})):
        if cd["location"] not in unresolved:
            synth.append(cd)
    # An empty node set verified nothing; it must never fold to OK.
    if not dag.get("nodes"):
        synth.append({"id": "empty-dag", "category": "CORRECTNESS", "severity": "CRITICAL",
                      "location": "plan.dag.json",
                      "fix": "run produced no nodes; nothing was verified"})
    if synth:
        critics.append(verdict.merge([], synth))
    return verdict.aggregate(critics, integration_verdict)


def run_status(dag: dict, aggregate_critic: dict, budget_exhausted: bool = False) -> str:
    """``verdict.final_status`` OR-ing a gas freeze into ``budget_exhausted`` -> ``OK``/``UNVERIFIED``.

    Gas exhaustion marks a run UNVERIFIED only when work is still UNRESOLVED — a run whose
    every node resolved is legitimately complete and keeps its real verdict even if the last
    dispatch landed gas on 0 (otherwise a 1-node degrade could never reproduce atlas's OK).
    A dead-frontier run is already forced to FAIL by ``final_aggregate``'s unresolved defect;
    this label just surfaces the budget cause. Descriptive only — pass/fail is computed inside
    ``verdict.merge``, never here.
    """
    gas_frozen = plandag.gas_exhausted(dag) and bool(unresolved_nodes(dag))
    return verdict.final_status(aggregate_critic, budget_exhausted or gas_frozen)
