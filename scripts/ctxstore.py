"""atlas-orchestrator run persistence: immutable intent, canonical state machine, telemetry ledger.

Ported and extended from apex ``ctxstore.py``. State for one run lives under
``<base>/<run_id>/`` (``base`` defaults to ``.atlas/`` in the target repo, per PLAN
OD-3). This module holds NO prompting knowledge — only deterministic persistence +
the compaction-surviving ledger that the orchestrator resumes from.

Key atlas-orchestrator extensions over apex:

- ``STAGES`` — the single source of truth for the canonical state machine
  (PLAN §2 fact 13), quoted verbatim by the SKILL and by ``verdict.missing_stages``.
- ``advance(..., stage="REFINE")`` increments a **persisted** refine counter; the
  authoritative count is the number of ``REFINE`` entries in the append-only
  ``log.jsonl`` ledger (PLAN V2), read back by ``get_refine_passes`` — never from
  model memory.
- ``init_run`` freezes the whole immutable task packet (intent, success_criteria,
  verify_cmd, scope_paths, baseline_sha) so ``validate("context", state)`` passes
  from INIT onward, before CODED.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import time

# ---------------------------------------------------------------------------
# Canonical state machine (PLAN §2 fact 13 — single source of truth, DS-4).
#   INIT → INTENT_CAPTURED → [CLARIFY] → TRIAGED → GROUNDED → CODED
#        → VERIFIED → [REFINE]* → OUTPUT
# ``STAGES`` is the full ordered sequence; ``MANDATORY_STAGES`` must each be
# recorded exactly once, in order; ``CONDITIONAL_STAGES`` are recorded only when
# their trigger fires (CLARIFY) or once per refine pass (REFINE).
# ---------------------------------------------------------------------------
#: Run states from which nothing continues. The SAME set ``scripts/resume.py``
#: uses to decide what may be resumed, imported rather than retyped: a run this
#: module called finished and that one called resumable would be the H5 collision
#: wearing a second face. `resume` imports only the stdlib, so this is not a cycle.
from scripts.resume import TERMINAL_RUN_STATES

STAGES: tuple[str, ...] = (
    "INIT",
    "INTENT_CAPTURED",
    "CLARIFY",
    "TRIAGED",
    "GROUNDED",
    "CODED",
    "VERIFIED",
    "REFINE",
    "OUTPUT",
)
CONDITIONAL_STAGES: tuple[str, ...] = ("CLARIFY", "REFINE")
MANDATORY_STAGES: tuple[str, ...] = tuple(
    s for s in STAGES if s not in CONDITIONAL_STAGES
)


def _run_dir(base: str, run_id: str) -> pathlib.Path:
    """Return the directory ``<base>/<run_id>/`` that holds one run's files.

    Everything a single run owns lives under this directory:

    - ``intent.txt`` — the immutable raw intent (``init_run``, written once).
    - ``state.json`` — the context/state ledger validated against the ``context``
      schema (immutable packet fields + ``stages`` map + ``refine_passes``).
    - ``log.jsonl`` — append-only per-stage telemetry (one line per ``advance``);
      the count of its ``REFINE`` lines is the authoritative refine-pass counter.
    - arbitrary named artifacts (e.g. ``critic.json``) via ``write_artifact``.
    - ``draft.md`` plus versioned ``draft.vN.md`` snapshots via ``write_draft``.
    """
    return pathlib.Path(base) / run_id


def _now() -> str:
    """Return the current UTC time as an ISO-8601 ``Z`` stamp (ledger telemetry only)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _write_state(base: str, run_id: str, state: dict) -> None:
    """Persist ``state`` to ``state.json``, refreshing the ``updated_ts`` stamp."""
    state["updated_ts"] = _now()
    (_run_dir(base, run_id) / "state.json").write_text(
        json.dumps(state, indent=2), encoding="utf-8"
    )


def _append_log(base: str, run_id: str, entry: dict) -> None:
    """Append one JSON line to the run's append-only ``log.jsonl`` telemetry ledger."""
    p = _run_dir(base, run_id) / "log.jsonl"
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


#: ``(session run id, archive name)`` for every run this process moved aside, in
#: order. Not state -- the disk is the state -- but the orchestrator has no other
#: way to tell the user WHERE their previous review went, and "it is preserved" is
#: only reassuring if it names the place.
_ARCHIVED_RUNS: list[tuple[str, str]] = []


def archived_runs() -> list[tuple[str, str]]:
    """Runs archived by this process, oldest first."""
    return list(_ARCHIVED_RUNS)


class StaleRunCollisionError(RuntimeError):
    """A second, DIFFERENT request arrived on a run id whose run already finished.

    H5. One Claude Code session is one ``$ATLAS_SESSION_ID``, and the run id IS the
    session id, so a second `/atlas` request in the same session addresses the run
    the first one completed. :func:`init_run` is idempotent by design -- the Context
    Fidelity Law forbids overwriting a captured intent -- so the second request used
    to inherit the FIRST one's frozen packet in silence: its intent, its
    ``scope_paths``, its ``verify_cmd`` and its ``baseline_sha``, while the
    orchestrator believed it was reviewing the new request.

    MEASURED AT HEAD BEFORE THIS EXISTED: request 2 ran with ``intent='review 1'``
    and ``baseline_sha='aaa'``. It did NOT produce a false green -- the resulting
    ``OUTPUT -> INIT`` adjacency trips ``floorsynth.stale_verdict_defects`` and the
    run ends UNVERIFIED -- but it burned an entire review to arrive at a CRITICAL
    whose stated diagnosis ("the tree may have mutated after verification") is
    about something else entirely.

    This does not make a second review WORK; that is H5's remaining half and needs
    one run per request. It makes the collision loud at the only moment it is cheap
    to act on, and it re-keys nothing -- resume adopts only NON-terminal runs, so no
    resume path can reach this. An IDENTICAL re-invocation is still idempotent and
    still silent, because that is a retry, not a collision.
    """


def _archive_finished_run(base: str, run_id: str) -> str:
    """Move a COMPLETED run aside so ``run_id`` is free again; return its new name.

    THE INSIGHT H5 MISSED FOR A YEAR. One Claude Code session is one
    ``$ATLAS_SESSION_ID``, the run id IS the session id, and that id is written
    literally at 150 sites across the two SKILL runtimes -- including five paths
    built BY HAND that no ``ctxstore`` change can reach (``git worktree add``,
    ``ctxevents.record``, ``rollback_driver``, the readiness probe, the diff
    location). Every design that tried to give the SECOND run a different id had to
    reach all of them, which is why each one was correctly declined as too large.

    Nobody tried moving the FIRST run instead. Archiving ``<sid>`` to ``<sid>.1``
    leaves ``<sid>`` free, so request 2 runs under the id every one of those 150
    sites already writes -- no re-keying, no platform assumption, no edit to the
    resume check whose mis-keying once made a compacted session adopt another
    session's packet.

    The completed run is PRESERVED, not deleted: its ``state.json``, ``log.jsonl``,
    artifacts and draft all move intact, and it stays terminal so ``resume`` keeps
    ignoring it. ``.N`` is inside ``_RUN_ID_RE``'s charset, so the archive is itself
    a valid, addressable run id.
    """
    d = _run_dir(base, run_id)
    n = 1
    while _run_dir(base, "%s.%d" % (run_id, n)).exists():
        n += 1
    archived = "%s.%d" % (run_id, n)
    d.rename(_run_dir(base, archived))
    return archived


def init_run(base: str, run_id: str, task_packet: dict) -> None:
    """Create the run directory and freeze the immutable task packet into state.

    Writes ``intent.txt`` once (never overwritten — Context Fidelity Law) and, if no
    ``state.json`` exists yet, an initial context/state that already carries every
    field the ``context`` schema requires (intent, frozen ``success_criteria``,
    ``verify_cmd``, ``scope_paths``, ``baseline_sha``, ``draft_ref``, an empty
    ``stages`` map and ``refine_passes`` at 0), so ``validate("context", state)``
    passes from INIT onward — before CODED. Re-invocation is idempotent and never
    mutates a captured intent or frozen criteria.

    The optional ``clarify_resolution`` field is intentionally omitted here; it is
    written only when the CLARIFY trigger fires (via ``advance(..., updates=...)``).
    """
    d = _run_dir(base, run_id)
    d.mkdir(parents=True, exist_ok=True)
    intent = str(task_packet.get("intent", ""))
    intent_path = d / "intent.txt"
    # H5: never continue on top of when a DIFFERENT request lands on a finished run.
    # Checked before any write, so a refused call leaves the completed run exactly
    # as it was -- a guard that half-wrote would be worse than the defect.
    if (d / "state.json").exists():
        prior = get_state(base, run_id)
        if (prior.get("current_state") in TERMINAL_RUN_STATES
                and str(prior.get("intent", "")) != intent):
            # A SECOND, different request on a session whose run already finished.
            # Archive the finished one and take the id back, so this request gets a
            # genuinely fresh run rather than the first request's frozen packet.
            try:
                archived = _archive_finished_run(base, run_id)
            except OSError as exc:
                # FAIL CLOSED. If the completed run cannot be moved aside, the only
                # alternative is to continue on top of it -- which is the defect.
                raise StaleRunCollisionError(
                    "run %r already finished at %s with a different intent, and it "
                    "could not be archived (%s). Continuing would review THIS "
                    "request against the FIRST one's frozen packet -- its intent, "
                    "scope_paths, verify_cmd and baseline_sha -- while reporting on "
                    "this one. Start a new session for a new review."
                    % (run_id, prior.get("current_state"), exc)) from exc
            d = _run_dir(base, run_id)
            d.mkdir(parents=True, exist_ok=True)
            intent_path = d / "intent.txt"
            _ARCHIVED_RUNS.append((run_id, archived))
    intent_path = d / "intent.txt"
    if not intent_path.exists():
        intent_path.write_text(intent, encoding="utf-8")
    if not (d / "state.json").exists():
        _write_state(base, run_id, {
            "run_id": run_id,
            "created_ts": _now(),
            "updated_ts": _now(),
            "current_state": "INIT",
            "intent": intent,
            "success_criteria": list(task_packet.get("success_criteria", [])),
            "stages": {},
            "refine_passes": 0,
            "draft_ref": "",
            "verify_cmd": str(task_packet.get("verify_cmd", "")),
            "scope_paths": list(task_packet.get("scope_paths", [])),
            "baseline_sha": str(task_packet.get("baseline_sha", "")),
        })


def get_state(base: str, run_id: str) -> dict:
    """Load and return the run's ``state.json`` (raises if the run does not exist)."""
    return json.loads(
        (_run_dir(base, run_id) / "state.json").read_text(encoding="utf-8")
    )


#: The packet fields DS-7 calls frozen. ``init_run`` writes them; the CLARIFY fold
#: may still amend them (``SKILL.md``: *"packet fields are still mutable only here,
#: before they are used"*); after ``TRIAGED`` is recorded they are immutable.
#:
#: MEASURED 2026-09-12, and the reason this guard exists: ``advance`` merged
#: ``updates`` into the state dict unconditionally, so every one of these could be
#: rewritten at ANY stage with ``validate`` returning ``[]`` and no defect raised.
#: ``verify_cmd`` -> ``"exit 0"`` is the sharpest: ``runcheck`` then returns ok on a
#: command that tests nothing, and lens 5 (DOES-IT-RUN) is the mandatory, fully
#: deterministic one. ``success_criteria`` -> ``["TRIVIAL"]`` guts lens 6 the same
#: way. A "frozen packet" that any transition can rewrite is not frozen, and the
#: whole verification rests on it being so.
FROZEN_PACKET_FIELDS: frozenset[str] = frozenset({
    "intent", "success_criteria", "scope_paths", "verify_cmd", "baseline_sha",
})

#: The stage whose record closes the mutable window. Named rather than indexed so a
#: change to STAGES cannot silently move the freeze.
PACKET_FREEZE_STAGE = "TRIAGED"


class FrozenPacketError(ValueError):
    """Raised when a transition tries to rewrite a frozen packet field."""


def packet_is_frozen(state: dict) -> bool:
    """True once ``TRIAGED`` is recorded done — the packet is immutable from there."""
    rec = (state.get("stages") or {}).get(PACKET_FREEZE_STAGE) or {}
    return rec.get("status") == "done"


def advance(base: str, run_id: str, stage: str, updates: dict | None = None, **telemetry) -> dict:
    """Record one canonical stage transition: mark the stage, log it, persist.

    Marks ``stages[stage]`` done and sets ``current_state``; appends exactly one
    ``log.jsonl`` telemetry line (``{run_id, stage, ts}`` plus any ``**telemetry``
    extras such as ``agent`` / ``est_tokens`` / ``verdict``); and — when
    ``stage == "REFINE"`` — refreshes the persisted ``refine_passes`` to the count
    of ``REFINE`` entries now in the ledger (monotonic across re-drafts, PLAN V2).
    Optional ``updates`` merge state fields (e.g. ``clarify_resolution``,
    ``draft_ref``) atomically with the transition.

    The transition is not "done" until this returns; returns the updated state dict.
    """
    st = get_state(base, run_id)
    previous_resolution = st.get("clarify_resolution")
    def structured(value):
        return isinstance(value, (dict, list)) or (
            isinstance(value, str) and value.lstrip().startswith(("{", "["))
        )
    if updates and "clarify_resolution" in updates and structured(previous_resolution) and not structured(updates["clarify_resolution"]):
        raise ValueError("cannot erase a structured grilling interview")
    if updates and "clarify_resolution" in updates and isinstance(previous_resolution, str):
        replacement = updates["clarify_resolution"]
        if structured(previous_resolution) and isinstance(replacement, str) and structured(replacement):
            try:
                old_interview = json.loads(previous_resolution)
                new_interview = json.loads(replacement)
            except ValueError:
                pass  # malformed records remain blocked at TRIAGED
            else:
                if isinstance(old_interview, dict) and isinstance(new_interview, dict) and old_interview.get("clear_task") is False and new_interview.get("clear_task") is True:
                    raise ValueError("cannot relabel an existing interview as a clear task")
    if stage == PACKET_FREEZE_STAGE:
        resolution = (updates or {}).get("clarify_resolution", previous_resolution)
        if structured(previous_resolution) and not structured(resolution):
            raise ValueError("cannot erase structured grilling resolution before packet freeze")
        # New interviews have an explicit structured format. Historical plain
        # text resolutions retain their old behavior; malformed/unknown JSON
        # cannot disguise a new interview as a legacy record.
        if structured(resolution):
            from scripts import grilling_state
            if not isinstance(resolution, str):
                raise ValueError("structured grilling resolution must be a JSON string")
            interview = grilling_state.load(resolution)
            if not grilling_state.triage_ready(interview):
                raise ValueError("cannot freeze packet before explicit grilling confirmation")
    if updates and packet_is_frozen(st):
        frozen = sorted(FROZEN_PACKET_FIELDS & set(updates))
        if frozen:
            raise FrozenPacketError(
                "refusing to rewrite frozen packet field(s) %s at stage %r: the packet "
                "froze when %s was recorded. These fields are the basis of the whole "
                "verification -- rewriting verify_cmd or success_criteria mid-run makes "
                "the mandatory deterministic lenses pass on a run that tested nothing. "
                "If the intent genuinely changed, that is a NEW run, not an update."
                % (frozen, stage, PACKET_FREEZE_STAGE)
            )
    st["current_state"] = stage
    if updates:
        st.update(updates)
    st.setdefault("stages", {})[stage] = {"status": "done", "ts": _now()}
    entry = {"run_id": run_id, "stage": stage, "ts": _now()}
    entry.update(telemetry)
    _append_log(base, run_id, entry)
    if stage == "REFINE":
        st["refine_passes"] = get_refine_passes(base, run_id)
    _write_state(base, run_id, st)
    return st


def _iter_log_records(base: str, run_id: str):
    """Yield each parsed dict line of the run's append-only ``log.jsonl``, in append order.

    The single JSONL ledger scanner shared by ``get_refine_passes`` and
    ``pending_rollback`` (behavior-preserving extraction, LOW-2): an absent ledger yields
    nothing; blank lines and JSON-decode-error lines are skipped; only ``dict`` records are
    yielded (non-dict JSON is dropped, matching both callers' prior ``isinstance`` guards).
    Deliberately does NOT guard ``read_text`` against ``OSError`` — that preserves the exact
    frozen behavior of both callers (an unreadable ledger raises, as before).
    """
    p = _run_dir(base, run_id) / "log.jsonl"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            yield rec


def get_refine_passes(base: str, run_id: str) -> int:
    """Return the authoritative refine-pass count = ``REFINE`` lines in ``log.jsonl``.

    Reads the on-disk telemetry ledger, never model memory (PLAN V2). Returns 0 when
    no refine pass has been recorded (or no ledger exists yet). Malformed/blank lines
    are skipped rather than raising, so a partially-written ledger still counts.
    """
    count = 0
    for rec in _iter_log_records(base, run_id):
        if rec.get("stage") == "REFINE":
            count += 1
    return count


# ---------------------------------------------------------------------------
# Two-phase rollback ledger ops (Phase 3, additive — PURE PERSISTENCE, no subprocess).
# Rollback markers carry stage=="ROLLBACK" (NOT "REFINE"), so the authoritative refine
# counter (get_refine_passes) is provably unaffected; log.jsonl is only appended to. The
# git reset itself lives in scripts/rollback_driver.py — ctxstore never shells out.
# ---------------------------------------------------------------------------
_ROLLBACK_STAGE = "ROLLBACK"
_ROLLBACK_INTENT = "rollback_intent"
_ROLLBACK_COMPLETE = "rollback_complete"


def last_green_stage(state: dict) -> str | None:
    """Return the latest green checkpoint stage recorded in ``state`` (PURE — no I/O).

    A green checkpoint is an entry in ``state["checkpoints"]`` — a map
    ``{stage_name: checkpoint_sha}`` the orchestrator populates (via
    ``advance(..., updates={"checkpoints": ...})``) each time it commits/stashes a per-stage
    code ref on the isolated ``atlas/<run_id>`` branch. The "last STABLE state" is the
    recorded checkpoint whose stage sits furthest along ``STAGES`` — so a rollback restores
    the most recent green ref, never ``baseline_sha``. Returns the stage name, or ``None``
    when no checkpoint has been recorded. Reads only its argument.
    """
    checkpoints = state.get("checkpoints") or {}
    named = [s for s in checkpoints if s in STAGES]
    if not named:
        return None
    return max(named, key=STAGES.index)


def rollback_to(base: str, run_id: str, target_sha: str, target_stage: str, event: str) -> dict:
    """Append ONE two-phase rollback marker and persist a new state revision (PURE persistence).

    ``event`` is ``"rollback_intent"`` (recorded BEFORE the driver's ``git reset``) or
    ``"rollback_complete"`` (recorded AFTER it). ``target_stage`` must be a known
    ``STAGES`` member. The appended ``log.jsonl`` line carries ``stage == "ROLLBACK"``
    (never ``"REFINE"``), so ``get_refine_passes`` is provably unaffected — the refine
    counter stays monotonic however many rollbacks occur. ``log.jsonl``/``intent.txt``
    are only appended to, never truncated.

    On ``rollback_intent`` a ``rollback_pending`` marker (target sha + stage) is written into
    the state so a torn run is recoverable; on ``rollback_complete`` the marker is cleared and
    ``current_state`` re-enters ``target_stage`` (a rolled-back run re-enters VERIFIED and
    terminates through OUTPUT as ⚠️ UNVERIFIED). Both argument checks fire BEFORE any write,
    so a rejected call leaves no partial marker. Contains **no subprocess/git**. Returns the
    updated state dict.
    """
    if event not in (_ROLLBACK_INTENT, _ROLLBACK_COMPLETE):
        raise ValueError(f"unknown rollback event: {event!r}")
    if target_stage not in STAGES:
        raise ValueError(f"unknown rollback target stage: {target_stage!r}")
    st = get_state(base, run_id)
    entry = {
        "run_id": run_id,
        "stage": _ROLLBACK_STAGE,
        "event": event,
        "target_sha": target_sha,
        "target_stage": target_stage,
        "ts": _now(),
    }
    _append_log(base, run_id, entry)
    if event == _ROLLBACK_INTENT:
        st["rollback_pending"] = {"target_sha": target_sha, "target_stage": target_stage}
    else:
        st.pop("rollback_pending", None)
        st["current_state"] = target_stage
    _write_state(base, run_id, st)
    return st


def pending_rollback(base: str, run_id: str) -> dict | None:
    """Return the target of an in-flight rollback (intent w/o complete), else ``None``.

    Mirrors ``get_refine_passes``: authoritative recovery state is re-derived from the
    append-only ``log.jsonl``, never trusted from a possibly-torn ``state.json``. Scans
    ROLLBACK lines in append order — an intent opens a pending target, its matching complete
    closes it. A trailing open intent (the crash-between-steps case) is returned as
    ``{"target_sha", "target_stage"}`` so the driver can REDO the idempotent reset. Blank or
    malformed lines are skipped, never raised on.
    """
    pending: dict | None = None
    for rec in _iter_log_records(base, run_id):
        if rec.get("stage") != _ROLLBACK_STAGE:
            continue
        if rec.get("event") == _ROLLBACK_INTENT:
            pending = {
                "target_sha": rec.get("target_sha", ""),
                "target_stage": rec.get("target_stage", ""),
            }
        elif rec.get("event") == _ROLLBACK_COMPLETE:
            pending = None
    return pending


def write_artifact(base: str, run_id: str, name: str, data) -> str:
    """Write a named run artifact (JSON-encoded for dict/list, else str); return its path."""
    p = _run_dir(base, run_id) / name
    p.write_text(
        json.dumps(data, indent=2) if isinstance(data, (dict, list)) else str(data),
        encoding="utf-8",
    )
    return str(p)


def write_artifact_atomic(base: str, run_id: str, name: str, data) -> pathlib.Path:
    """Crash-safe ``write_artifact``: serialize to a ``.tmp`` sibling then atomically
    ``os.replace`` it onto the target.

    Matches ``write_artifact``'s serialization (JSON for dict/list, else ``str``) and
    return-value semantics, adding only atomicity: because ``os.replace`` is atomic on
    POSIX, a crash mid-write can leave at most a stale ``.tmp`` sibling — never a torn
    ``plan.dag.json``. On success the ``.tmp`` sibling is consumed by the rename, so no
    partial file remains. Returns the target ``Path``. Does not touch ``write_artifact``.
    """
    p = _run_dir(base, run_id) / name
    tmp = p.with_name(p.name + ".tmp")
    payload = (
        json.dumps(data, indent=2) if isinstance(data, (dict, list)) else str(data)
    )
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, p)
    return p


def read_artifact(base: str, run_id: str, name: str):
    """Read a named run artifact; ``.json`` files are parsed, everything else returned as text."""
    p = _run_dir(base, run_id) / name
    txt = p.read_text(encoding="utf-8")
    return json.loads(txt) if name.endswith(".json") else txt


def write_draft(base: str, run_id: str, text: str) -> str:
    """Append a new draft revision (``draft.vN.md``), update the ``draft.md`` pointer.

    Also records the new revision path in the state's ``draft_ref`` field so the
    context/state always points at the latest draft. Returns the versioned path.
    """
    d = _run_dir(base, run_id)
    n = len(list(d.glob("draft.v*.md"))) + 1
    name = f"draft.v{n}.md"
    p = d / name
    p.write_text(text, encoding="utf-8")
    (d / "draft.md").write_text(text, encoding="utf-8")
    st = get_state(base, run_id)
    st["draft_ref"] = name
    _write_state(base, run_id, st)
    return str(p)


def read_draft(base: str, run_id: str) -> str:
    """Return the latest draft text (raises if no draft has been written)."""
    return (_run_dir(base, run_id) / "draft.md").read_text(encoding="utf-8")


# A run_id is a path component AND, from Phase 3, part of `git worktree add` argv.
# Restricting it to [A-Za-z0-9._-], banning a leading '-' (argv option injection)
# and banning a bare '.'/'..' makes both uses safe by construction.
_RUN_ID_RE = re.compile(r"\A(?!-)[A-Za-z0-9._-]{1,128}\Z")


def valid_run_id(run_id) -> bool:
    """True iff ``run_id`` is safe as a path component and as an argv token."""
    if not isinstance(run_id, str):
        return False
    if run_id in (".", ".."):
        return False
    return bool(_RUN_ID_RE.match(run_id))


def write_artifact_confined(base: str, run_id: str, name: str, data) -> pathlib.Path:
    """Write ``data`` under the run dir, refusing traversal and symlinked components.

    ``write_artifact`` is a bare ``write_text`` that follows symlinks at every
    component. Callers that persist ATTACKER-INFLUENCEABLE bytes must use this hand
    instead: in interactive mode ``review_root == "."``
    (``skills/atlas/SKILL.md:328``), so ``.atlas/`` sits inside the coder's own
    writable root and any component could be replaced with a symlink.

    Raises ``ValueError`` on an invalid ``run_id``, on a target that resolves
    outside the run dir, or on any symlinked component. Writes via
    ``O_NOFOLLOW|O_CREAT|O_EXCL`` + ``os.replace`` so the final placement is atomic.
    """
    if not valid_run_id(run_id):
        raise ValueError("unsafe run_id: %r" % (run_id,))
    rel = pathlib.PurePosixPath(name)
    if rel.is_absolute() or not rel.parts or any(p in ("", ".", "..") for p in rel.parts):
        raise ValueError("unsafe artifact name: %r" % (name,))
    # Anchor containment on BASE, never on the run dir: resolve()ing the run dir would
    # move the confinement root onto a symlink target the coder chose.
    base_dir = pathlib.Path(base).resolve()
    run_dir = base_dir / run_id
    if run_dir.is_symlink():
        raise ValueError("symlinked run dir: %s" % run_dir)
    # Walk the UNRESOLVED components: this is what catches a symlink pointing back
    # INSIDE the run dir (untrusted/ -> .), which containment alone cannot see.
    probe = run_dir
    for part in rel.parts:
        probe = probe / part
        if probe.is_symlink():
            raise ValueError("symlinked path component: %s" % probe)
    resolved = probe
    if not resolved.resolve().is_relative_to(run_dir):
        raise ValueError("artifact escapes the run dir: %r" % (name,))
    resolved.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data, indent=2, sort_keys=True)
    tmp = resolved.parent / ("%s.%d.tmp" % (resolved.name, os.getpid()))
    tmp.unlink(missing_ok=True)          # a pre-planted sibling must not deny the write
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, resolved)
    return resolved
