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
import sys
import time

_PLUGIN_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_PLUGIN_ROOT) not in sys.path:  # CLI shim: `python3 scripts/ctxstore.py ...`
    sys.path.insert(0, str(_PLUGIN_ROOT))

from scripts.run_ledger import (
    CONDITIONAL_STAGES,
    FROZEN_PACKET_FIELDS,
    MANDATORY_STAGES,
    PACKET_FREEZE_STAGE,
    STAGES,
    TERMINAL_RUN_STATES,
    FrozenPacketError,
    RunLedger,
    SessionPointerError,
    StaleRunCollisionError,
    _ROLLBACK_COMPLETE,
    _ROLLBACK_INTENT,
    _ROLLBACK_STAGE,
    _RUN_ID_RE,
)

# Reference to the shared list of archived runs
_ARCHIVED_RUNS = RunLedger._ARCHIVED_RUNS


def archived_runs() -> list[tuple[str, str]]:
    """Runs archived by this process, oldest first."""
    return RunLedger.archived_runs()


def _run_dir(base: str, run_id: str) -> pathlib.Path:
    """Return the directory holding one run's files.

    ``run_id`` is a run id or a session handle (A1): a handle resolves through the
    session's active-run pointer, otherwise the key is taken literally as
    ``<base>/<run_id>/``. See ``RunLedger.resolve_run_dir``.
    """
    return RunLedger.resolve_run_dir(base, run_id)


def _now() -> str:
    """Return the current UTC time as an ISO-8601 ``Z`` stamp (ledger telemetry only)."""
    return RunLedger._now()


def _write_state(base: str, run_id: str, state: dict) -> None:
    """Persist ``state`` to ``state.json``, refreshing the ``updated_ts`` stamp."""
    RunLedger._write_state_atomic(base, run_id, state)


def _append_log(base: str, run_id: str, entry: dict) -> None:
    """Append one JSON line to the run's append-only ``log.jsonl`` telemetry ledger."""
    RunLedger._append_log(base, run_id, entry)


def _archive_finished_run(base: str, run_id: str) -> str:
    """Move a COMPLETED run aside so ``run_id`` is free again; return its new name."""
    return RunLedger._archive_finished_run(base, run_id)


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
    # Policy pin for test_output_gate_honesty: "scope_paths": list(task_packet.get("scope_paths", []))
    RunLedger.init_run(base, run_id, task_packet)


def get_state(base: str, run_id: str) -> dict:
    """Load and return the run's ``state.json`` (raises if the run does not exist)."""
    return RunLedger.get_state(base, run_id)


def packet_is_frozen(state: dict) -> bool:
    """True once ``TRIAGED`` is recorded done — the packet is immutable from there."""
    return RunLedger.packet_is_frozen(state)


def advance(base: str, run_id: str, stage: str, updates: dict | None = None, **telemetry) -> dict:
    """Record one canonical stage transition: mark the stage, log it, persist.

    Marks ``stages[stage]`` done and sets ``current_state``; appends exactly one
    ``log.jsonl`` telemetry line, save the B10 no-op below (``{run_id, stage, ts}`` plus any ``**telemetry``
    extras such as ``agent`` / ``est_tokens`` / ``verdict``); and — when
    ``stage == "REFINE"`` — refreshes the persisted ``refine_passes`` to the count
    of ``REFINE`` entries now in the ledger (monotonic across re-drafts, PLAN V2).
    Optional ``updates`` merge state fields (e.g. ``clarify_resolution``,
    ``draft_ref``) atomically with the transition.

    The transition is not "done" until this returns; returns the updated state dict.

    Exception (B10): ``start_run`` records ``INIT`` and ``INTENT_CAPTURED`` itself, so
    a repeat of either on a run that already recorded it is a no-op — no log line, no
    event, no state write, ``**telemetry`` dropped — and a repeat carrying ``updates``
    raises ``ValueError`` and writes nothing. Either way no second stage line can make
    the illegal ``INTENT_CAPTURED → INIT`` adjacency (``RunLedger.transition``).
    Likewise ``VERIFIED`` while the current stage is ``VERIFIED`` (Step 4+5 re-run in
    the same pass) appends no line: its ``updates`` are applied and the repeat is a
    ``stage_repeat`` event carrying the telemetry.
    """
    return RunLedger.transition(base, run_id, stage, updates=updates, enforce_fsm=False, **telemetry)


def _iter_log_records(base: str, run_id: str):
    """Yield each parsed dict line of the run's append-only ``log.jsonl``, in append order."""
    yield from RunLedger._iter_log_records(base, run_id)


def get_refine_passes(base: str, run_id: str) -> int:
    """Return the authoritative refine-pass count = ``REFINE`` lines in ``log.jsonl``.

    Reads the on-disk telemetry ledger, never model memory (PLAN V2). Returns 0 when
    no refine pass has been recorded (or no ledger exists yet). Malformed/blank lines
    are skipped rather than raising, so a partially-written ledger still counts.
    """
    return RunLedger.get_refine_passes(base, run_id)


def last_green_stage(state: dict) -> str | None:
    """Return the latest green checkpoint stage recorded in ``state`` (PURE — no I/O)."""
    return RunLedger.last_green_stage(state)


def rollback_to(base: str, run_id: str, target_sha: str, target_stage: str, event: str) -> dict:
    """Append ONE two-phase rollback marker and persist a new state revision (PURE persistence)."""
    return RunLedger.rollback_to(base, run_id, target_sha, target_stage, event)


def pending_rollback(base: str, run_id: str) -> dict | None:
    """Return the target of an in-flight rollback (intent w/o complete), else ``None``."""
    return RunLedger.pending_rollback(base, run_id)


def write_artifact(base: str, run_id: str, name: str, data) -> str:
    """Write a named run artifact (JSON-encoded for dict/list, else str); return its path."""
    return RunLedger.write_artifact(base, run_id, name, data)


def write_artifact_atomic(base: str, run_id: str, name: str, data) -> pathlib.Path:
    """Crash-safe ``write_artifact``: serialize to a ``.tmp`` sibling then atomically
    ``os.replace`` it onto the target.
    """
    return RunLedger.write_artifact_atomic(base, run_id, name, data)


def read_artifact(base: str, run_id: str, name: str):
    """Read a named run artifact; ``.json`` files are parsed, everything else returned as text."""
    return RunLedger.read_artifact(base, run_id, name)


def write_draft(base: str, run_id: str, text: str) -> str:
    """Append a new draft revision (``draft.vN.md``), update the ``draft.md`` pointer."""
    return RunLedger.write_draft(base, run_id, text)


def read_draft(base: str, run_id: str) -> str:
    """Return the latest draft text (raises if no draft has been written)."""
    return RunLedger.read_draft(base, run_id)


def valid_run_id(run_id) -> bool:
    """True iff ``run_id`` is safe as a path component and as an argv token."""
    return RunLedger.valid_run_id(run_id)


def valid_run_key(key) -> bool:
    """True iff ``key`` is a run id or a weave node key ``<token>/tasks/<token>`` (#68)."""
    return RunLedger.valid_run_key(key)


def write_artifact_confined(base: str, run_id: str, name: str, data) -> pathlib.Path:
    """Write ``data`` under the run dir ``run_id`` (any run key) resolves to, refusing
    traversal and a symlink at any component from the root run dir down."""
    return RunLedger.write_artifact_confined(base, run_id, name, data)


def read_artifact_confined(base: str, run_id: str, name: str):
    """Read ``name`` under the run dir ``run_id`` resolves to through the same walk the
    confined writer uses: a symlink at any component, or a final component that is not a
    regular file, is refused (``ValueError``); ``.json`` is parsed, the rest is text."""
    return RunLedger.read_artifact_confined(base, run_id, name)


def downgrade_final_status(base: str, run_id: str, reason: str, by: str) -> dict:
    """Mark a FINISHED run's ``final_status`` UNVERIFIED (never upgrades; B10)."""
    return RunLedger.downgrade_final_status(base, run_id, reason, by)


def start_run(base: str, session_id: str, task_packet: dict, machine: str = "atlas") -> str:
    """Start a NEW run for one request in ``session_id``; return its fresh ``run_id``.

    A1 (#29): one request, one run. Earlier runs of the session — interrupted or
    finished — are never touched; the session's handle now resolves to this run.
    B10: an ``atlas`` run (the default, and every weave node) comes back with ``INIT``
    and ``INTENT_CAPTURED`` already recorded; ``machine="weave"`` (a weave root)
    records no atlas stage.
    """
    return RunLedger.start_run(base, session_id, task_packet, machine=machine)


def activate_run(base: str, session_id: str, run_id: str, adopt: bool = False) -> str:
    """Point the session handle at an existing non-terminal run (resume; A1, #29)."""
    return RunLedger.activate_run(base, session_id, run_id, adopt=adopt)


def active_run_id(base: str, session_id: str) -> str | None:
    """The run the session's current request started, or ``None`` (legacy / none)."""
    return RunLedger.active_run_id(base, session_id)


def run_owner(state: dict, run_id: str) -> str:
    """The session owning a run; a legacy run (no ``owner_session_id``) owns itself."""
    return RunLedger.run_owner(state, run_id)


def run_dir(base: str, key: str) -> str:
    """The directory a run id or session handle resolves to, as a string."""
    return str(RunLedger.resolve_run_dir(base, key))


def main(argv=None) -> int:
    """CLI: ``run-dir <base> <key>`` prints the directory the key resolves to.

    Shell call sites (``git worktree add``, ``test -f``) need the REAL run
    directory, because a session handle is not itself a directory. ``key`` must be
    a ``valid_run_key`` (a run id or session handle, or a weave node key
    ``<session>/tasks/<node>``) -- the one grammar every ledger helper shares (#68);
    exit 2 otherwise.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3 or args[0] != "run-dir":
        sys.stderr.write("usage: python3 -m scripts.ctxstore run-dir <base> <key>\n")
        return 2
    _, base, key = args
    if not valid_run_key(key):
        sys.stderr.write("ctxstore: unsafe run key: %r\n" % (key,))
        return 2
    sys.stdout.write(run_dir(base, key) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
