"""Telemetry attribution — A3 (#31): which run's ``hooks.jsonl`` an event belongs to.

The pre-A3 hook appended every event to the ``.atlas/*/state.json`` with the newest
modification time, ignoring the session id it had parsed, so with two runs (or two
sessions) in one repository events landed in the wrong run — and ContextGraph injects
a run's ``hooks.jsonl`` into that run's coder packet. Telemetry stays ADVISORY: this
module never writes ``state.json`` or ``log.jsonl`` and never feeds the gate.

Rule: ATTACH ONLY WHEN UNAMBIGUOUS; otherwise record the event as unattributed with
the reason. ``route`` decides, in order:

1. **Dispatch.** A subagent's ``agent_id`` is bound at its ``SubagentStart`` to the
   run that dispatched it: the single live ``expect`` declaration for its role
   (``agent_type``; a weave node run declares every dispatch it makes), else — with no
   declaration for that role — the session's single driven run when it has no
   unfinished weave child. Several live declarations for one role, or an undeclared
   start during a node phase, are unattributable (``?``): no binding is ever inferred
   from start order, and a start never consumes another role's declaration.
   Declarations expire with their root, their node run, or ``EXPECT_TTL_S``. A bound run must still be
   driven by the session (owned, or adopted with consent — ``RunLedger.adoption``),
   so a planted binding cannot redirect events into another session's run.
2. **Session.** Otherwise, only when EXACTLY ONE unfinished run is driven by the
   session, it has no unfinished weave child (main-thread events of a node phase are
   not credited to the root), and the event's timestamp — when the payload carries one
   — is not earlier than that run's ``created_ts``.
3. Otherwise unattributed: ``<base>/sessions/<sid>.telemetry/unattributed.jsonl``
   gets ``{reason, event, tool}`` only (never payload text), capped at
   ``UNATTRIBUTED_CAP_BYTES``, and only when the session drives or has driven a run
   here (a repository merely containing ``.atlas/`` is not logged).

Single definitions are reused, never copied: ids (``resume.valid_id``), terminal
states (``resume.TERMINAL_RUN_STATES``), ownership (``resume.run_owner``), the active
pointer and adoption (``RunLedger``). Per-session telemetry state lives in
``<base>/sessions/<sid>.telemetry/`` (not ``*.json`` beside the pointers), guarded by
an ``flock`` for every read-modify-write; files are opened with ``O_NOFOLLOW`` and
symlinked components are refused.

Known limit (stated, not hidden): host hook payloads usually carry no timestamp, so
the lifetime check applies only when one is present; a subagent tool event that
carries no ``agent_id`` is attributed by the session rule.

CLI (``hooks/telemetry.sh``, the skills):
``ingest <base>`` reads ``{"event": {...}, "record": {...}}`` JSON on stdin;
``expect <base> <session_id> <run_key> <role>`` declares the next ``role`` dispatch's run.
"""
from __future__ import annotations

import calendar
import contextlib
import json
import os
import pathlib
import re
import sys
import time

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:  # run by path under `python3 -I`: trusted plugin root only
    sys.path.insert(0, str(_ROOT))

from scripts import resume  # noqa: E402
from scripts.run_ledger import RunLedger  # noqa: E402

UNATTRIBUTED_CAP_BYTES = 1 << 20
_POINTER_DIR = "sessions"
_SUFFIX = ".telemetry"


def _valid_key(key) -> bool:
    if not isinstance(key, str):
        return False
    parts = key.split("/")
    return all(resume.valid_id(p) and p != _POINTER_DIR for p in parts) and (
        len(parts) == 1 or (len(parts) == 3 and parts[1] == "tasks"))


def _session_dir(base: str, sid: str) -> str | None:
    """``<base>/sessions/<sid>.telemetry`` when no component is a symlink, else None."""
    sessions = os.path.join(base, _POINTER_DIR)
    d = os.path.join(sessions, sid + _SUFFIX)
    for p in (base, sessions, d):
        if os.path.islink(p):
            return None
    return d


def _open_nofollow(path: str, flags: int, mode: int = 0o600):
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), mode)


def _read_json(path: str):
    try:
        fd = _open_nofollow(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        with os.fdopen(fd, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _write_json(path: str, data) -> None:
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), time.time_ns())
    try:
        fd = _open_nofollow(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def _locked(sdir: str):
    import fcntl
    os.makedirs(sdir, exist_ok=True)
    fd = _open_nofollow(os.path.join(sdir, "lock"), os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _state(base: str, run_key: str):
    probe = base
    for part in run_key.split("/"):
        probe = os.path.join(probe, part)
        if os.path.islink(probe):
            return None, None
    st = _read_json(os.path.join(probe, "state.json"))
    return (probe, st) if isinstance(st, dict) else (None, None)


def _unfinished(st) -> bool:
    s = st.get("current_state") if isinstance(st, dict) else None
    return isinstance(s, str) and bool(s) and s not in resume.TERMINAL_RUN_STATES


def _drives(base: str, sid: str, run_id: str, st, adopted: dict) -> bool:
    """The session drives a root run it owns or adopted with consent (one rule, A2).

    ``adopted`` is ``resume.adoptions(base)`` ({session: run}), computed once per
    event. An owner whose run another session adopted no longer drives it while that
    adoption stands (known limit: an owner that later re-activates the run gets its
    events back only once the adopter's pointer moves on).
    """
    owner = resume.run_owner(st, run_id)
    if owner == sid:
        return not any(r == run_id and s != sid for s, r in adopted.items())
    return adopted.get(sid) == run_id


def _driven_unfinished(base: str, sid: str, adopted: dict) -> list[str]:
    out = []
    for r in resume.scan_runs(base):
        if r["state"] in resume.TERMINAL_RUN_STATES:
            continue
        d, st = _state(base, r["run_id"])
        if d and _unfinished(st) and _drives(base, sid, r["run_id"], st, adopted):
            out.append(r["run_id"])
    return out


def _has_unfinished_child(run_dir: str) -> bool:
    tasks = os.path.join(run_dir, "tasks")
    if os.path.islink(tasks) or not os.path.isdir(tasks):
        return False
    for name in sorted(os.listdir(tasks)):
        if resume.valid_id(name) and not os.path.islink(os.path.join(tasks, name)):
            if _unfinished(_read_json(os.path.join(tasks, name, "state.json"))):
                return True
    return False


def _parse_ts(value) -> float | None:
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, str) and re.fullmatch(r"\d+(\.\d+)?", value.strip()):
            value = float(value)
        if isinstance(value, (int, float)):
            v = float(value)
            if not (0 < v < 1e13 * 1000):
                return None
            return v / 1000.0 if v > 1e11 else v
        if isinstance(value, str) and value:
            m = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})", value.strip())
            if not m:
                return None
            secs = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
            tz = m.group(3)
            if tz != "Z":
                sign = 1 if tz[0] == "+" else -1
                secs -= sign * (int(tz[1:3]) * 3600 + int(tz[4:6]) * 60)
            return float(secs)
    except (OverflowError, ValueError):
        return None
    return None


def _event_ts(event: dict) -> float | None:
    for k in ("timestamp", "ts", "time", "hook_ts"):
        t = _parse_ts(event.get(k))
        if t is not None:
            return t
    return None


def route(base: str, event: dict) -> tuple[str | None, str]:
    """``(run directory, reason)`` for ``event``, or ``(None, reason)`` when unattributed."""
    sid = event.get("session_id") or event.get("conversationId")
    if not resume.valid_id(sid) or sid == _POINTER_DIR:
        return None, "no-session"
    agent = event.get("agent_id") or event.get("subagent_id")
    sdir = _session_dir(base, sid)
    if resume.valid_id(agent) and sdir is not None:
        agents = _read_json(os.path.join(sdir, "agents.json"))
        bound = agents.get(agent) if isinstance(agents, dict) else None
        if bound == "?":
            return None, "ambiguous-dispatch"
        if _valid_key(bound):
            root = bound.split("/")[0]
            d, st = _state(base, bound)
            _rd, rst = _state(base, root)
            if d and rst is not None and _drives(base, sid, root, rst, resume.adoptions(base)):
                return d, "dispatch"
            return None, "dispatch-not-driven"
    runs = _driven_unfinished(base, sid, resume.adoptions(base))
    if not runs:
        return None, "no-unfinished-run"
    if len(runs) > 1:
        return None, "ambiguous-session"
    d, st = _state(base, runs[0])
    if _has_unfinished_child(d):
        return None, "weave-node-phase"
    ts = _event_ts(event)
    created = _parse_ts(st.get("created_ts"))
    if ts is not None and created is not None and ts < created:
        return None, "outside-run-lifetime"
    return d, "session"


EXPECT_TTL_S = 900


def expect(base: str, session_id: str, run_key: str, role: str) -> None:
    """Declare that the next ``role`` subagent of ``session_id`` works for ``run_key``.

    A start binds to a declaration only when its ``agent_type`` equals ``role`` and
    exactly one live declaration has that role: a start of another role, or with no
    declaration, never consumes one, so a declaration whose dispatch never started
    cannot capture someone else's subagent. Declarations expire after
    ``EXPECT_TTL_S``, when the root they were made under is no longer active, or when
    their node run is finished.
    """
    if not resume.valid_id(session_id) or not _valid_key(run_key) or not resume.valid_id(role):
        raise ValueError("unsafe session, run key or role")
    sdir = _session_dir(base, session_id)
    if sdir is None:
        raise ValueError("symlinked run base or session dir")
    head, _, rest = run_key.partition("/")
    active = RunLedger.active_run_id(base, session_id)
    if head == session_id and active:
        run_key = active + ("/" + rest if rest else "")
    with _locked(sdir):
        path = os.path.join(sdir, "expect.json")
        items = _live_items(base, _read_json(path), active)
        items.append({"key": run_key, "role": role, "root": active, "ts": time.time()})
        _write_json(path, {"items": items})


def _live_items(base: str, data, active) -> list[dict]:
    items = data.get("items", []) if isinstance(data, dict) else []
    now, out = time.time(), []
    for e in items:
        if not (isinstance(e, dict) and _valid_key(e.get("key")) and resume.valid_id(e.get("role"))):
            continue
        try:
            fresh = now - float(e.get("ts") or 0) < EXPECT_TTL_S
        except (TypeError, ValueError):
            fresh = False
        if not fresh or e.get("root") != active:
            continue
        d, st = _state(base, e["key"])
        if d is None or not _unfinished(st):
            continue
        out.append(e)
    return out


def _bind_agent(base: str, sid: str, agent: str, agent_type) -> None:
    sdir = _session_dir(base, sid)
    if sdir is None:
        return
    with _locked(sdir):
        exp_path = os.path.join(sdir, "expect.json")
        active = RunLedger.active_run_id(base, sid)
        items = _live_items(base, _read_json(exp_path), active)
        matching = [e for e in items if e["role"] == agent_type]
        if len(matching) == 1:
            target = matching[0]["key"]
            items.remove(matching[0])
        elif matching:
            target = "?"   # several live declarations for this role: never guess
        else:
            runs = _driven_unfinished(base, sid, resume.adoptions(base))
            if len(runs) == 1 and not _has_unfinished_child(os.path.join(base, runs[0])):
                target = runs[0]
            else:
                target = "?"   # ambiguous, or an undeclared start during a node phase
        agents_path = os.path.join(sdir, "agents.json")
        agents = _read_json(agents_path)
        agents = agents if isinstance(agents, dict) else {}
        agents[agent] = target
        _write_json(agents_path, agents)
        if items:
            _write_json(exp_path, {"items": items})
        elif os.path.exists(exp_path):
            os.unlink(exp_path)


def _session_known(base: str, sid: str) -> bool:
    """Does this session drive (or has it driven) any run here?"""
    if RunLedger.active_run_id(base, sid):
        return True
    return any(resume.run_owner(_state(base, r["run_id"])[1], r["run_id"]) == sid
               for r in resume.scan_runs(base))


def _append(path: str, line: str, cap: int | None = None) -> None:
    fd = _open_nofollow(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        if cap is not None and fh.tell() >= cap:
            return
        fh.write(line + "\n")


def ingest(base: str, event: dict, record: dict) -> str:
    """Bind a starting subagent, then append ``record`` where ``route`` says; return the reason."""
    if not isinstance(event, dict) or not isinstance(record, dict):
        return "invalid"
    if os.path.islink(base) or not os.path.isdir(base):
        return "no-base"
    sid = event.get("session_id") or event.get("conversationId")
    agent = event.get("agent_id") or event.get("subagent_id")
    if (event.get("hook_event_name") == "SubagentStart" and resume.valid_id(sid)
            and resume.valid_id(agent) and _session_known(base, sid)):
        _bind_agent(base, sid, agent, event.get("agent_type"))
    run_dir, why = route(base, event)
    try:
        if run_dir:
            _append(os.path.join(run_dir, "hooks.jsonl"), json.dumps(record, ensure_ascii=False))
            return why
        if not resume.valid_id(sid) or not _session_known(base, sid):
            return why  # a repository merely containing .atlas/ is never logged
        sdir = _session_dir(base, sid)
        if sdir is None:
            return why
        os.makedirs(sdir, exist_ok=True)
        _append(os.path.join(sdir, "unattributed.jsonl"),
                json.dumps({"reason": why, "event": str(record.get("event") or "")[:64],
                            "tool": str(record.get("tool_name") or "")[:128],
                            "kind": str(record.get("kind") or "")[:32]},
                           ensure_ascii=False), UNATTRIBUTED_CAP_BYTES)
    except OSError:
        pass
    return why


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if len(args) == 2 and args[0] == "ingest":
            payload = json.load(sys.stdin)
            if not isinstance(payload, dict):
                raise ValueError("payload must be an object")
            ingest(args[1], payload.get("event") or {}, payload.get("record") or {})
            return 0
        if len(args) == 5 and args[0] == "expect":
            expect(args[1], args[2], args[3], args[4])
            return 0
    except (OSError, ValueError, AttributeError) as exc:
        sys.stderr.write("telemetry_route: %s\n" % exc)
        return 1
    sys.stderr.write("usage: telemetry_route.py ingest <base> | expect <base> <session> <run_key> <role>\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
