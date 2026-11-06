"""Telemetry attribution — A3 (#31): which run's ``hooks.jsonl`` an event belongs to.

The pre-A3 hook appended every event to the ``.atlas/*/state.json`` with the newest
modification time, ignoring the session id it had parsed, so with two runs (or two
sessions) in one repository events landed in the wrong run — and ContextGraph injects
a run's ``hooks.jsonl`` into that run's coder packet. Telemetry stays ADVISORY: this
module never writes ``state.json`` or ``log.jsonl`` and never feeds the gate.

Attribution, in order (``route``):

1. **Dispatch.** A subagent's ``agent_id`` is bound, at its ``SubagentStart``, to the
   run that dispatched it — the run the orchestrator declared with ``expect`` (a weave
   node), else the session's active run. Every later event carrying that ``agent_id``
   (its tool calls, its ``SubagentStop``) goes to that run, even after the session has
   moved on to a newer run: a late event follows its dispatcher.
2. **Session.** Otherwise, only when EXACTLY ONE unfinished run is owned by the
   event's session (``resume.run_owner`` semantics) and the event's timestamp (the
   payload's, else now) is not earlier than that run's ``created_ts``.
3. Anything else — no/unsafe session id, no unfinished run, several, an event older
   than the run, or a ``SubagentStart`` while several expectations are outstanding —
   is written to ``<base>/sessions/<session>.unattributed.jsonl`` (or
   ``<base>/unattributed.jsonl``) with the reason, never guessed.

State lives under ``<base>/sessions/``: ``<sid>.agents.json`` (agent -> run key) and
``<sid>.expect.json`` (outstanding dispatch expectations). Identifiers are validated
as single path components; paths are never followed through symlinks.

CLI (used by ``hooks/telemetry.sh`` and the weave skill):
``ingest <base>`` reads ``{"event": {...}, "record": {...}}`` JSON on stdin;
``expect <base> <session_id> <run_key>`` declares the next dispatch's run.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import sys
import time

_ID_RE = re.compile(r"\A(?!-)[A-Za-z0-9._-]{1,128}\Z")
_TERMINAL = frozenset({"OUTPUT", "DONE"})
_POINTER_DIR = "sessions"


def _valid(value) -> bool:
    return isinstance(value, str) and value not in (".", "..", _POINTER_DIR) and bool(_ID_RE.match(value))


def _valid_key(key) -> bool:
    if not isinstance(key, str):
        return False
    parts = key.split("/")
    return all(_valid(p) for p in parts) and (len(parts) == 1 or (len(parts) == 3 and parts[1] == "tasks"))


def _read_json(path: str):
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), time.time_ns())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _sessions_dir(base: str) -> str | None:
    d = os.path.join(base, _POINTER_DIR)
    if os.path.islink(base) or os.path.islink(d):
        return None
    return d


def _state(base: str, run_key: str):
    d = os.path.join(base, *run_key.split("/"))
    probe = base
    for part in run_key.split("/"):
        probe = os.path.join(probe, part)
        if os.path.islink(probe):
            return None, None
    st = _read_json(os.path.join(d, "state.json"))
    return (d, st) if isinstance(st, dict) else (None, None)


def _resolve_key(base: str, session_id: str, key: str) -> str | None:
    """A run key with a session handle head -> the real key via the active pointer."""
    head, _, rest = key.partition("/")
    if head == session_id:
        active = _active(base, session_id)
        if active:
            return active + ("/" + rest if rest else "")
    return key


def _active(base: str, session_id: str) -> str | None:
    sd = _sessions_dir(base)
    if sd is None:
        return None
    data = _read_json(os.path.join(sd, "%s.json" % session_id))
    run_id = data.get("active_run_id") if isinstance(data, dict) else None
    if not _valid(run_id):
        return None
    d, st = _state(base, run_id)
    return run_id if d else None


def _parse_ts(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value) / (1000.0 if value > 1e11 else 1.0)
    if isinstance(value, str) and value:
        for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ"):
            try:
                return float(calendar.timegm(time.strptime(value, fmt)))
            except ValueError:
                continue
    return None


def _event_ts(event: dict) -> float:
    for k in ("timestamp", "ts", "time", "hook_ts"):
        t = _parse_ts(event.get(k))
        if t is not None:
            return t
    return time.time()


def _unfinished_owned(base: str, session_id: str) -> list[str]:
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        if not _valid(name):
            continue
        d, st = _state(base, name)
        if not d:
            continue
        state = st.get("current_state")
        if not isinstance(state, str) or not state or state in _TERMINAL:
            continue
        owner = st.get("owner_session_id")
        owner = owner if isinstance(owner, str) and owner else name
        if owner == session_id:
            out.append(name)
    return out


def route(base: str, event: dict) -> tuple[str | None, str]:
    """``(run directory, reason)`` for ``event``, or ``(None, reason)`` when unattributed."""
    sid = event.get("session_id") or event.get("conversationId")
    if not _valid(sid):
        return None, "no-session"
    agent = event.get("agent_id") or event.get("subagent_id")
    sd = _sessions_dir(base)
    if _valid(agent) and sd is not None:
        agents = _read_json(os.path.join(sd, "%s.agents.json" % sid))
        bound = agents.get(agent) if isinstance(agents, dict) else None
        if bound == "?":
            return None, "ambiguous-dispatch"
        if _valid_key(bound):
            d, _st = _state(base, bound)
            if d:
                return d, "dispatch"
    runs = _unfinished_owned(base, sid)
    if not runs:
        return None, "no-unfinished-run"
    if len(runs) > 1:
        return None, "ambiguous-session"
    d, st = _state(base, runs[0])
    created = _parse_ts(st.get("created_ts"))
    if created is not None and _event_ts(event) < created:
        return None, "outside-run-lifetime"
    return d, "session"


def expect(base: str, session_id: str, run_key: str) -> None:
    """Declare that the next subagent dispatch of ``session_id`` works for ``run_key``."""
    if not _valid(session_id) or not _valid_key(run_key):
        raise ValueError("unsafe session or run key")
    sd = _sessions_dir(base)
    if sd is None:
        raise ValueError("symlinked run base or pointer dir")
    real = _resolve_key(base, session_id, run_key)
    path = os.path.join(sd, "%s.expect.json" % session_id)
    pending = _read_json(path)
    pending = pending if isinstance(pending, list) else []
    pending.append(real)
    _write_json(path, pending)


def _bind_agent(base: str, event: dict) -> None:
    sid = event.get("session_id") or event.get("conversationId")
    agent = event.get("agent_id") or event.get("subagent_id")
    sd = _sessions_dir(base)
    if not _valid(sid) or not _valid(agent) or sd is None:
        return
    exp_path = os.path.join(sd, "%s.expect.json" % sid)
    pending = _read_json(exp_path)
    pending = [k for k in pending if _valid_key(k)] if isinstance(pending, list) else []
    if len(set(pending)) > 1:
        target = "?"            # several outstanding nodes: never guess which
        pending = pending[1:]
    elif pending:
        target = pending[0]
        pending = pending[1:]
    else:
        target = _active(base, sid)
        if not target:
            runs = _unfinished_owned(base, sid)
            target = runs[0] if len(runs) == 1 else "?"
    agents_path = os.path.join(sd, "%s.agents.json" % sid)
    agents = _read_json(agents_path)
    agents = agents if isinstance(agents, dict) else {}
    agents[agent] = target
    _write_json(agents_path, agents)
    if pending:
        _write_json(exp_path, pending)
    elif os.path.exists(exp_path):
        os.unlink(exp_path)


def ingest(base: str, event: dict, record: dict) -> str:
    """Bind a starting subagent, then append ``record`` where ``route`` says; return the reason."""
    if not isinstance(event, dict) or not isinstance(record, dict):
        return "invalid"
    if os.path.islink(base) or not os.path.isdir(base):
        return "no-base"
    if event.get("hook_event_name") == "SubagentStart":
        _bind_agent(base, event)
    run_dir, why = route(base, event)
    line = json.dumps(record, ensure_ascii=False)
    if run_dir:
        target = os.path.join(run_dir, "hooks.jsonl")
    else:
        sd = _sessions_dir(base)
        if sd is None:
            return why
        sid = event.get("session_id") or event.get("conversationId")
        name = ("%s.unattributed.jsonl" % sid) if _valid(sid) else "unattributed.jsonl"
        target = os.path.join(sd if _valid(sid) else base, name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        line = json.dumps({"reason": why, "record": record}, ensure_ascii=False)
    if os.path.islink(target):
        return why
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return why


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if len(args) == 2 and args[0] == "ingest":
            payload = json.load(sys.stdin)
            ingest(args[1], payload.get("event") or {}, payload.get("record") or {})
            return 0
        if len(args) == 4 and args[0] == "expect":
            expect(args[1], args[2], args[3])
            return 0
    except (OSError, ValueError, AttributeError) as exc:
        sys.stderr.write("telemetry_route: %s\n" % exc)
        return 1
    sys.stderr.write("usage: telemetry_route.py ingest <base> | expect <base> <session> <run_key>\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
