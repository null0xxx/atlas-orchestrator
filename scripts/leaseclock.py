"""Lease/deadline stamp + expiry — the injected-clock reaper feed.

A pure "hand" for ATLAS-WEAVE: it stamps a subagent turn with a lease token and
a wall-clock deadline, and reports which leases have expired so
`scheduler.reap_expired` can reset their orphaned nodes.

Purity / determinism
--------------------
No wall-clock is read inside this module: `now` is ALWAYS an injected parameter,
so tests are deterministic and the caller owns the single source of time.

Lease no-rotation invariant (see `resume.py`)
--------------------------------------------
The `token` is exactly ``f"{job_id}#{attempts}"`` and intentionally omits any
timestamp, so it does NOT rotate across a resume. Because a resumed turn's token
is byte-identical to the killed turn's, the orchestrator SKILL MUST discard any
in-flight receipts stamped before the resume — a stale receipt would otherwise be
indistinguishable from a fresh one and could smuggle a killed turn's work back in.

Fail-safe
---------
A malformed lease (missing/None/non-numeric `deadline`) is treated as ALREADY
EXPIRED and reaped, never as still-live — degrading toward reaping an unbounded
turn rather than letting it run forever.
"""
from __future__ import annotations

from scripts import runlimits

# The 30-minute subagent timeout, in seconds.
DEFAULT_TTL_S = 1800

#: What a node's lease allows on top of the node's own lens-5 budget: the rest of the
#: node's turn. DERIVED from the two defaults, so the default lease stays exactly the
#: default budget plus this margin whichever of the two moves.
VERIFY_MARGIN_S = DEFAULT_TTL_S - runlimits.DEFAULT_TIMEOUT_S


def ttl_for(timeout_s: int | None = None) -> int:
    """The lease (seconds) for a node whose own lens 5 may run ``timeout_s`` (#67 c).

    ``None`` — the run set no wall-clock budget — is :data:`DEFAULT_TTL_S`. Otherwise
    ``max(DEFAULT_TTL_S, timeout_s + VERIFY_MARGIN_S)``: a budget at or below the default
    never shortens the lease, and a longer one lengthens it by the same amount, so the
    lease always outlasts the budget and the reaper cannot requeue a node that is still
    verifying. ``timeout_s`` is judged by the packet's own rule
    (``runlimits.require_value``): a value that is not a plain integer inside the bounds
    raises ``ValueError``, never a clamped lease.
    """
    if timeout_s is None:
        return DEFAULT_TTL_S
    budget = runlimits.require_value("timeout_s", timeout_s)
    return max(DEFAULT_TTL_S, budget + VERIFY_MARGIN_S)


def stamp(job_id: str, attempts: int, now: float, ttl_s: int = DEFAULT_TTL_S) -> dict:
    """Stamp a lease for a turn.

    Returns ``{"token": f"{job_id}#{attempts}", "deadline": now + ttl_s}``.
    The token omits the timestamp on purpose (no-rotation invariant).
    """
    return {
        "token": f"{job_id}#{attempts}",
        "deadline": now + ttl_s,
    }


def expired(leases: dict, now: float) -> list:
    """Return the sorted ``job_id``s whose lease has expired at ``now``.

    ``leases = {job_id: {"token", "deadline"}}``. A lease is expired when
    ``deadline <= now`` (boundary-inclusive). A lease whose deadline is missing
    or non-numeric is treated as expired (fail-safe: reap it). Output is sorted
    for deterministic reaping order.
    """
    out = []
    for job_id, lease in leases.items():
        deadline = None
        if isinstance(lease, dict):
            deadline = lease.get("deadline")
        try:
            is_expired = deadline is None or float(deadline) <= now
        except (TypeError, ValueError):
            # Non-numeric deadline → cannot prove the turn is still live → reap.
            is_expired = True
        if is_expired:
            out.append(job_id)
    return sorted(out)
