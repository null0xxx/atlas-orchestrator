"""Pure plan-DAG substrate for the ATLAS-WEAVE multi-agent extension.

Mirrors ``verdict.py``'s discipline: NO orchestration, prompting, I/O, or LLM
knowledge — only deterministic functions over plain dicts, unit-pinned. The
scheduler (a later phase) marshals inputs into these; it never re-implements the
graph logic or the halting bounds. ``MAX_ATTEMPTS`` (per-job requeue cap) and the
monotone ``gas_remaining`` are the two bounds that make the scheduler provably halt.
"""
from __future__ import annotations

import copy
import heapq
import posixpath

# Canonical state vocabulary for the plan-DAG. Later phases (the scheduler,
# integration) reference these names; the P6 pure functions compare against the
# string literals directly, so these are kept as documentary named constants.
NODE_KINDS: tuple[str, ...] = ("DECOMPOSE", "LEAF", "INTEGRATION")
JOB_STATES: tuple[str, ...] = ("PENDING", "RUNNING", "DONE", "FAILED")
TERMINAL_JOB_STATES: frozenset[str] = frozenset({"DONE", "FAILED"})
MAX_ATTEMPTS: int = 2


class CapExceeded(Exception):
    """Raised by ``expand`` when a decomposition would breach depth/node/gas caps."""


def is_dag(nodes: dict) -> bool:
    """Return True iff the ``deps`` graph is acyclic and has no dangling references.

    ``nodes`` maps ``node_id -> {"deps": [node_id], ...}``. Uses Kahn's algorithm:
    a dependency on a non-existent node, or any residual node after peeling all
    zero-indegree nodes (a cycle), makes the graph invalid.
    """
    ids = set(nodes)
    indeg = {i: 0 for i in ids}
    adj: dict[str, list[str]] = {i: [] for i in ids}
    for node_id, node in nodes.items():
        for dep in node.get("deps", []):
            if dep not in ids:
                return False  # dangling dependency
            adj[dep].append(node_id)
            indeg[node_id] += 1
    queue = [i for i in ids if indeg[i] == 0]
    peeled = 0
    while queue:
        cur = queue.pop()
        peeled += 1
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    return peeled == len(ids)


def _node_deps(nodes: dict, node_id: str) -> list[str]:
    """``nodes[node_id]["deps"]``; raises ``ValueError`` for an unknown node id."""
    node = nodes.get(node_id)
    if not isinstance(node, dict):
        raise ValueError(f"unknown node id {node_id!r}")
    return list(node.get("deps", []))


def _closure(nodes: dict, node_id: str) -> set[str]:
    """Every node ``node_id`` depends on, directly or transitively (never itself).

    Raises ``ValueError`` for an unknown id anywhere in the closure (a dangling dep)
    or a cycle that leads back to ``node_id``.
    """
    seen: set[str] = set()
    stack = _node_deps(nodes, node_id)
    while stack:
        cur = stack.pop()
        if cur == node_id:
            raise ValueError(f"node {node_id!r} depends on itself through a cycle")
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(_node_deps(nodes, cur))
    return seen


def _topo(keys: list, deps_of: dict) -> list:
    """Kahn's algorithm over ``keys``; ties are broken by position in ``keys``.

    ``deps_of[k]`` holds the keys ``k`` must follow (only keys in ``keys`` count).
    Raises ``ValueError`` when the induced graph has a cycle.
    """
    rank = {k: i for i, k in enumerate(keys)}
    indeg = {k: 0 for k in keys}
    succ: dict = {k: [] for k in keys}
    for k in keys:
        for d in deps_of.get(k, ()):
            if d in rank and d != k:
                succ[d].append(k)
                indeg[k] += 1
    ready = [rank[k] for k in keys if indeg[k] == 0]
    heapq.heapify(ready)
    out: list = []
    while ready:
        cur = keys[heapq.heappop(ready)]
        out.append(cur)
        for nxt in succ[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                heapq.heappush(ready, rank[nxt])
    if len(out) != len(keys):
        raise ValueError("dependency cycle")
    return out


def transitive_deps(nodes: dict, node_id: str) -> list[str]:
    """``node_id``'s transitive dependency ids in a deterministic topological order.

    Every id appears after all of its own dependencies; independent ids are ordered
    by sorted id, so the same DAG always yields the same list (the order a node base
    applies dependency diffs in, ``uniontree.node_base``). ``node_id`` itself is never
    in the list, and a node without deps yields ``[]``. Raises ``ValueError`` for an
    unknown ``node_id``, a dangling dependency or a cycle — ``coerce_dag`` already
    refused all three at DECOMPOSED (``is_dag``), so a caller that sees one is reading
    a DAG that did not come from there.
    """
    ids = sorted(_closure(nodes, node_id))
    return _topo(ids, {i: _node_deps(nodes, i) for i in ids})


def order_changes(nodes: dict, changes: list) -> list:
    """Return ``changes`` (``[{"id", ...}]``) reordered so dependencies come first.

    A change follows every change whose ``id`` is a transitive dependency of its own
    ``id`` in ``nodes`` (the INTEGRATE union applies node diffs in this order, see
    ``uniontree.apply_union``'s ``nodes`` argument). Otherwise the input order is
    kept: a change list with no dependency among its ids — including any id that is
    not a node of ``nodes`` — comes back in exactly the order it went in. Pure: the
    input list and its dicts are never mutated. Raises ``ValueError`` on a dependency
    cycle or a dangling dependency, as ``transitive_deps`` does.
    """
    changes = list(changes or [])
    ids = [ch.get("id") if isinstance(ch, dict) else None for ch in changes]
    ids = [cid if isinstance(cid, str) else None for cid in ids]
    closures = {cid: _closure(nodes, cid) for cid in set(ids) if cid in nodes}
    positions = list(range(len(changes)))
    deps_of = {
        i: [j for j in positions if ids[j] in closures.get(ids[i], ())]
        for i in positions
    }
    return [changes[i] for i in _topo(positions, deps_of)]


def _norm(path: str) -> str:
    """Canonicalize a scope path for prefix comparison.

    Strips surrounding whitespace, normalizes separators, collapses ``.``/``..``
    and redundant slashes via ``posixpath.normpath``, then strips surrounding
    slashes. A whole-repo or empty path (``.``, ``/``, ``""``) normalizes to the
    empty sentinel ``""``, which ``scope_overlap`` treats as overlapping
    everything — the safe direction for a conflict gate.
    """
    p = path.strip().replace("\\", "/")
    if not p:
        return ""
    p = posixpath.normpath(p).strip("/")
    return "" if p in ("", ".") else p


def scope_overlap(a: list[str], b: list[str]) -> bool:
    """Return True iff any path in ``a`` overlaps any path in ``b``.

    Paths overlap when they are equal or one is a directory-prefix of the other
    (``src`` overlaps ``src/mod.py``). Sibling directories sharing a prefix
    segment (``src/a`` vs ``src/b``) do NOT overlap. Non-canonical spellings
    (``./src/x``, ``src/../src/x``) are canonicalized first, and a whole-repo /
    empty scope (the ``""`` sentinel) overlaps everything.
    """
    na_list = [_norm(p) for p in a]
    nb_list = [_norm(p) for p in b]
    for na in na_list:
        for nb in nb_list:
            if na == "" or nb == "":
                return True
            if na == nb or nb.startswith(na + "/") or na.startswith(nb + "/"):
                return True
    return False


def disjoint(nodes: dict) -> list[dict]:
    """Return a canonical-defect list for every pair of nodes with overlapping scope.

    Two concurrently-schedulable nodes editing overlapping ``scope_paths`` would
    corrupt each other's tree (constraint 6), so each overlapping pair is a
    blocking ``CORRECTNESS``/``CRITICAL`` defect. An empty list means fully disjoint.
    """
    defects: list[dict] = []
    items = list(nodes.items())
    for i in range(len(items)):
        id_a, node_a = items[i]
        for j in range(i + 1, len(items)):
            id_b, node_b = items[j]
            if scope_overlap(node_a.get("scope_paths", []), node_b.get("scope_paths", [])):
                defects.append({
                    "id": f"scope-overlap:{id_a}~{id_b}",
                    "category": "CORRECTNESS",
                    "severity": "CRITICAL",
                    "location": f"nodes {id_a}, {id_b}",
                    "fix": f"scope_paths of {id_a} and {id_b} overlap; make node scopes disjoint",
                })
    return defects


def criteria_conservation_defects(nodes: dict) -> list[dict]:
    """A CRITICAL defect per DECOMPOSE node that drops a success criterion (else []).

    A DECOMPOSE node produces no 6-lens verdict of its own — a criterion is verified only
    when it also lives on a LEAF/INTEGRATION node (which DOES get a verdict). So a
    criterion parked on a DECOMPOSE that appears in NO non-DECOMPOSE node's subset is
    credited as covered yet verified by nobody — a false green — and is a blocking
    conservation break.

    Coverage is tested against the GLOBAL set of criteria on verifying (non-DECOMPOSE)
    nodes, NOT the DECOMPOSE's immediate ``children``. This is deliberate and immune to
    the ``children`` graph's shape: a self-referential or cyclic ``children`` field (which
    nothing validates — ``is_dag`` only checks ``deps``) cannot launder a criterion by
    re-listing it among DECOMPOSE nodes, and a criterion routed to a deep leaf past an
    empty-subset intermediate DECOMPOSE is correctly accepted. A leaf that resolves without
    a verdict (or unresolved) is already caught elsewhere, so membership here means "some
    leaf is charged with this criterion". Non-DECOMPOSE and criteria-less DECOMPOSE nodes
    are clean. Deterministic: insertion order, sorted missing criteria.
    """
    verified: set[str] = set()
    for node in nodes.values():
        if isinstance(node, dict) and node.get("kind") != "DECOMPOSE":
            verified.update(node.get("success_criteria_subset") or [])
    defects: list[dict] = []
    for nid, node in nodes.items():
        if not isinstance(node, dict) or node.get("kind") != "DECOMPOSE":
            continue
        missing = set(node.get("success_criteria_subset") or []) - verified
        if missing:
            defects.append({
                "id": f"decompose-drops-criteria:{nid}",
                "category": "CORRECTNESS",
                "severity": "CRITICAL",
                "location": nid,
                "fix": f"DECOMPOSE node {nid} holds criteria {sorted(missing)} that reach no "
                       f"LEAF/INTEGRATION verifier; re-partition so every criterion lands on a leaf",
            })
    return defects


def gas_exhausted(dag: dict) -> bool:
    """True iff the run's fuel is spent — the frontier must freeze and drain out."""
    return dag.get("meta", {}).get("gas_remaining", 0) <= 0


def charge_gas(dag: dict) -> dict:
    """Return a NEW dag with ``gas_remaining`` decremented by 1, floored at 0.

    Pure (the input dag is never mutated). Charging gas on every dispatch is the
    monotone measure that, with ``MAX_ATTEMPTS``, makes the scheduler provably halt.
    """
    out = copy.deepcopy(dag)
    meta = out.setdefault("meta", {})
    meta["gas_remaining"] = max(0, meta.get("gas_remaining", 0) - 1)
    return out


def can_dispatch(job: dict) -> bool:
    """True iff the job has attempts left under the per-job requeue cap."""
    return job.get("attempts", 0) < MAX_ATTEMPTS


def ready_jobs(dag: dict) -> list[dict]:
    """Return the jobs that may be dispatched right now (pure over on-disk facts).

    A job is ready iff: gas remains, its state is ``PENDING``, it is under the
    attempt cap, and every dependency job is ``DONE``. Order is preserved from
    ``dag["jobs"]``.
    """
    if gas_exhausted(dag):
        return []
    jobs = dag.get("jobs", [])
    done = {j.get("job_id") for j in jobs if j.get("state") == "DONE"}
    ready: list[dict] = []
    for job in jobs:
        if job.get("state", "PENDING") != "PENDING":
            continue
        if not can_dispatch(job):
            continue
        if all(dep in done for dep in job.get("deps", [])):
            ready.append(job)
    return ready


def next_job_state(result: dict) -> str:
    """Map a returned job result to its next state.

    ``{"status": "ok"} -> "DONE"``; ``"timeout" -> "PENDING"`` (a bounded requeue,
    capped by ``MAX_ATTEMPTS``); anything else ``-> "FAILED"``.
    """
    status = result.get("status")
    if status == "ok":
        return "DONE"
    if status == "timeout":
        return "PENDING"
    return "FAILED"


def expand(dag: dict, node_id: str, child_specs: list[dict]) -> dict:
    """Append ``child_specs`` under ``node_id`` at the next depth, respecting caps.

    Returns a NEW dag (the input is never mutated). Each child id is
    ``f"{node_id}.{seq}"`` drawn from a monotone ``meta["next_seq"]``, is stamped
    with ``depth = parent.depth + 1`` and ``parent = node_id``, and defaults
    ``deps``/``children``. Raises ``CapExceeded`` if gas is spent, the child depth
    would exceed ``depth_max``, or the resulting node count would exceed ``node_max``
    — this is how over-decomposition is deterministically refused.
    """
    parent = dag.get("nodes", {}).get(node_id)
    if parent is None:
        raise CapExceeded(f"expand: unknown node_id {node_id!r}")
    if gas_exhausted(dag):
        raise CapExceeded("gas exhausted")
    meta = dag.get("meta", {})
    child_depth = parent.get("depth", 0) + 1
    if child_depth > meta.get("depth_max", 0):
        raise CapExceeded(f"child depth {child_depth} exceeds depth_max {meta.get('depth_max', 0)}")
    if len(dag["nodes"]) + len(child_specs) > meta.get("node_max", 0):
        raise CapExceeded(f"node count would exceed node_max {meta.get('node_max', 0)}")

    out = copy.deepcopy(dag)
    seq = out["meta"].get("next_seq", 0)
    for spec in child_specs:
        seq += 1
        child_id = f"{node_id}.{seq}"
        child = copy.deepcopy(spec)
        child["depth"] = child_depth
        child["parent"] = node_id
        child.setdefault("deps", [])
        child.setdefault("children", [])
        out["nodes"][child_id] = child
        out["nodes"][node_id].setdefault("children", []).append(child_id)
    out["meta"]["next_seq"] = seq
    return out


def is_fixpoint(dag: dict) -> bool:
    """True iff the scheduler must terminate: no ready jobs AND nothing in flight.

    Pinned so an empty-frontier-with-blocked-or-exhausted-nodes iteration cannot
    spin — when this holds, the run drains to its aggregate (UNVERIFIED if any node
    is unresolved).
    """
    if ready_jobs(dag):
        return False
    if any(job.get("state") == "RUNNING" for job in dag.get("jobs", [])):
        return False
    return True
