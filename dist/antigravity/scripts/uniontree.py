"""Union git-apply-on-worktree — the ATLAS-WEAVE INTEGRATE hand (I/O boundary).

This is a "hand", not a pure core: it actually creates an isolated git worktree at
the baseline sha, `git apply`s the union of node diffs onto it in list order, and
captures the combined diff. It is the THIRD disjointness net (per §5) behind the
planner's declared `scope_paths` and `integrate.actual_conflicts` — a real `git
apply` will reject a hidden same-file overlap that slipped both earlier gates.

Fail-safe discipline (mirrors the pure cores' degrade-toward-BLOCK rule): every
subprocess/git failure degrades toward failure, NEVER a false green. A failed
`worktree add` yields `worktree=None` with every change recorded as `failed`; a
change whose `git apply` exits non-zero is recorded in `failed` (never silently
counted as applied). Uses `subprocess` with `git -C <path>` — NO reliance on the
process cwd (agent threads reset cwd between calls).

NODE BASES (#69 b). A weave node with ``deps`` must start from a tree that holds its
dependencies' output, or a greenfield node that imports a module its dependency
created starts where that import does not exist. ``node_base`` builds that tree: the
ROOT baseline plus the ``diff.patch`` of every transitive dependency, applied in
topological order (``plandag.transitive_deps``), recorded as a commit object that no
ref names. It builds the commit on a private temporary index with a fixed identity
(``difftool.temp_index_env``, shared with ``presnap.snapshot``), so HEAD, every
branch, the user's index and the working tree are never touched and no git identity
needs to be configured. Fixed author and committer dates make the same inputs give
the same COMMIT sha, not just the same tree. The sha becomes the node packet's
``baseline_sha``, so the node's worktree, its captured diff, presnap, pathcheck and
the red-to-green differential all measure from the node base with no change to the
inner atlas machine, and the node's own ``diff.patch`` holds only the node's own
changes. The ROOT baseline is RECORDED once, at DECOMPOSED, in the weave root's
state (``weave_baseline``) and read back by every node base and by INTEGRATE, never
re-derived from a HEAD that may have moved (``recorded_baseline`` is the one read of
a recorded baseline, through the same confined walk the ledger writes with). Each
dependency must have run from the tree its diff is relative to, and a dependency
that has deps of its own must have a base that the dependency diffs applied NOW
still build (``_dep_ran_from`` rebuilds it). INTEGRATE applies every node diff onto
that ROOT baseline (``apply_union(..., nodes=...)`` orders them so a dependent diff
lands after its dependencies'). ``ensure_node_base`` records the result in the
node's run directory; the record is verified by rebuild, never trusted: the base is
rebuilt on every call and the record re-used (on resume) only when the rebuild gives
the same sha. ``main`` is the one command the SKILL's SCHEDULE step runs.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import subprocess
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:  # CLI shim: `python3 scripts/uniontree.py ...`
    sys.path.insert(0, str(_ROOT))

from scripts import ctxstore, plandag  # noqa: E402
from scripts.difftool import _SHA, git_identity, temp_index_env  # noqa: E402


def _run(cwd, args, stdin=None, env=None):
    """Run `git -C cwd <args>`; return (returncode, stdout, stderr). Never raises.

    ``env`` replaces the child's environment (``node_base`` passes its temporary
    index and fixed identity this way); ``None`` inherits the process environment.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", cwd, *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, ValueError) as exc:  # git missing, bad args, encoding, etc.
        return 1, "", str(exc)


def _worktree_path(repo_cwd: str, session: str) -> str:
    return os.path.join(repo_cwd, ".atlas", session, "union-worktree")


def apply_union(baseline_sha: str, changes: list, repo_cwd: str, session: str,
                nodes: dict | None = None) -> dict:
    """Apply the union of node diffs onto an isolated worktree at `baseline_sha`.

    ``changes`` = ``[{"id", "diff"}]``. Creates a **detached** worktree at
    ``baseline_sha`` (``git worktree add --detach`` — NO branch ref, so nothing is left
    in ``.git/refs`` and a second run with the same ``session`` cannot collide with a
    leftover branch; the union tree only needs to apply+diff+test, never to commit)
    under ``.atlas/{session}/union-worktree``, then ``git apply``s each change's diff in
    list order. A change whose apply exits non-zero is recorded in ``failed`` as
    ``{"id", "reason"}`` (the hidden-overlap net); ``applied`` lists the ids that
    applied clean.

    ``nodes`` (the weave DAG's ``dag["nodes"]``) puts the changes in dependency order
    first (``plandag.order_changes``): a dependent node's diff was captured against its
    node base, so it applies onto the root baseline only after its dependencies'
    diffs. Without ``nodes``, or with no dependency among the change ids, the list
    order is used unchanged. A DAG whose deps cannot be ordered (a cycle or dangling
    id, refused at DECOMPOSED) fails every change rather than guessing an order.

    Returns ``{"worktree", "applied", "failed", "combined_diff"}``. All git failures
    degrade safe: a failed ``worktree add`` yields ``worktree=None`` with every change
    ``failed`` and an empty ``combined_diff``.
    """
    changes = list(changes or [])
    if nodes is not None:
        try:
            changes = plandag.order_changes(nodes, changes)
        except ValueError as exc:
            return {
                "worktree": None,
                "applied": [],
                "failed": [{"id": ch.get("id"), "reason": f"cannot order by deps: {exc}"}
                           for ch in changes],
                "combined_diff": "",
            }
    path = _worktree_path(repo_cwd, session)

    # Ensure the parent dir exists; git worktree add creates the leaf itself.
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except OSError:
        pass

    rc, _out, err = _run(
        repo_cwd, ["worktree", "add", "--detach", path, baseline_sha]
    )
    if rc != 0:
        reason = (err or "worktree add failed").strip()
        return {
            "worktree": None,
            "applied": [],
            "failed": [
                {"id": ch.get("id"), "reason": reason} for ch in changes
            ],
            "combined_diff": "",
        }

    applied: list = []
    failed: list = []
    for ch in changes:
        cid = ch.get("id")
        diff = ch.get("diff", "") or ""
        rc, _o, err = _run(path, ["apply", "--whitespace=nowarn", "-"], stdin=diff)
        if rc == 0:
            applied.append(cid)
        else:
            failed.append({"id": cid, "reason": (err or "git apply failed").strip()})

    # Stage everything (so newly-created files show up in the combined diff), then
    # diff the worktree against the baseline sha. A diff failure degrades to "".
    _run(path, ["add", "-A"])
    rc, out, _err = _run(path, ["diff", baseline_sha])
    combined_diff = out if rc == 0 else ""

    return {
        "worktree": path,
        "applied": applied,
        "failed": failed,
        "combined_diff": combined_diff,
    }


def cleanup(worktree, repo_cwd: str, session: str) -> None:
    """Remove the union worktree + prune stale registrations. Never raises.

    A detached worktree leaves no branch ref, so removing it (``git worktree remove
    --force``) plus a ``prune`` returns the repo to its exact prior state — the union
    machinery is fully idempotent across re-runs with the same ``session``.
    """
    if not worktree:
        return
    _run(repo_cwd, ["worktree", "remove", "--force", worktree])
    _run(repo_cwd, ["worktree", "prune"])


#: Message on node-base commits. Never parsed — a commit is addressed by sha — but it
#: is what a user sees if one surfaces in `git fsck`, so it says where it came from.
_NODE_BASE_MESSAGE = "atlas-weave: node base (unreferenced; safe to gc)"

#: The fixed identity on node-base commits (``difftool.git_identity``): this
#: component's own name, so a node base never passes for a presnap snapshot.
_NODE_BASE_IDENTITY: dict[str, str] = git_identity("weave")

#: Fixed author/committer dates (2000-01-01T00:00:00Z) so the same inputs give the
#: same commit sha. Passed only through the node-base calls' env, like the identity.
_NODE_BASE_DATE = "@946684800 +0000"

#: The node run artifact holding the base a node was started from (``ensure_node_base``).
NODE_BASE_ARTIFACT = "node_base.json"


def _base_result(ok: bool, sha: str, deps, failed: dict | None, *,
                 reused: bool = False) -> dict:
    """The one node-base result shape: ``{"ok", "sha", "deps", "failed", "reused"}``."""
    return {"ok": ok, "sha": sha, "deps": list(deps), "failed": failed, "reused": reused}


def _base_failure(cid, reason: str, deps=()) -> dict:
    """A failed node-base result; ``cid`` names the dependency to blame, or is ``None``."""
    return _base_result(False, "", deps, {"id": cid, "reason": reason.strip()})


def node_base(repo: str, baseline_sha: str, dep_changes: list) -> dict:
    """Build a node base: ``baseline_sha`` plus each dependency diff, in list order.

    ``dep_changes`` = ``[{"id", "diff"}]``, already in dependency order (the CLI and
    ``ensure_node_base`` take it from ``plandag.transitive_deps``). Returns ``{"ok",
    "sha", "deps", "failed", "reused"}`` (``reused`` is always ``False`` here): on
    success ``sha`` is an unreferenced commit whose parent is the baseline and whose
    tree is the baseline with every diff applied, ``deps`` lists the ids in application
    order and ``failed`` is ``None``. An empty ``dep_changes`` returns ``baseline_sha``
    itself with no git call — a node without deps keeps the root baseline byte-for-byte.

    Never raises. Any failure returns ``ok=False``, ``sha=""`` and ``failed={"id",
    "reason"}`` — ``id`` names the dependency whose diff did not apply, or is ``None``
    for a failure that is not one dependency's (a malformed baseline, git refusing the
    tree or commit). No commit is written on failure, so nothing exists that a later
    step could mistake for a base; the temporary index (``difftool.temp_index_env``) is
    always removed. An empty diff (a dependency that changed nothing) contributes
    nothing and is not a failure.
    """
    changes = list(dep_changes or [])
    deps = [ch.get("id") if isinstance(ch, dict) else None for ch in changes]
    if not isinstance(baseline_sha, str) or not _SHA.fullmatch(baseline_sha):
        return _base_failure(None, f"baseline sha {baseline_sha!r} is not a commit sha", deps)
    if not changes:
        return _base_result(True, baseline_sha, [], None)
    for cid, ch in zip(deps, changes):
        if not isinstance(cid, str) or not isinstance(ch.get("diff") or "", str):
            return _base_failure(cid, "a dependency change must be {id: str, diff: str}", deps)

    # Patch paths are relative to the top level, whatever directory `repo` names, and
    # the baseline must be a commit there before anything is written.
    rc, out, err = _run(repo, ["rev-parse", "--show-toplevel"])
    top = out.strip()
    if rc != 0 or not top:
        return _base_failure(None, f"{repo} is not a git working tree: {err}", deps)
    rc, out, _err = _run(top, ["rev-parse", "--verify", "--quiet", f"{baseline_sha}^{{commit}}"])
    parent = out.strip()
    if rc != 0 or not _SHA.fullmatch(parent):
        return _base_failure(None, f"baseline {baseline_sha} is not a commit in {top}", deps)

    with temp_index_env(_NODE_BASE_IDENTITY, "atlas-nodebase-",
                                date=_NODE_BASE_DATE) as env:
        rc, _out, err = _run(top, ["read-tree", parent], env=env)
        if rc != 0:
            return _base_failure(None, f"git read-tree {parent} failed: {err}", deps)
        for cid, ch in zip(deps, changes):
            diff = ch.get("diff", "") or ""
            if not diff.strip():
                continue
            rc, _out, err = _run(top, ["apply", "--cached", "--whitespace=nowarn", "-"],
                                 stdin=diff, env=env)
            if rc != 0:
                return _base_failure(cid, f"diff of dependency {cid} does not apply: "
                                          f"{err or 'git apply --cached failed'}", deps)
        rc, out, err = _run(top, ["write-tree"], env=env)
        tree = out.strip()
        if rc != 0 or not _SHA.fullmatch(tree):
            return _base_failure(None, f"git write-tree failed: {err}", deps)
        rc, out, err = _run(top, ["commit-tree", "--no-gpg-sign", tree, "-p", parent,
                                  "-m", _NODE_BASE_MESSAGE], env=env)
        commit = out.strip()
        if rc != 0 or not _SHA.fullmatch(commit):
            return _base_failure(None, f"git commit-tree failed: {err}", deps)
        return _base_result(True, commit, deps, None)


def _dep_digests(dep_changes: list) -> list[dict]:
    """``[{"id", "diff_sha256"}]`` — the inputs a recorded base is keyed on."""
    return [{"id": ch.get("id"),
             "diff_sha256": hashlib.sha256(
                 (ch.get("diff") or "").encode("utf-8", "surrogatepass")).hexdigest()}
            for ch in dep_changes]


def _is_node_key(key) -> bool:
    """True iff ``key`` is a weave NODE key ``<session>/tasks/<node_id>``.

    ``ctxstore.valid_run_key`` also accepts a plain run id; a plain run id is refused
    here, because only a node has a node base.
    """
    return ctxstore.valid_run_key(key) and "/" in key


def recorded_baseline(base: str, key: str) -> str:
    """The ``baseline_sha`` run ``key``'s state records, as recorded (``""`` if none).

    The one read of a recorded baseline -- the weave root's, a node's, a dependency's --
    through ``ctxstore.read_artifact_confined``, the same component walk the ledger's
    confined writer uses: a symlink at the root run dir, ``tasks``, the node dir or
    the state file is refused (``ValueError``), as is a state that is not a regular file
    or not JSON; an absent or unreadable state raises ``OSError``. A state that records
    no string ``baseline_sha`` reads as ``""``, exactly what DECOMPOSED records for a
    target that is not a git repository, so the caller decides what ``""`` means.
    """
    state = ctxstore.read_artifact_confined(base, key, "state.json")
    sha = state.get("baseline_sha") if isinstance(state, dict) else None
    return sha if isinstance(sha, str) else ""


def _started_baseline(base: str, node_key: str) -> str | None:
    """The ``baseline_sha`` a node run was started from, or ``None`` if it has no run.

    A run that exists but whose state cannot be read reads as started from ``""``
    (unknown), so it can never be taken for "not started yet".
    """
    try:
        return recorded_baseline(base, node_key)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return ""


def ensure_node_base(base: str, node_key: str, repo: str, baseline_sha: str,
                     dep_changes: list) -> dict:
    """``node_base`` with a record in the node's run directory, re-used on resume.

    ``node_key`` is the node's run key ``<session>/tasks/<node_id>``. The record —
    ``NODE_BASE_ARTIFACT`` in ``.atlas/<run_id>/tasks/<node_id>/`` — holds ``ok``,
    ``node_base_sha``, the root ``baseline_sha``, the dependency ids in application
    order with a sha256 of each diff, and ``failed``. A failure is recorded too
    (``ok=False``, empty sha) so OUTPUT can name it.

    Re-use is never trust in the record: the record is verified by rebuild. The base is
    rebuilt on every call (``node_base`` is deterministic and cheap), and a recorded
    ``ok`` base with the same baseline and the same ordered (id, diff digest) list is
    re-used (``reused=True``, the record is not rewritten) only when the rebuilt sha
    equals the recorded one. This is the accepted reading of "re-used instead of
    rebuilt" (#69 b C3): what is re-used is the record and the commit it names, never
    the work of checking them. A record that disagrees with its rebuild — forged, or
    from other inputs — is replaced by the rebuild. A symlinked record, a record that
    is not a regular file, or a symlink among the run dirs above it
    (``ctxstore.read_artifact_confined``) is refused outright and nothing is written.

    Once the node's run exists, its frozen packet ``baseline_sha`` is the base it ran
    from, so the record must keep describing that base: when the rebuild does not give
    that sha (its inputs changed, or it no longer builds), the call fails with
    ``node already started from <sha>`` and leaves the record as it is.

    An empty ``dep_changes`` returns ``baseline_sha`` and writes nothing. Never raises:
    an unsafe key or a record that cannot be written is a failure (``id=None``),
    because a base nobody can audit must not be handed to a node.
    """
    changes = list(dep_changes or [])
    if not changes:
        return node_base(repo, baseline_sha, [])
    if not _is_node_key(node_key):
        return _base_failure(None, f"unsafe node run key {node_key!r}")
    try:
        digests = _dep_digests(changes)
    except (AttributeError, TypeError, ValueError) as exc:
        return _base_failure(None, f"malformed dependency change: {exc}")
    deps = [d["id"] for d in digests]
    try:
        prior = ctxstore.read_artifact_confined(base, node_key, NODE_BASE_ARTIFACT)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        prior = None  # absent, unreadable or not JSON: nothing to re-use
    except ValueError as exc:  # a symlink on the way, or not a regular file
        return _base_failure(None, f"refusing the node base record path: {exc}", deps)
    started = _started_baseline(base, node_key)

    res = node_base(repo, baseline_sha, changes)
    if started is not None and not (res["ok"] and res["sha"] == started):
        now = (f"they now give {res['sha']}" if res["ok"]
               else f"its base no longer builds: {res['failed']['reason']}")
        return _base_failure(
            None if res["ok"] else res["failed"]["id"],
            f"node {node_key} already started from {started or '<unknown baseline>'}; "
            f"its base inputs changed and {now}. Its frozen baseline_sha names the "
            f"base it ran from, so {NODE_BASE_ARTIFACT} is left as it is", deps)
    if (isinstance(prior, dict) and prior.get("ok") is True
            and prior.get("baseline_sha") == baseline_sha
            and prior.get("deps") == digests
            and res["ok"] and prior.get("node_base_sha") == res["sha"]):
        return _base_result(True, res["sha"], deps, None, reused=True)

    record = {
        "schema": "node-base/1",
        "ok": res["ok"],
        "node_base_sha": res["sha"],
        "baseline_sha": baseline_sha,
        "deps": digests,
        "failed": res["failed"],
    }
    try:
        ctxstore.write_artifact_confined(base, node_key, NODE_BASE_ARTIFACT, record)
    except (OSError, ValueError) as exc:
        return _base_failure(None, f"node base could not be recorded: {exc}", deps)
    return res


def weave_baseline(base: str, session: str) -> str:
    """The weave baseline: the ``baseline_sha`` recorded in the ROOT run's state.

    DECOMPOSED puts ``git rev-parse HEAD`` in the weave packet once, and
    ``ctxstore.start_run`` stores it in the root run's state. Every node base and
    INTEGRATE's ``apply_union`` read it from there and never re-derive it, because each
    dependency's ``diff.patch`` was captured against that tree: a HEAD that moved since
    (a commit made between sessions, then a resume) must not become anyone's base.

    Raises ``ValueError`` when the root state cannot be read (``recorded_baseline``)
    or records no commit sha — a root started before the weave recorded its baseline,
    or a target that is not a git repository, where DECOMPOSED recorded ``""``. The
    message says so; nothing is guessed. A node without deps does not call this: it
    takes ``recorded_baseline`` as it is, ``""`` included, and INTEGRATE folds this
    refusal into the blocking ``baseline-sha-unresolved`` defect
    (``integrate.baseline_unresolved``) instead of stopping.
    """
    try:
        sha = recorded_baseline(base, session)
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read the weave root run's state: {exc}") from exc
    if not _SHA.fullmatch(sha):
        raise ValueError(
            f"the weave root run records no baseline_sha (got {sha!r}): it was started "
            "before the weave recorded its baseline at DECOMPOSED, or the target is not a "
            "git repository. A node base is never built on a re-derived HEAD; start a new "
            "weave run")
    return sha


def _job_states(dag: dict) -> dict:
    """``node_id -> job state`` from ``dag["jobs"]`` (``{}`` when that is not a list)."""
    jobs = dag.get("jobs")
    if not isinstance(jobs, list):
        return {}
    return {j.get("node_id"): j.get("state") for j in jobs if isinstance(j, dict)}


def node_base_for(base: str, session: str, node_id: str, repo: str = ".") -> dict:
    """The CLI's core: recorded weave baseline + DONE deps' diffs -> ``ensure_node_base``.

    Reads the weave baseline from the root run ``session`` resolves to
    (``weave_baseline``) and the weave DAG from the same run, orders ``node_id``'s
    transitive deps (``plandag.transitive_deps``), refuses any that is not DONE or that
    ran from a tree other than the one this base is built from, and reads each one's
    ``diff.patch`` from its node run directory (``"<session>/tasks/<dep>"``). Returns
    ``ensure_node_base``'s result plus ``node_id``, ``baseline_sha`` (the recorded weave
    baseline, ``""`` when there is none) and ``defect``; every refusal is a structured
    failure, never an exception. On failure ``defect`` is the node's named blocking
    defect ``node-base-failed:<id>``, which OUTPUT lists (the verdict's own blocker is
    ``final_aggregate``'s ``unresolved:<id>``, because the node's job is FAILED); on
    success it is ``None``.
    """
    baseline_sha = ""
    if not ctxstore.valid_run_id(session) or not ctxstore.valid_run_id(node_id):
        out = _base_failure(None, "session and node id must be safe run ids")
    else:
        try:
            baseline_sha = weave_baseline(base, session)
        except ValueError as exc:
            out = _base_failure(None, str(exc))
        else:
            out = _base_from_done_deps(base, session, node_id, baseline_sha, repo)
    out["node_id"] = node_id
    out["baseline_sha"] = baseline_sha
    out["defect"] = None if out["ok"] else {
        "id": f"node-base-failed:{node_id}",
        "category": "CORRECTNESS",
        "severity": "CRITICAL",
        "location": node_id,
        "fix": f"node {node_id} was not dispatched: {out['failed']['reason']}",
    }
    return out


def _dep_ran_from(base: str, session: str, dep: str, baseline_sha: str,
                  nodes: dict, applied: dict, repo: str) -> tuple[str | None, str]:
    """``(None, "")`` when ``dep`` ran from the tree its diff must apply to, else a reason.

    A dependency's ``diff.patch`` is relative to its own frozen ``baseline_sha``: the
    weave baseline for a dependency without deps, its own recorded node base for one
    with deps (whose record must itself be built on the weave baseline). Any other
    value means its diff was captured against a different tree, and applying it here
    would build a base nobody verified.

    For a dependency with deps the record is verified by rebuild (#69 b C1): its own
    base is rebuilt from ``applied`` -- ``dep_id -> diff`` for the dependency diffs this
    base is applying now, already read in topological order, so every dependency of
    ``dep`` is in it -- and must give the recorded ``node_base_sha``. A dependency diff
    rewritten after ``dep``'s base was built (a reaped first attempt writing late)
    fails here, naming ``dep``.
    """
    key = f"{session}/tasks/{dep}"
    node = nodes.get(dep)
    if isinstance(node, dict) and node.get("deps"):
        try:
            rec = ctxstore.read_artifact_confined(base, key, NODE_BASE_ARTIFACT)
        except (OSError, ValueError) as exc:
            return dep, f"cannot read the node base record of dependency {dep}: {exc}"
        if (not isinstance(rec, dict) or rec.get("ok") is not True
                or rec.get("baseline_sha") != baseline_sha
                or not isinstance(rec.get("node_base_sha"), str)
                or not _SHA.fullmatch(rec["node_base_sha"])):
            return dep, (f"dependency {dep} has no node base recorded on the weave "
                         f"baseline {baseline_sha}")
        expected, what = rec["node_base_sha"], "its recorded node base"
        own = plandag.transitive_deps(nodes, dep)
        missing = [d for d in own if d not in applied]
        rebuilt = (node_base(repo, baseline_sha, [{"id": d, "diff": applied[d]} for d in own])
                   if not missing else None)
        if rebuilt is None or not rebuilt["ok"] or rebuilt["sha"] != expected:
            if missing:
                now = f"its dependencies {missing} are not applied before it"
            elif rebuilt["ok"]:
                now = f"they build {rebuilt['sha']}"
            else:
                now = f"they no longer build: {rebuilt['failed']['reason']}"
            return dep, (f"dependency {dep}'s recorded node base {expected} is not verified "
                         f"by rebuild from the dependency diffs applied now ({now}); a diff "
                         f"its base was built from changed after {dep} ran")
    else:
        expected, what = baseline_sha, "the weave baseline"
    try:
        got = recorded_baseline(base, key)
    except (OSError, ValueError) as exc:
        return dep, f"cannot read the run state of dependency {dep}: {exc}"
    if got != expected:
        return dep, (f"dependency {dep} ran from baseline {got!r}, not {what} {expected}; "
                     "its diff.patch was captured against a different tree")
    return None, ""


def _base_from_done_deps(base: str, session: str, node_id: str, baseline_sha: str,
                         repo: str) -> dict:
    """``node_base_for`` once the ids are safe and the weave baseline is known.

    Reads the weave DAG (confined, like every other read here), refuses any transitive
    dependency that is not DONE or did not run from the tree its diff is relative to
    (``_dep_ran_from``), and hands the DONE dependencies' diffs to ``ensure_node_base``.
    """
    try:
        dag = ctxstore.read_artifact_confined(base, session, "plan.dag.json")
    except (OSError, ValueError) as exc:
        return _base_failure(None, f"cannot read the weave plan.dag.json: {exc}")
    nodes = dag.get("nodes") if isinstance(dag, dict) else None
    if not isinstance(nodes, dict) or node_id not in nodes:
        return _base_failure(None, f"node {node_id!r} is not in the weave DAG")
    try:
        deps = plandag.transitive_deps(nodes, node_id)
    except (ValueError, TypeError, AttributeError) as exc:
        return _base_failure(None, f"cannot order the node's dependencies: {exc}")
    states = _job_states(dag)
    applied: dict[str, str] = {}
    for dep in deps:
        if not ctxstore.valid_run_id(dep):
            return _base_failure(dep, f"dependency id {dep!r} is not a safe run id", deps)
        if states.get(dep) != "DONE":
            return _base_failure(
                dep, f"dependency {dep} is not DONE (state {states.get(dep)!r})", deps)
        blame, reason = _dep_ran_from(base, session, dep, baseline_sha, nodes, applied, repo)
        if blame is not None:
            return _base_failure(blame, reason, deps)
        try:
            applied[dep] = ctxstore.read_artifact_confined(
                base, f"{session}/tasks/{dep}", "diff.patch")
        except (OSError, ValueError) as exc:
            return _base_failure(
                dep, f"cannot read the diff.patch of dependency {dep}: {exc}", deps)
    changes = [{"id": dep, "diff": applied[dep]} for dep in deps]
    return ensure_node_base(base, f"{session}/tasks/{node_id}", repo, baseline_sha, changes)


_USAGE = "usage: uniontree node-base <base> <session> <node_id> [<repo>]\n"


def main(argv=None) -> int:
    """CLI: ``node-base <base> <session> <node_id> [<repo>]``.

    Prints ONE JSON line — ``{"ok", "sha", "deps", "reused", "failed", "defect",
    "node_id", "baseline_sha"}`` — and exits 0 when the base was built or re-used
    (``sha`` is the node packet's ``baseline_sha``; for a node without deps it is the
    recorded weave baseline itself, and nothing is recorded), 1 when it could not be
    (``failed`` names the dependency, or ``id=None``), 2 on a usage error. The base is
    always built on the weave baseline the root run recorded (``weave_baseline``),
    never on a sha the caller supplies. ``repo`` defaults to the current directory.
    Every value is an argv token, never interpolated into source.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] != ["node-base"] or len(args) not in (4, 5):
        sys.stderr.write(_USAGE)
        return 2
    base, session, node_id = args[1:4]
    repo = args[4] if len(args) == 5 else "."
    out = node_base_for(base, session, node_id, repo)
    sys.stdout.write(json.dumps(out, sort_keys=True) + "\n")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
