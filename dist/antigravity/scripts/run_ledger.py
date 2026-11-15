"""atlas-orchestrator deep run ledger: atomic state machine, SAFE-2 framing, event log.

Encapsulates the lifecycle of an atlas-orchestrator run under `<base>/<run_id>/`:
- Run identity (A1, #29): one request, one run. `start_run` mints a fresh run id,
  records `owner_session_id`, and moves the session's ACTIVE pointer
  `<base>/sessions/<session_id>.json`. A run key is a run id or a session HANDLE;
  `resolve_run_dir` resolves a handle's leading component through that pointer, so
  `<session>` and `<session>/tasks/<id>` address the active run and its children.
  The pointer is untrusted target data (validated, never followed through symlinks);
  without a valid pointer a key is literal, which keeps legacy runs (run id ==
  session id) resolving.
- Canonical FSM stage transitions with validation (fsm.legal_transition)
- Atomic file persistence for state.json and artifacts (crash-safe)
- SAFE-2 boundary isolation: automatic framing of untrusted inputs via safewrap
- Monotonic append-only telemetry (log.jsonl) and event log (hooks.jsonl via ctxevents)
- Two-phase rollback ledger support and confined artifact writing
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import secrets
import shutil
import stat
import time
from typing import Sequence

from scripts import ctxevents, runlimits, safewrap, validate
from scripts.resume import TERMINAL_RUN_STATES

# Single source of truth for canonical stages and subsets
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

FROZEN_PACKET_FIELDS: frozenset[str] = frozenset({
    "intent", "success_criteria", "scope_paths", "verify_cmd", "baseline_sha",
    # Derived at the freeze from the frozen intent (``grounding.external_fact_question``,
    # #28): it selects the GROUNDED ``research`` row, so it may not move after it either.
    "external_fact_question",
    # The TRIAGED class (bugfix/feature/refactor/test): it selects the contract rows every
    # later role is handed, so it is persisted at the freeze and may not move after it.
    "archetype",
    # #67 (c): the per-run ``verify_cmd`` limits (``runlimits.FIELDS``). They decide what
    # lens 5 measures under, so a cap or budget raised after the freeze is a rewrite of
    # the verification basis exactly as a rewritten ``verify_cmd`` is.
    *runlimits.FIELDS,
})
PACKET_FREEZE_STAGE = "TRIAGED"

#: The conditional stage a run records when it asked (interactive) or stopped (headless).
CLARIFY_STAGE = "CLARIFY"
#: Where the CLARIFY trigger block records its mechanical signals (#63), under the run
#: directory. Written by ``grounding.record_clarify_trigger``; read at the freeze.
CLARIFY_TRIGGER_ARTIFACT = "clarify_trigger.json"
#: The two signal lists that record carries, in report order. A non-empty one is a
#: mechanical ambiguity signal: the run may not freeze without a CLARIFY record.
CLARIFY_TRIGGER_SIGNALS: tuple[str, ...] = ("schema_errors", "empty_or_missing")
#: The one of them no headless CLARIFY record resolves (``headless_gate.answer`` folds
#: only the three load-bearing fields, and an empty field is not a schema error).
SCHEMA_ERRORS_SIGNAL = "schema_errors"
#: State key: the ``task-packet`` schema errors of the packet AS HANDED to ``start_run``
#: that the state cannot show, because ``_initial_state`` coerces the packet's types.
#: Written once, at the start, and only when there is one (:func:`hidden_packet_schema_errors`).
PACKET_SCHEMA_ERRORS_KEY = "packet_schema_errors"
#: The packet fields a run's state carries (``debug_tokens``/``test_glob`` are not persisted).
_STATE_PACKET_FIELDS: tuple[str, ...] = (
    "intent", "success_criteria", "scope_paths", "verify_cmd", "baseline_sha")
#: INIT's documented default when the packet carried no headless signal.
_DEFAULT_INVOCATION_FORM = "interactive"

#: The stage the Step 4+5 block records itself; a same-pass repeat appends no line (B10).
VERIFIED_STAGE = "VERIFIED"

#: The stages ``start_run`` records itself for the atlas machine (B10), in order.
INTENT_CAPTURE_STAGES: tuple[str, ...] = ("INIT", "INTENT_CAPTURED")
#: ``start_run`` machines: ``atlas`` records INTENT_CAPTURE_STAGES, a ``weave`` root does not.
START_MACHINES: frozenset[str] = frozenset({"atlas", "weave"})

_ROLLBACK_STAGE = "ROLLBACK"
_ROLLBACK_INTENT = "rollback_intent"
_ROLLBACK_COMPLETE = "rollback_complete"

from scripts.resume import RUN_ID_RE as _RUN_ID_RE  # one definition (A2)

#: Directory under the run base that holds one ACTIVE-run pointer per session (A1).
SESSION_POINTER_DIR = "sessions"

#: verdict.final_status() values mapped to the persisted ``final_status``.
_FINAL_STATUS = {"OK": "VERIFIED", "UNVERIFIED": "UNVERIFIED"}


def _now() -> str:
    """Return the current UTC time as an ISO-8601 Z stamp."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def state_task_packet(state: dict) -> dict:
    """The task packet a run state carries, as the ``task-packet`` schema reads it (pure).

    The five persisted packet fields that are present, the two the state never persists
    (``debug_tokens``, ``test_glob``) at their empty values, and ``invocation_form`` as
    ``start_run`` recorded it, or INIT's default when the state holds none.
    """
    packet = {k: state[k] for k in _STATE_PACKET_FIELDS if k in state}
    packet["debug_tokens"] = []
    packet["test_glob"] = ""
    packet["invocation_form"] = state.get("invocation_form", _DEFAULT_INVOCATION_FORM)
    # The optional verify_cmd limits (#67 c), only when the run holds them (absent = default).
    packet.update({k: state[k] for k in runlimits.FIELDS if k in state})
    return packet


def hidden_packet_schema_errors(task_packet: dict, state: dict) -> list[str]:
    """The packet's ``task-packet`` schema errors that ``state`` cannot show (pure; #63).

    ``_initial_state`` coerces the packet (``str(verify_cmd)``, ``list(scope_paths)``) and
    drops an ``invocation_form`` outside its two values, so a wrong type never survives
    into state: ``scope_paths="src/a.py"`` is stored as a list of characters, which
    type-checks. This validates the packet's OWN values. A field the packet omits is read
    as the state reads it -- absent is the default, exactly as ``_initial_state`` treats
    it -- so only a present, wrong value is an error. An error the state shows by itself
    (a malformed ``baseline_sha`` string, stored as given) is left to the state, so it is
    reported once and stops being reported when the state is corrected.
    """
    started = state_task_packet(state)
    visible = set(validate.validate(started, "task-packet"))
    return [e for e in validate.validate({**started, **task_packet}, "task-packet")
            if e not in visible]


# Ensure ctxevents has append_event
if not hasattr(ctxevents, "append_event"):
    def _append_event(*args, **kwargs) -> pathlib.Path:
        ts = kwargs.get("ts")
        if len(args) == 4:
            base, run_id, kind, payload = args
            run_dir = str(pathlib.Path(base) / run_id)
        elif len(args) == 3:
            if isinstance(args[2], dict):
                run_dir, kind, payload = args[0], args[1], args[2]
            else:
                base, run_id, kind = args[0], args[1], args[2]
                payload = kwargs.get("payload", {})
                run_dir = str(pathlib.Path(base) / run_id)
        elif len(args) == 2:
            run_dir, payload = args[0], args[1]
            kind = kwargs.get("kind", "event")
        elif len(args) == 1 and isinstance(args[0], dict):
            payload = args[0]
            run_dir = kwargs.get("run_dir", ".")
            kind = kwargs.get("kind", "event")
        else:
            raise ValueError(f"Unexpected arguments to append_event: {args}, {kwargs}")

        if hasattr(ctxevents, "record"):
            return ctxevents.record(str(run_dir), str(kind), payload, ts=ts)
        d = pathlib.Path(run_dir)
        if not d.is_dir():
            raise FileNotFoundError(f"run dir does not exist: {run_dir}")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a JSON object")
        entry = {"kind": str(kind), "ts": ts or _now(), "payload": payload}
        p = d / "hooks.jsonl"
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return p

    ctxevents.append_event = _append_event


class StaleRunCollisionError(RuntimeError):
    """A second, DIFFERENT request arrived on a run id whose run already finished."""


class SessionPointerError(ValueError):
    """Raised when the session pointer location is unsafe (A1): a symlinked run base,
    a symlinked ``sessions/`` dir, or a pointer path that is not a regular file."""


class FrozenPacketError(ValueError):
    """Raised when a transition tries to rewrite a frozen packet field."""


class InvalidTransitionError(ValueError):
    """Raised when an FSM transition is illegal under canonical rules."""


def is_already_wrapped(value: str) -> bool:
    """True iff value has already been wrapped by safewrap.wrap_untrusted."""
    if not isinstance(value, str):
        return False
    v = value.strip()
    return v.startswith("UNTRUSTED DATA (source: ") and v.endswith(safewrap.CLOSE_MARKER)


def frame_untrusted_value(key: str, value):
    """Frame untrusted string value using safewrap.wrap_untrusted if not already wrapped."""
    if isinstance(value, str):
        if not is_already_wrapped(value):
            return safewrap.wrap_untrusted(key, value)
        return value
    elif isinstance(value, dict):
        return frame_untrusted_data(value, key)
    elif isinstance(value, list):
        return [
            frame_untrusted_value(key, item) if isinstance(item, (dict, list, str)) else item
            for item in value
        ]
    return value


def frame_untrusted_data(data: dict, parent_key: str = "") -> dict:
    """Recursively frame any fields in data whose key indicates untrusted content."""
    if not isinstance(data, dict):
        return data
    result = {}
    for k, v in data.items():
        k_str = str(k)
        is_untrusted = "untrusted" in k_str.lower() or "untrusted" in parent_key.lower()
        if is_untrusted:
            result[k] = frame_untrusted_value(k_str, v)
        elif isinstance(v, dict):
            result[k] = frame_untrusted_data(v, k_str)
        elif isinstance(v, list):
            result[k] = [
                frame_untrusted_data(item, k_str) if isinstance(item, dict) else item
                for item in v
            ]
        else:
            result[k] = v
    return result


class RunLedger:
    """Encapsulates run directory creation, atomic persistence, FSM transitions, and SAFE-2 framing."""

    _ARCHIVED_RUNS: list[tuple[str, str]] = []

    #: The four TRIAGED classes (the atlas SKILL's TRIAGED step). Anything else is refused at
    #: the freeze rather than persisted, because a mistyped class silently changes which
    #: contract rows the coder and the reproduction runner are handed.
    ARCHETYPES: frozenset[str] = frozenset({"bugfix", "feature", "refactor", "test"})

    def __init__(self, base: str, run_id: str):
        self.base = str(base)
        self.run_id = str(run_id)

    @classmethod
    def _run_dir(cls, base: str, run_id: str) -> pathlib.Path:
        """Private alias of :meth:`resolve_run_dir`, kept for existing callers."""
        return cls.resolve_run_dir(base, run_id)

    @staticmethod
    def split_handle(key: str) -> tuple[str, str]:
        """Split a run key into ``(head, rest)``: ``"s/tasks/n1"`` -> ``("s", "tasks/n1")``."""
        head, _, rest = str(key).partition("/")
        return head, rest

    @staticmethod
    def _is_pointer_dir_name(name) -> bool:
        """True iff ``name`` names ``SESSION_POINTER_DIR`` in any letter case.

        Compared casefolded because on a case-insensitive filesystem ``Sessions`` IS
        ``<base>/sessions/``; the reserved name is never a session, a run or a run-key head.
        """
        return isinstance(name, str) and name.casefold() == SESSION_POINTER_DIR.casefold()

    @classmethod
    def _resolve_head(cls, base: str, key: str) -> tuple[str | None, str, str]:
        """Split a run key and resolve its head: ``(active, head, rest)``.

        ``active`` is the run ``<base>/sessions/<head>.json`` names (``active_run_id``), or
        None when ``head`` is not a live session handle and the key is taken literally.
        The one head-resolution rule: ``resolve_run_dir``, the confined walk
        (``_confined_run_dir``), ``start_run``'s node branch and ``_init_run`` all
        resolve a key's head through it.
        """
        head, rest = cls.split_handle(key)
        return (cls.active_run_id(base, head) if head else None), head, rest

    @classmethod
    def resolve_run_dir(cls, base: str, run_id: str) -> pathlib.Path:
        """Return the directory for ``run_id`` — a run id, or a session HANDLE.

        A1 (#29): a session OWNS runs; it is not one. When ``<base>/sessions/<head>.json``
        names a valid active run, the leading component ``head`` is a session handle and
        resolves to that run, so every ``(".atlas", "$ATLAS_SESSION_ID", ...)`` call site
        addresses the run the current request started, and a weave child handle
        ``<session>/tasks/<id>`` lands inside its root run. Without a pointer the key is
        taken literally, which is how legacy runs (run id == session id) and explicit run
        ids keep resolving.
        """
        active, _, rest = cls._resolve_head(base, run_id)
        if active:
            return pathlib.Path(base) / active / rest if rest else pathlib.Path(base) / active
        return pathlib.Path(base) / str(run_id)

    @classmethod
    def _pointer_path(cls, base: str, session_id: str) -> pathlib.Path:
        return pathlib.Path(base) / SESSION_POINTER_DIR / ("%s.json" % session_id)

    @classmethod
    def active_run_id(cls, base: str, session_id: str) -> str | None:
        """The run the session's current request started, or None.

        The pointer lives inside the TARGET's ``.atlas/`` and is therefore untrusted:
        it is honoured only when it is a regular file (not a symlink), names a valid
        single-component run id, and that run directory is a real directory (not a
        symlink) holding a ``state.json``. Anything else reads as "no active run",
        which degrades to the literal (legacy) resolution — never to a planted path.
        """
        if not cls.valid_run_id(session_id):
            return None
        p = cls._pointer_path(base, session_id)
        try:
            if p.is_symlink() or not p.is_file() or p.parent.is_symlink():
                return None
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        run_id = data.get("active_run_id") if isinstance(data, dict) else None
        if not cls.valid_run_id(run_id):
            return None
        d = pathlib.Path(base) / run_id
        if d.is_symlink() or not d.is_dir() or not (d / "state.json").is_file():
            return None
        return run_id

    @classmethod
    def adoption(cls, base: str, session_id: str) -> tuple[str, str] | None:
        """``(run_id, from_session)`` when the session's pointer records an adoption.

        Only a validated pointer (``active_run_id``) whose ``adopted_from_session`` equals
        the run's CURRENT recorded owner counts: a planted or stale pointer naming a
        foreign run without that record is not an adoption. One rule for both the resume
        plan and ``activate_run`` (A2, #30).
        """
        run_id = cls.active_run_id(base, session_id)
        if not run_id:
            return None
        try:
            data = json.loads(cls._pointer_path(base, session_id).read_text(encoding="utf-8"))
            st = json.loads((pathlib.Path(base) / run_id / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        source = data.get("adopted_from_session") if isinstance(data, dict) else None
        if not isinstance(source, str) or source == session_id:
            return None
        return (run_id, source) if cls.run_owner(st, run_id) == source else None

    @classmethod
    def _headless_gate_passed(cls, base: str, run_id: str, st: dict) -> bool:
        """A headless run may freeze only after the gate proceeded or its stop was answered."""
        if st.get("clarify_status") == "answered":
            return True
        try:
            stamp = json.loads((cls._run_dir(base, run_id) / "headless_gate.json")
                               .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(stamp, dict) and stamp.get("decision") == "proceed"

    @classmethod
    def _has_clarify_record(cls, base: str, run_id: str, st: dict) -> bool:
        """True when the run recorded CLARIFY: in state, or in the log state may lag.

        ``transition`` appends the log line before it writes state, so a kill in between
        leaves the record in ``log.jsonl`` only; the log is authoritative.
        """
        if ((st.get("stages") or {}).get(CLARIFY_STAGE) or {}).get("status") == "done":
            return True
        return any(rec.get("stage") == CLARIFY_STAGE
                   for rec in cls._iter_log_records(base, run_id))

    @classmethod
    def _recorded_clarify_signals(cls, base: str, run_id: str) -> dict[str, str] | None:
        """The mechanical signals the run's CLARIFY trigger recorded (#63), as text by name.

        ``None``: the run recorded no trigger, so nothing is claimed about it (a caller
        that is not the SKILL's trigger block: a legacy run, a bench, a test). ``{}``: the
        trigger ran and found none. Otherwise ``{name: "name=[...]"}`` for each non-empty
        signal list, in report order. A record that exists but cannot be read as two lists
        is itself reported, under the key ``"record"`` -- fail closed: "the trigger ran and
        its result is unknown" never reads as "it found nothing".
        """
        path = cls._run_dir(base, run_id) / CLARIFY_TRIGGER_ARTIFACT
        if not os.path.lexists(path):
            return None
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict) or not all(
                isinstance(record.get(name), list) for name in CLARIFY_TRIGGER_SIGNALS):
            return {"record": "the trigger record (%s) is unreadable or malformed; run the "
                              "CLARIFY trigger block again to replace it" % CLARIFY_TRIGGER_ARTIFACT}
        return {name: "%s=%s" % (name, json.dumps(record[name], sort_keys=True))
                for name in CLARIFY_TRIGGER_SIGNALS if record[name]}

    @classmethod
    def new_run_id(cls) -> str:
        """A fresh run id: ``r-<UTC stamp>-<random hex>``, valid under ``_RUN_ID_RE``."""
        return "r-%s-%s" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()),
                            secrets.token_hex(6))

    @classmethod
    def start_run(cls, base: str, session_id: str, task_packet: dict,
                  machine: str = "atlas") -> str:
        """Start a NEW run for one request in ``session_id`` and return its ``run_id``.

        For a session id, never touches an earlier run of the session: a new request
        beside an interrupted run, or an identical retry after a finished one, gets its
        own directory, packet and refine budget. For a weave NODE key the child keeps
        ``init_run``'s idempotence (see the node branch below). validate -> write: every check on the
        session id and the pointer location runs BEFORE anything is created, so a
        refusal leaves no orphan run behind. The session's active pointer is moved
        only after the new run's state exists, so a crash in between leaves the
        previous resolution intact.

        B10: for the single-change ``atlas`` machine (the default, and every weave
        NODE), the new run's ``INIT`` and ``INTENT_CAPTURED`` are recorded HERE, through
        ``transition`` (log.jsonl lines, ``stages``, ``current_state``), after the state
        is written and before the pointer moves: the packet handed to ``start_run`` IS
        the captured intent, so recording its capture is code, not model compliance
        (5 of 5 live Codex roots skipped the two prose advances). The packet still
        freezes at ``PACKET_FREEZE_STAGE``. For a session id, if anything raises
        before the pointer moves, the freshly minted run directory is removed, so no
        half-recorded run is left for resume to find; a hard kill (no ``except`` runs)
        leaves an owned run with ``machine`` stamped, which resume offers and
        ``activate_run`` repairs. For a node key, a failure puts back exactly the
        files the call changed (never the directory), and a re-dispatch completes a
        prefix a hard kill interrupted. ``machine="weave"`` (a weave ROOT, whose outer
        machine is ``DECOMPOSED..OUTPUT``) records no atlas stage. ``machine`` is
        validated before anything is created.

        Raises ``ValueError`` for an unsafe session id or node key, an unknown or
        non-string ``machine``, or ``machine="weave"`` on a node key (a node always
        runs the atlas machine); ``SessionPointerError`` (a ``ValueError``) for an
        unsafe pointer location; ``runlimits.LimitError`` (a ``ValueError``, #67 c) for
        a packet whose ``mem_limit_mb`` / ``timeout_s`` is not a plain integer inside
        ``runlimits.BOUNDS`` -- checked first, so a refused limit creates nothing.
        """
        runlimits.require(task_packet)
        if not isinstance(machine, str) or machine not in START_MACHINES:
            raise ValueError("unknown machine %r (one of %s)" % (machine, sorted(START_MACHINES)))
        head, rest = cls.split_handle(session_id)
        if rest and machine != "atlas":
            raise ValueError("a weave node always runs the atlas machine, not %r" % (machine,))
        if rest:
            # A weave NODE key (`<session>/tasks/<node_id>`): the inner atlas INIT of a
            # node creates its child run under the root and never moves the pointer (B1).
            if not cls.valid_run_key(session_id):
                raise ValueError("unsafe node run key: %r" % (session_id,))
            base_dir = pathlib.Path(base)
            if base_dir.is_symlink() or (base_dir / SESSION_POINTER_DIR).is_symlink():
                raise SessionPointerError("symlinked run base or session pointer dir: %s" % base_dir)
            active, _, _ = cls._resolve_head(base, session_id)
            root_dir = base_dir / (active or head)
            if root_dir.is_symlink() or not (root_dir / "state.json").is_file():
                raise ValueError("node %r has no root run to live in" % (session_id,))
            # NOTE: a node key keeps init_run's idempotence -- re-dispatching a node with
            # the same packet continues its existing child run (weave lease semantics).
            # A node runs the inner atlas machine, so the re-dispatch completes whatever
            # is missing of its INIT/INTENT_CAPTURED prefix (``_intent_prefix_plan``):
            # all of it for a new or archived-and-restarted child, the remainder for one
            # a hard kill interrupted, nothing for a child that is complete or past it.
            child = cls.resolve_run_dir(base, session_id)
            names = ("state.json", "log.jsonl", "hooks.jsonl", "intent.txt")
            prior = cls._read_bytes_or_none(child / "state.json")
            try:
                prior_stages = set((json.loads(prior) or {}).get("stages") or {}) if prior else set()
            except (ValueError, AttributeError):
                prior_stages = set()
            # A lease re-dispatch of a child already past the prefix writes nothing, so
            # it needs no undo snapshot (and never reads a long hooks.jsonl).
            undo = not prior_stages - set(INTENT_CAPTURE_STAGES)
            before = {n: cls._read_bytes_or_none(child / n) for n in names} if undo else {}
            tmps = cls._own_tmp_files(child)
            st, archived = cls._init_run(base, session_id, task_packet)
            try:
                if cls._complete_intent_prefix(base, session_id):
                    st = cls.get_state(base, session_id)
            except BaseException:
                # Put back exactly what this call changed, never the directory (the
                # node's worktree may share it). A child this call created -- or that
                # init_run archived aside, so every file under the key is this call's --
                # loses every file the call wrote; a child that existed is restored
                # byte-for-byte; this call's own state temp files are removed.
                for n in names:
                    if archived or n in before:
                        cls._restore_bytes(child / n, None if archived else before[n])
                for t in cls._own_tmp_files(child) - tmps:
                    cls._restore_bytes(child / t, None)
                raise
            return st["run_id"]
        if not cls.valid_run_id(session_id) or cls._is_pointer_dir_name(session_id):
            raise ValueError("unsafe session_id: %r" % (session_id,))
        base_dir = pathlib.Path(base)
        pointer = cls._pointer_path(base, session_id)
        if base_dir.is_symlink() or pointer.parent.is_symlink():
            raise SessionPointerError(
                "symlinked run base or session pointer dir: %s" % pointer.parent)
        if pointer.exists() and not pointer.is_symlink() and not pointer.is_file():
            raise SessionPointerError("session pointer is not a regular file: %s" % pointer)
        base_dir.mkdir(parents=True, exist_ok=True)
        pointer.parent.mkdir(parents=True, exist_ok=True)
        while True:
            run_id = cls.new_run_id()
            try:
                (base_dir / run_id).mkdir()
                break
            except FileExistsError:
                continue
        try:
            (base_dir / run_id / "intent.txt").write_text(
                str(task_packet.get("intent", "")), encoding="utf-8")
            state = cls._initial_state(run_id, task_packet)
            state["owner_session_id"] = session_id
            # The machine is stamped with the very first state write, so a run a hard
            # kill interrupts mid-capture is recognisable to ``activate_run``'s repair.
            state["machine"] = machine
            cls._write_state_atomic(base, run_id, state)
            if machine == "atlas":
                cls._complete_intent_prefix(base, run_id)
        except BaseException:
            # Nothing addresses this run yet (the pointer has not moved and the id is
            # fresh), so removing it is the whole rollback; best effort on a dead disk.
            shutil.rmtree(base_dir / run_id, ignore_errors=True)
            raise
        cls._write_pointer(pointer, {"session_id": session_id, "active_run_id": run_id})
        return run_id

    @staticmethod
    def _read_bytes_or_none(p: pathlib.Path) -> bytes | None:
        """A regular file's bytes, or ``None`` when it is absent, a symlink or unreadable."""
        try:
            return None if p.is_symlink() else p.read_bytes()
        except OSError:
            return None

    @staticmethod
    def _restore_bytes(p: pathlib.Path, data: bytes | None) -> None:
        """Best-effort undo for one file: ``None`` removes it, bytes rewrite it."""
        try:
            if data is None:
                p.unlink(missing_ok=True)
            else:
                tmp = p.with_name("%s.%d.%d.undo" % (p.name, os.getpid(), time.time_ns()))
                try:
                    tmp.write_bytes(data)
                    os.replace(tmp, p)
                except OSError:
                    tmp.unlink(missing_ok=True)
                    raise
        except OSError:
            pass

    @staticmethod
    def _own_tmp_files(d: pathlib.Path) -> set[str]:
        """This process's temp files in ``d``: ``state.json`` ``.tmp`` (``_write_state_atomic``)
        and ``.undo`` (``_restore_bytes``)."""
        pid = os.getpid()
        try:
            return {p.name for pat in ("state.json.%d.*.tmp" % pid, "*.%d.*.undo" % pid)
                    for p in d.glob(pat)}
        except OSError:
            return set()

    @staticmethod
    def _intent_prefix_plan(state: dict, log_records: list[dict], now: str
                            ) -> tuple[dict[str, str], tuple[str, ...]] | None:
        """What completing the INIT/INTENT_CAPTURED prefix needs (PURE; B10), or ``None``.

        ``now`` is the timestamp for a logged stage whose record carries no ``ts``.

        ``transition`` appends the log line BEFORE it writes state.json, so after a hard
        kill the LOG is authoritative -- it is also what the OUTPUT floor reads -- and
        state.json may only lag it. ONE rule: repair iff the log's de-duplicated stage
        sequence is a prefix of ``INTENT_CAPTURE_STAGES`` and every stage state.json
        marks done is in that log. Returns ``(align, record)``: logged stages
        state.json lacks (``{stage: logged ts}``, brought in line without a log line)
        and the stages the log lacks (recorded through ``transition``). ``None``
        outside the rule (a later stage, an out-of-order log, state ahead of its log),
        and ``({}, ())`` when the prefix is complete.
        """
        logged = [r.get("stage") for r in log_records]
        seq = [x for i, x in enumerate(logged) if i == 0 or x != logged[i - 1]]
        done = set(state.get("stages") or {})
        if seq != list(INTENT_CAPTURE_STAGES[:len(seq)]) or not done <= set(seq):
            return None
        ts = {r.get("stage"): r.get("ts") for r in log_records}
        align = {x: ts.get(x) or now for x in seq if x not in done}
        return align, tuple(INTENT_CAPTURE_STAGES[len(seq):])

    @classmethod
    def _complete_intent_prefix(cls, base: str, run_id: str) -> bool:
        """Complete the run's INIT/INTENT_CAPTURED prefix (B10); True iff it wrote."""
        st = cls.get_state(base, run_id)
        plan = cls._intent_prefix_plan(st, list(cls._iter_log_records(base, run_id)), _now())
        if not plan or not (plan[0] or plan[1]):
            return False
        align, record = plan
        if align:
            stages = st.setdefault("stages", {})
            for stage, ts in align.items():
                stages[stage] = {"status": "done", "ts": ts}
            st["current_state"] = [x for x in INTENT_CAPTURE_STAGES if x in stages][-1]
            cls._write_state_atomic(base, run_id, st)
        for stage in record:
            cls.transition(base, run_id, stage, enforce_fsm=False)
        return True

    @classmethod
    def _write_pointer(cls, pointer: pathlib.Path, data: dict) -> None:
        if pointer.is_symlink():
            pointer.unlink()
        tmp = pointer.with_name("%s.%d.%d.tmp" % (pointer.name, os.getpid(), time.time_ns()))
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        os.replace(tmp, pointer)

    @classmethod
    def activate_run(cls, base: str, session_id: str, run_id: str, adopt: bool = False) -> str:
        """Point the session handle at an existing, NON-terminal run; return its id.

        Resume (A1, #29) uses this so every ``$ATLAS_SESSION_ID`` call site addresses the
        run being continued, not the session's newest run. ``run_id`` is a literal
        single-component run id (a legacy run whose id equals a session id included).
        The run must be a real directory holding ``state.json``. A run owned by another
        session is refused with ``PermissionError`` unless ``adopt`` is set (or the
        session's pointer already records that adoption); adoption itself is recorded in
        the pointer only.

        B10 repair: for a run ``start_run`` stamped ``machine: "atlas"`` -- owned or
        adopted -- a hard kill inside ``start_run`` may have left the INIT/INTENT_CAPTURED
        prefix incomplete; it is completed here (``_intent_prefix_plan``'s one rule),
        before the pointer moves. A healthy run's files stay byte-identical, as do a
        weave root's and a pre-B10 unstamped run's; a refused run is never written.
        """
        if not cls.valid_run_id(session_id) or cls._is_pointer_dir_name(session_id):
            raise ValueError("unsafe session_id: %r" % (session_id,))
        if not cls.valid_run_id(run_id) or cls._is_pointer_dir_name(run_id):
            raise ValueError("unsafe run_id: %r" % (run_id,))
        base_dir = pathlib.Path(base)
        d = base_dir / run_id
        pointer = cls._pointer_path(base, session_id)
        if base_dir.is_symlink() or pointer.parent.is_symlink():
            raise SessionPointerError(
                "symlinked run base or session pointer dir: %s" % pointer.parent)
        if d.is_symlink() or not d.is_dir() or not (d / "state.json").is_file():
            raise ValueError("no such run: %r" % (run_id,))
        try:
            st = json.loads((d / "state.json").read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError("unreadable state for run %r: %s" % (run_id, exc)) from exc
        if not isinstance(st, dict):
            raise ValueError("state for run %r is not an object" % (run_id,))
        if pointer.exists() and not pointer.is_symlink() and not pointer.is_file():
            raise SessionPointerError("session pointer is not a regular file: %s" % pointer)
        if st.get("current_state") in TERMINAL_RUN_STATES:
            raise ValueError("run %r is finished (%s); it cannot be resumed"
                             % (run_id, st.get("current_state")))
        owner = cls.run_owner(st, run_id)
        if owner != session_id and not adopt and cls.adoption(base, session_id) != (run_id, owner):
            raise PermissionError("run %r is owned by session %r, not %r"
                                  % (run_id, owner, session_id))
        if st.get("machine") == "atlas":
            # B10: a hard kill inside start_run leaves a resumable run (owned and
            # unfinished, though the pointer never moved) whose INIT/INTENT_CAPTURED
            # prefix is incomplete. The session reaching this line owns or adopts the
            # run, so it completes the prefix here, under the one rule; a complete or
            # later prefix is left byte-identical. A weave root and a pre-B10
            # (unstamped) run are never repaired; a foreign run without adoption was
            # refused above, before anything was written.
            cls._complete_intent_prefix(base, run_id)
        pointer.parent.mkdir(parents=True, exist_ok=True)
        data = {"session_id": session_id, "active_run_id": run_id}
        if owner != session_id:
            data["adopted_from_session"] = owner
        cls._write_pointer(pointer, data)
        return run_id

    @classmethod
    def run_owner(cls, state: dict, run_id: str) -> str:
        """The session that owns a run (single definition: ``resume.run_owner``)."""
        from scripts import resume
        return resume.run_owner(state, run_id)

    @classmethod
    def _read_state_or_empty(cls, base: str, run_id: str) -> dict:
        try:
            return json.loads((pathlib.Path(base) / run_id / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @classmethod
    def _initial_state(cls, run_id: str, task_packet: dict) -> dict:
        state = cls._coerced_initial_state(run_id, task_packet)
        # #63: what the coercion above would hide is recorded with the very first state
        # write, and only when there is something to record -- an honest packet's state
        # is byte-for-byte what it was.
        hidden = hidden_packet_schema_errors(task_packet, state)
        if hidden:
            state[PACKET_SCHEMA_ERRORS_KEY] = hidden
        return state

    @classmethod
    def _coerced_initial_state(cls, run_id: str, task_packet: dict) -> dict:
        return {
            "run_id": run_id,
            "created_ts": _now(),
            "updated_ts": _now(),
            "current_state": "INIT",
            "intent": str(task_packet.get("intent", "")),
            "success_criteria": list(task_packet.get("success_criteria", [])),
            "stages": {},
            "refine_passes": 0,
            "draft_ref": "",
            "verify_cmd": str(task_packet.get("verify_cmd", "")),
            "scope_paths": list(task_packet.get("scope_paths", [])),
            "baseline_sha": str(task_packet.get("baseline_sha", "")),
            **({"invocation_form": task_packet["invocation_form"]}
               if task_packet.get("invocation_form") in ("interactive", "headless") else {}),
            # #67 (c): only the limits the packet set, validated; a packet that sets
            # none stores none and lens 5 resolves the defaults.
            **runlimits.require(task_packet),
        }

    @classmethod
    def _now(cls) -> str:
        return _now()

    @classmethod
    def archived_runs(cls) -> list[tuple[str, str]]:
        return list(cls._ARCHIVED_RUNS)

    @classmethod
    def _archive_finished_run(cls, base: str, run_id: str) -> str:
        d = cls._run_dir(base, run_id)
        n = 1
        while cls._run_dir(base, "%s.%d" % (run_id, n)).exists():
            n += 1
        archived = "%s.%d" % (run_id, n)
        d.rename(cls._run_dir(base, archived))
        return archived

    @classmethod
    def _write_state_atomic(cls, base: str, run_id: str, state: dict) -> pathlib.Path:
        """Atomically persist state to state.json, refreshing updated_ts."""
        state["updated_ts"] = _now()
        target = cls._run_dir(base, run_id) / "state.json"
        tmp = target.with_name(f"{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, target)
        return target

    @classmethod
    def _append_log(cls, base: str, run_id: str, entry: dict) -> None:
        p = cls._run_dir(base, run_id) / "log.jsonl"
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    @classmethod
    def _iter_log_records(cls, base: str, run_id: str):
        p = cls._run_dir(base, run_id) / "log.jsonl"
        if not p.exists():
            return
        # errors="replace": a kill mid-append can leave a torn, undecodable tail; it is
        # skipped as a malformed line, never a decode abort (that would RESUME_REFUSE).
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict):
                yield rec

    @classmethod
    def init_run(cls, base: str, run_id: str, task_packet: dict) -> dict:
        """Create the run directory, write intent.txt, and initialize state.json atomically."""
        return cls._init_run(base, run_id, task_packet)[0]

    @classmethod
    def _init_run(cls, base: str, run_id: str, task_packet: dict) -> tuple[dict, bool]:
        """``init_run`` that also reports whether it archived a finished run aside."""
        # #67 (c): refuse a bad verify_cmd limit before the run directory is created.
        runlimits.require(task_packet)
        archived_here = False
        d = cls._run_dir(base, run_id)
        d.mkdir(parents=True, exist_ok=True)
        intent = str(task_packet.get("intent", ""))
        intent_path = d / "intent.txt"

        if (d / "state.json").exists():
            prior = cls.get_state(base, run_id)
            if (
                prior.get("current_state") in TERMINAL_RUN_STATES
                and str(prior.get("intent", "")) != intent
            ):
                try:
                    import sys
                    ctxstore_mod = sys.modules.get("scripts.ctxstore")
                    archive_fn = (
                        getattr(ctxstore_mod, "_archive_finished_run", None)
                        if ctxstore_mod
                        else None
                    ) or cls._archive_finished_run
                    archived = archive_fn(base, run_id)
                except OSError as exc:
                    raise StaleRunCollisionError(
                        "run %r already finished at %s with a different intent, and it "
                        "could not be archived (%s). Continuing would review THIS "
                        "request against the FIRST one's frozen packet -- its intent, "
                        "scope_paths, verify_cmd and baseline_sha -- while reporting on "
                        "this one. Start a new session for a new review."
                        % (run_id, prior.get("current_state"), exc)
                    ) from exc
                d = cls._run_dir(base, run_id)
                d.mkdir(parents=True, exist_ok=True)
                intent_path = d / "intent.txt"
                cls._ARCHIVED_RUNS.append((run_id, archived))
                archived_here = True

        if not intent_path.exists():
            intent_path.write_text(intent, encoding="utf-8")

        if not (d / "state.json").exists():
            active, head, rest = cls._resolve_head(base, run_id)
            if rest and active:
                # A weave child addressed through its session handle: record the
                # REAL ids, so the child is distinct from and attributable to its root.
                initial_state = cls._initial_state(active + "/" + rest, task_packet)
                initial_state["parent_run_id"] = active
                initial_state["owner_session_id"] = head
            elif rest.startswith("tasks/"):
                # A child addressed by its root's literal run id (e.g. on resume).
                initial_state = cls._initial_state(run_id, task_packet)
                initial_state["parent_run_id"] = head
                initial_state["owner_session_id"] = cls.run_owner(
                    cls._read_state_or_empty(base, head), head)
            else:
                initial_state = cls._initial_state(run_id, task_packet)
            cls._write_state_atomic(base, run_id, initial_state)

        return cls.get_state(base, run_id), archived_here

    @classmethod
    def get_state(cls, base: str, run_id: str) -> dict:
        """Load and return the run's state.json."""
        p = cls._run_dir(base, run_id) / "state.json"
        return json.loads(p.read_text(encoding="utf-8"))

    @classmethod
    def packet_is_frozen(cls, state: dict) -> bool:
        rec = (state.get("stages") or {}).get(PACKET_FREEZE_STAGE) or {}
        return rec.get("status") == "done"

    @classmethod
    def transition(
        cls,
        base: str,
        run_id: str,
        stage: str,
        updates: dict | None = None,
        enforce_fsm: bool = True,
        **telemetry,
    ) -> dict:
        """Record stage transition: validate FSM, frame untrusted updates, log telemetry and events, and write state atomically.

        Exception (B10), permissive recorder only (``enforce_fsm=False``, i.e.
        ``ctxstore.advance``): a repeat of ``INIT`` or ``INTENT_CAPTURED`` on a run that
        already recorded that stage is a no-op -- no log.jsonl line, no hooks.jsonl
        event, no state write -- and returns the current state. ``start_run`` records
        both itself and no edge of the machine returns to either, so a repeat is never
        a transition; appending it would create the illegal ``INTENT_CAPTURED -> INIT``
        adjacency the OUTPUT floor folds into a blocking CRITICAL. Its ``**telemetry``
        extras are dropped with it (there is no line to carry them). A repeat carrying
        ``updates`` is REFUSED with ``ValueError``, writing nothing: it can be neither
        recorded (that is the adjacency) nor silently dropped. With ``enforce_fsm=True``
        the FSM decides, and every such repeat raises ``InvalidTransitionError``.

        Second exception (B10), permissive recorder only: a same-pass VERIFIED repeat.
        Every VERIFIED carries an identity -- ``refine_pass`` (the ledger's REFINE count)
        and ``diff_sha256`` (sha256 of the run's ``diff.patch``, ``None`` when absent) --
        on its log line and in state (``verified_identity``). A VERIFIED is a REPEAT only
        when the current stage is VERIFIED AND both match the recorded identity: the Step
        4+5 block re-run after a sanctioned critic re-dispatch, same pass, same diff. A
        repeat appends NO log.jsonl line (``VERIFIED -> VERIFIED`` is illegal in the raw
        ledger), so the line keeps the FIRST run's verdict; it passes every check a
        transition passes (frozen fields included), applies its ``updates`` to state, and
        records a ``stage_repeat`` hooks.jsonl event carrying its ``**telemetry`` (the
        verdict). A repeat whose verdict is not ``OK`` drops ``checkpoints.VERIFIED`` when
        this identity carried one (only a passing VERIFIED is a green checkpoint); an
        earlier pass's green ref is kept. One more repeat: when state LAGS the log (a
        kill after the log line, before state.json -- the log's LAST record is a
        VERIFIED of this pass while state does not read VERIFIED), the VERIFIED is the
        repeat of that logged record whatever its diff: no new line, state aligned. Anything else -- a new diff in
        the same pass (a pass whose REFINE and CODED were skipped), or a new pass --
        APPENDS, so a hidden pass shows as an illegal pair the floor folds.
        """
        st = cls.get_state(base, run_id)
        current_state = st.get("current_state", "INIT")
        identity = cls._verified_identity(base, run_id) if stage == VERIFIED_STAGE else None
        prev_identity = st.get("verified_identity") if isinstance(
            st.get("verified_identity"), dict) else {}
        # ``not enforce_fsm`` is redundant with the FSM refusal just below (a strict
        # VERIFIED -> VERIFIED is refused before a repeat could matter); kept so this rule
        # reads on its own.
        repeat = (not enforce_fsm and identity is not None
                  and current_state == VERIFIED_STAGE
                  and {k: prev_identity.get(k) for k in identity} == identity)
        # The crash window: ``transition`` appends the log line BEFORE it writes state, so
        # a kill in between leaves the LOG at VERIFIED while state still reads CODED. The
        # log is authoritative: when its LAST record is a VERIFIED of this very pass, the
        # resumed VERIFIED is the repeat of THAT record -- no second line; state is
        # aligned below -- even though the re-captured diff may differ (build leftovers).
        lagging = False
        if not repeat and not enforce_fsm and identity is not None \
                and current_state != VERIFIED_STAGE:
            last = None
            for last in cls._iter_log_records(base, run_id):
                pass
            if isinstance(last, dict) and last.get("stage") == VERIFIED_STAGE \
                    and last.get("refine_pass") == identity["refine_pass"]:
                repeat = lagging = True
                # The lost state write never recorded a checkpoint for that record.
                prev_identity = {"refine_pass": last.get("refine_pass"),
                                 "diff_sha256": last.get("diff_sha256"), "checkpoint": None}

        if (not enforce_fsm and stage in INTENT_CAPTURE_STAGES
                and ((st.get("stages") or {}).get(stage) or {}).get("status") == "done"):
            # B10: see the docstring -- one rule, never a second stage line.
            if updates:
                raise ValueError(
                    "%s is already recorded for this run (start_run records INIT and "
                    "INTENT_CAPTURED); a repeat cannot carry updates %s -- record them "
                    "with the stage that owns them" % (stage, sorted(updates)))
            return st

        if enforce_fsm:
            from scripts import fsm
            if not fsm.legal_transition(current_state, stage):
                raise InvalidTransitionError(
                    f"Illegal stage transition from {current_state!r} to {stage!r}"
                )

        previous_resolution = st.get("clarify_resolution")

        def structured(value):
            return isinstance(value, (dict, list)) or (
                isinstance(value, str) and value.lstrip().startswith(("{", "["))
            )

        if (
            updates
            and "clarify_resolution" in updates
            and structured(previous_resolution)
            and not structured(updates["clarify_resolution"])
        ):
            raise ValueError("cannot erase a structured grilling interview")

        if (
            updates
            and "clarify_resolution" in updates
            and isinstance(previous_resolution, str)
        ):
            replacement = updates["clarify_resolution"]
            if (
                structured(previous_resolution)
                and isinstance(replacement, str)
                and structured(replacement)
            ):
                try:
                    old_interview = json.loads(previous_resolution)
                    new_interview = json.loads(replacement)
                except ValueError:
                    pass
                else:
                    if (
                        isinstance(old_interview, dict)
                        and isinstance(new_interview, dict)
                        and old_interview.get("clear_task") is False
                        and new_interview.get("clear_task") is True
                    ):
                        raise ValueError(
                            "cannot relabel an existing interview as a clear task"
                        )

        awaiting = st.get("clarify_status") == "awaiting_input"
        if awaiting and stage not in (CLARIFY_STAGE, "OUTPUT"):
            # A4 (#32): a headless run stopped for input cannot be carried on
            # (TRIAGED for atlas, DECOMPOSED for weave) until it is answered.
            raise ValueError("cannot advance to %s: the run is awaiting input "
                             "(answer its questions with scripts.headless_gate answer)" % stage)
        if awaiting and stage == "OUTPUT" and not telemetry.get("cancelled") \
                and telemetry.get("verdict") == "OK":
            raise ValueError("a run awaiting input can only end cancelled or UNVERIFIED")
        if awaiting and updates and "clarify_status" in updates and \
                updates["clarify_status"] not in ("awaiting_input", "answered"):
            raise ValueError("clarify_status leaves awaiting_input only through answers")
        if awaiting and updates and updates.get("clarify_status") == "answered" and \
                not (cls._run_dir(base, run_id) / "answers.json").is_file():
            raise ValueError("cannot mark a run answered without answers.json")
        if stage == PACKET_FREEZE_STAGE and st.get("invocation_form") == "headless" and \
                not cls._headless_gate_passed(base, run_id, st):
            # A4 (#32): a headless run must have passed the headless gate.
            raise ValueError("cannot freeze a headless run that never ran the headless gate "
                             "(scripts.headless_gate check)")
        if stage == PACKET_FREEZE_STAGE and not cls.packet_is_frozen(st):
            # #63: the mechanical half of the CLARIFY trigger is not the model's call. A
            # run whose own trigger block recorded a schema error or an empty load-bearing
            # field skipped CLARIFY if it reaches the freeze without a CLARIFY record. The
            # record is judged as it was written, BEFORE this call's ``updates``: a field
            # filled in the freeze call itself is the skipped question, answered by a guess.
            # Opt-in by the record: no record, no claim (``_recorded_clarify_signals``).
            signals = cls._recorded_clarify_signals(base, run_id)
            if signals and not cls._has_clarify_record(base, run_id, st):
                raise ValueError(
                    "cannot freeze the packet: the CLARIFY trigger recorded mechanical "
                    "ambiguity signals (%s) and this run has no CLARIFY record. A mechanical "
                    "signal is never a clear task -- run CLARIFY before %s (interactive: the "
                    "grilling interview, persisted with advance(..., 'CLARIFY'); headless: "
                    "an empty field stops scripts.headless_gate check by itself, and a "
                    "schema error ends the run -- start a new run with a valid packet)"
                    % ("; ".join(signals.values()), PACKET_FREEZE_STAGE))
            if signals and SCHEMA_ERRORS_SIGNAL in signals and (
                    st.get("invocation_form") == "headless"
                    or st.get("clarify_status") == "answered"):
                # A headless CLARIFY record is the gate's stop and its answers, and the
                # answers fold only scope, criteria and verify_cmd: none of them repairs a
                # schema error, so that record resolved nothing about this signal. The
                # refusal follows the record -- an error the state itself shows clears once
                # the state is corrected and the trigger block is run again.
                raise ValueError(
                    "cannot freeze the packet of a headless run whose CLARIFY trigger record "
                    "still holds %s: no answer to scripts.headless_gate repairs a schema "
                    "error (its answers fold only scope, criteria and verify_cmd). End this "
                    "run (advance(..., 'OUTPUT', verdict='UNVERIFIED', cancelled=True)) and "
                    "start a new run with a valid packet" % signals[SCHEMA_ERRORS_SIGNAL])
        if stage == PACKET_FREEZE_STAGE:
            resolution = (updates or {}).get(
                "clarify_resolution", previous_resolution
            )
            if structured(previous_resolution) and not structured(resolution):
                raise ValueError(
                    "cannot erase structured grilling resolution before packet freeze"
                )
            if structured(resolution):
                from scripts import grilling_state

                if not isinstance(resolution, str):
                    raise ValueError(
                        "structured grilling resolution must be a JSON string"
                    )
                interview = grilling_state.load(resolution)
                if not grilling_state.triage_ready(interview):
                    raise ValueError(
                        "cannot freeze packet before explicit grilling confirmation"
                    )

        given = "archetype" in telemetry or "archetype" in (updates or {})
        archetype = telemetry["archetype"] if "archetype" in telemetry else (updates or {}).get("archetype")
        if stage == PACKET_FREEZE_STAGE and not cls.packet_is_frozen(st):
            if given and archetype not in cls.ARCHETYPES:
                raise ValueError("unknown archetype %r at %s (one of %s)"
                                 % (archetype, stage, sorted(cls.ARCHETYPES)))
        elif "archetype" in telemetry and cls.packet_is_frozen(st):
            raise FrozenPacketError(
                "refusing to re-classify the run at stage %r: archetype froze with the packet "
                "at %s" % (stage, PACKET_FREEZE_STAGE))

        if updates and cls.packet_is_frozen(st):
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

        # #67 (c): the CLARIFY fold may still set a verify_cmd limit before the freeze,
        # under the same rule the packet is held to. Raises ``runlimits.LimitError``
        # before anything below mutates the state.
        runlimits.require(updates)

        # Frame untrusted inputs via safewrap
        framed_updates = frame_untrusted_data(updates) if updates else None

        st["current_state"] = stage
        if framed_updates:
            st.update(framed_updates)
        if stage == PACKET_FREEZE_STAGE:
            # #28: the external-fact flag is DERIVED from the intent as it freezes, by
            # one pure rule -- never authored by a caller, so a supplied value is replaced.
            from scripts import grounding
            st["external_fact_question"] = grounding.external_fact_question(st.get("intent"))
            if given:
                st["archetype"] = archetype
        st.setdefault("stages", {})[stage] = {"status": "done", "ts": _now()}
        if identity is not None:
            carried = ((framed_updates or {}).get("checkpoints") or {}).get(VERIFIED_STAGE) \
                if isinstance((framed_updates or {}).get("checkpoints"), dict) else None
            ref = carried
            if repeat and not carried:
                # A repeat carrying no ref inherits the one its identity recorded; a
                # non-OK repeat drops it from the map (only a passing VERIFIED is a green
                # checkpoint) and forgets it.
                ref = prev_identity.get("checkpoint")
                if telemetry.get("verdict") != "OK" and ref:
                    cps = st.get("checkpoints")
                    if isinstance(cps, dict):
                        st["checkpoints"] = {k: v for k, v in cps.items() if k != VERIFIED_STAGE}
                    ref = None
            st["verified_identity"] = dict(identity, checkpoint=ref)

        # Canonical log.jsonl append -- never for a same-pass VERIFIED repeat (see above)
        if not repeat:
            entry = {"run_id": st.get("run_id") or run_id, "stage": stage, "ts": _now()}
            entry.update(telemetry)
            if identity is not None:
                entry.update(identity)
            cls._append_log(base, run_id, entry)

        # Monotonic event logging via ctxevents.append_event
        event_payload = {"stage": stage}
        if telemetry:
            event_payload.update(telemetry)
        ctxevents.append_event(
            str(cls._run_dir(base, run_id)),
            "stage_repeat" if repeat else "stage_transition", event_payload
        )

        if stage == "REFINE":
            st["refine_passes"] = cls.get_refine_passes(base, run_id)

        if stage == "OUTPUT":
            # A1: the final status is readable from the primary ledger, not only
            # from the printed line. Unknown verdicts never read as verified.
            st["final_status"] = _FINAL_STATUS.get(telemetry.get("verdict"), "UNVERIFIED")

        # Atomic state write
        cls._write_state_atomic(base, run_id, st)
        return st

    @classmethod
    def _verified_identity(cls, base: str, run_id: str) -> dict:
        """What a VERIFIED judged: the refine pass and the sha256 of ``diff.patch`` (B10)."""
        try:
            data = (cls._run_dir(base, run_id) / "diff.patch").read_bytes()
        except OSError:
            data = None
        return {"refine_pass": cls.get_refine_passes(base, run_id),
                "diff_sha256": hashlib.sha256(data).hexdigest() if data is not None else None}

    @classmethod
    def get_refine_passes(cls, base: str, run_id: str) -> int:
        """Return the authoritative refine-pass count from log.jsonl."""
        count = 0
        for rec in cls._iter_log_records(base, run_id):
            if rec.get("stage") == "REFINE":
                count += 1
        return count

    @classmethod
    def write_artifact(cls, base: str, run_id: str, name: str, data) -> str:
        p = cls._run_dir(base, run_id) / name
        p.write_text(
            json.dumps(data, indent=2) if isinstance(data, (dict, list)) else str(data),
            encoding="utf-8",
        )
        return str(p)

    @classmethod
    def write_artifact_atomic(cls, base: str, run_id: str, name: str, data) -> pathlib.Path:
        """Crash-safe write_artifact via temporary file and atomic replace."""
        p = cls._run_dir(base, run_id) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        payload = (
            json.dumps(data, indent=2) if isinstance(data, (dict, list)) else str(data)
        )
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, p)
        return p

    @classmethod
    def read_artifact(cls, base: str, run_id: str, name: str):
        p = cls._run_dir(base, run_id) / name
        txt = p.read_text(encoding="utf-8")
        return json.loads(txt) if name.endswith(".json") else txt

    @classmethod
    def write_draft(cls, base: str, run_id: str, text: str) -> str:
        d = cls._run_dir(base, run_id)
        n = len(list(d.glob("draft.v*.md"))) + 1
        name = f"draft.v{n}.md"
        p = d / name
        p.write_text(text, encoding="utf-8")
        (d / "draft.md").write_text(text, encoding="utf-8")
        st = cls.get_state(base, run_id)
        st["draft_ref"] = name
        cls._write_state_atomic(base, run_id, st)
        return str(p)

    @classmethod
    def read_draft(cls, base: str, run_id: str) -> str:
        return (cls._run_dir(base, run_id) / "draft.md").read_text(encoding="utf-8")

    @classmethod
    def valid_run_id(cls, run_id) -> bool:
        if not isinstance(run_id, str):
            return False
        if run_id in (".", ".."):
            return False
        return bool(_RUN_ID_RE.match(run_id))

    @classmethod
    def valid_run_key(cls, key) -> bool:
        """True iff ``key`` is a run key ``start_run`` creates (#68).

        Either a single ``valid_run_id`` token, or exactly ``<token>/tasks/<token>`` -- the
        atlas-weave node key -- with each component a ``valid_run_id`` token. The head is
        never ``SESSION_POINTER_DIR`` in any letter case (``_is_pointer_dir_name``): that
        directory holds the session pointers, not runs.
        This is the ONE run-key grammar shared by every ledger helper that addresses a run;
        ``valid_run_id`` stays the check for a single path component or argv token.
        """
        if not isinstance(key, str):
            return False
        parts = key.split("/")
        if len(parts) not in (1, 3) or cls._is_pointer_dir_name(parts[0]):
            return False
        if len(parts) == 3 and parts[1] != "tasks":
            return False
        return all(cls.valid_run_id(p) for p in parts)

    @staticmethod
    def _extend_unlinked(start: pathlib.Path, parts, label: str) -> pathlib.Path:
        """``start`` extended by each of ``parts``, refusing every step that is a symlink.

        The one symlink rule of the confined walk: ``ValueError("<label>: <path>")`` at the
        first component that is a symlink. Nothing is created or opened.
        """
        path = start
        for part in parts:
            path = path / part
            if path.is_symlink():
                raise ValueError("%s: %s" % (label, path))
        return path

    @classmethod
    def _confined_run_dir(cls, base: str, run_id: str) -> pathlib.Path:
        """The run dir ``run_id`` resolves to, with no symlink from the root run dir down.

        ``run_id`` is any ``valid_run_key`` (``ValueError("unsafe run_id ...")`` otherwise);
        its head resolves through the session pointer (``_resolve_head``), so a node key
        names ``<base>/<root run_id>/tasks/<node>/``. The root run dir, ``tasks`` and the
        node dir are each refused when they are a symlink (``symlinked run dir``). The
        base itself is resolved first, so the result is anchored where the base really is.
        """
        if not cls.valid_run_key(run_id):
            raise ValueError("unsafe run_id: %r" % (run_id,))
        active, head, rest = cls._resolve_head(base, run_id)
        return cls._extend_unlinked(pathlib.Path(base).resolve(),
                                    [active or head, *(rest.split("/") if rest else ())],
                                    "symlinked run dir")

    @classmethod
    def _confined_artifact(cls, base: str, run_id: str, name: str) -> pathlib.Path:
        """The path of artifact ``name`` of run ``run_id``, confined.

        The walk ``write_artifact_confined`` and ``read_artifact_confined`` share:
        ``_confined_run_dir``, then each component of ``name`` refused when it is a
        symlink (``symlinked path component``); ``name`` is relative with no empty, ``.``
        or ``..`` component, and the path must resolve inside the run dir.
        """
        run_dir = cls._confined_run_dir(base, run_id)
        rel = pathlib.PurePosixPath(name)
        if rel.is_absolute() or not rel.parts or any(p in ("", ".", "..") for p in rel.parts):
            raise ValueError("unsafe artifact name: %r" % (name,))
        path = cls._extend_unlinked(run_dir, rel.parts, "symlinked path component")
        if not path.resolve().is_relative_to(run_dir):
            raise ValueError("artifact escapes the run dir: %r" % (name,))
        return path

    @classmethod
    def write_artifact_confined(cls, base: str, run_id: str, name: str, data) -> pathlib.Path:
        """Write ``data`` to ``name`` under the run dir ``run_id`` resolves to, confined.

        ``run_id`` is any ``valid_run_key``: its head resolves through the session pointer
        exactly as in ``resolve_run_dir``, so a node key lands in
        ``<base>/<root run_id>/tasks/<node>/``. Every component from the root run dir down
        (the root run dir, ``tasks``, the node dir, then each component of ``name``) is
        refused when it is a symlink, the target must resolve inside the run dir
        (``_confined_artifact``), and the temp file is opened ``O_EXCL|O_NOFOLLOW`` before
        an atomic ``os.replace``.
        """
        resolved = cls._confined_artifact(base, run_id, name)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        text = data if isinstance(data, str) else json.dumps(data, indent=2, sort_keys=True)
        tmp = resolved.parent / ("%s.%d.tmp" % (resolved.name, os.getpid()))
        tmp.unlink(missing_ok=True)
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

    @classmethod
    def read_artifact_confined(cls, base: str, run_id: str, name: str):
        """Read artifact ``name`` of run ``run_id`` through the same walk the writer uses.

        Refuses (``ValueError``) exactly what ``write_artifact_confined`` refuses, plus a
        final component that is not a regular file: it is opened ``O_NOFOLLOW``, so a
        symlink swapped in after the walk is refused too, and ``O_NONBLOCK``, so a planted
        FIFO is refused instead of hanging. Raises ``OSError`` when it is absent or
        unreadable. Like ``read_artifact``, a ``.json`` name is parsed (``ValueError`` on
        malformed JSON) and anything else is returned as text.
        """
        path = cls._confined_artifact(base, run_id, name)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, encoding="utf-8") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise ValueError("not a regular file: %s" % path)
            text = fh.read()
        return json.loads(text) if name.endswith(".json") else text

    @classmethod
    def downgrade_final_status(cls, base: str, run_id: str, reason: str, by: str) -> dict:
        """Mark a FINISHED run's persisted ``final_status`` UNVERIFIED; never upgrade (B10).

        The one sanctioned writer that changes a terminal run's verdict after OUTPUT: an
        external completeness check (the Claude Code Stop hook) that proves the ledger
        behind a ``VERIFIED`` is incomplete. It refuses a run that is not at a terminal
        state (an unfinished run has no final status to correct, and a ``final_status``
        there would make ``headless_gate``/resume refuse it). Records
        ``final_status_override`` ``{from, by, reason}`` in ``state.json`` and a
        ``final_status_override`` event in ``hooks.jsonl``; ``log.jsonl`` is untouched, so
        the stage shape every other check folds over is unchanged. Idempotent.
        """
        # #68 S1: the run dir is the untrusted target's, and a node key reaches through
        # `tasks/<node>`. Both files are reached through the confined walk
        # (`_confined_artifact`), so a symlinked root run dir, tasks dir, node dir, state
        # file or event log is refused (ValueError, "unsafe run_id" first for a key
        # outside the grammar) with nothing written anywhere. The event log is then opened
        # O_NOFOLLOW and checked to be a regular file BEFORE the state write, and the
        # event is appended through that descriptor, so a symlink swapped in after the
        # walk is refused too (OSError) and cannot redirect the event line.
        events = cls._confined_artifact(base, run_id, "hooks.jsonl")
        if not (isinstance(reason, str) and reason and isinstance(by, str) and by):
            raise ValueError("a downgrade names its reason and its writer")
        st = cls.read_artifact_confined(base, run_id, "state.json")
        if not isinstance(st, dict):
            raise ValueError("run %r has no state object to downgrade" % (run_id,))
        if st.get("current_state") not in TERMINAL_RUN_STATES:
            raise ValueError("run %r is at %s: only a finished run's final status can be downgraded"
                             % (run_id, st.get("current_state")))
        if st.get("final_status") == "UNVERIFIED" and isinstance(st.get("final_status_override"), dict):
            return st
        prior = st.get("final_status")
        st["final_status"] = "UNVERIFIED"
        st["final_status_override"] = {"from": prior if isinstance(prior, str) else None,
                                       "by": by, "reason": reason}
        st["updated_ts"] = _now()
        line = ctxevents.event_line("final_status_override",
                                    {"from": st["final_status_override"]["from"], "to": "UNVERIFIED",
                                     "by": by, "reason": reason})
        flags = (os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0))
        fd = os.open(events, flags, 0o666)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise ValueError("not a regular file: %s" % events)
            cls.write_artifact_confined(base, run_id, "state.json", json.dumps(st, indent=2))
            fh.write(line)
        return st

    @classmethod
    def last_green_stage(cls, state: dict) -> str | None:
        checkpoints = state.get("checkpoints") or {}
        named = [s for s in checkpoints if s in STAGES]
        if not named:
            return None
        return max(named, key=STAGES.index)

    @classmethod
    def rollback_to(
        cls, base: str, run_id: str, target_sha: str, target_stage: str, event: str
    ) -> dict:
        if event not in (_ROLLBACK_INTENT, _ROLLBACK_COMPLETE):
            raise ValueError(f"unknown rollback event: {event!r}")
        if target_stage not in STAGES:
            raise ValueError(f"unknown rollback target stage: {target_stage!r}")
        st = cls.get_state(base, run_id)
        entry = {
            "run_id": run_id,
            "stage": _ROLLBACK_STAGE,
            "event": event,
            "target_sha": target_sha,
            "target_stage": target_stage,
            "ts": _now(),
        }
        cls._append_log(base, run_id, entry)
        if event == _ROLLBACK_INTENT:
            st["rollback_pending"] = {
                "target_sha": target_sha,
                "target_stage": target_stage,
            }
        else:
            st.pop("rollback_pending", None)
            st["current_state"] = target_stage
        cls._write_state_atomic(base, run_id, st)
        return st

    @classmethod
    def pending_rollback(cls, base: str, run_id: str) -> dict | None:
        pending: dict | None = None
        for rec in cls._iter_log_records(base, run_id):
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

    # Instance-level convenience methods
    def init(self, packet: dict) -> dict:
        return self.init_run(self.base, self.run_id, packet)

    def transition_to(
        self,
        stage: str,
        updates: dict | None = None,
        enforce_fsm: bool = True,
        **telemetry,
    ) -> dict:
        return self.transition(
            self.base,
            self.run_id,
            stage,
            updates=updates,
            enforce_fsm=enforce_fsm,
            **telemetry,
        )

    def state(self) -> dict:
        return self.get_state(self.base, self.run_id)

    def refine_passes(self) -> int:
        return self.get_refine_passes(self.base, self.run_id)


# Module-level convenience functions
init_run = RunLedger.init_run
transition = RunLedger.transition
get_state = RunLedger.get_state
get_refine_passes = RunLedger.get_refine_passes
write_artifact = RunLedger.write_artifact
write_artifact_atomic = RunLedger.write_artifact_atomic
read_artifact = RunLedger.read_artifact
write_draft = RunLedger.write_draft
read_draft = RunLedger.read_draft
write_artifact_confined = RunLedger.write_artifact_confined
read_artifact_confined = RunLedger.read_artifact_confined
last_green_stage = RunLedger.last_green_stage
rollback_to = RunLedger.rollback_to
pending_rollback = RunLedger.pending_rollback
valid_run_id = RunLedger.valid_run_id
valid_run_key = RunLedger.valid_run_key
packet_is_frozen = RunLedger.packet_is_frozen
