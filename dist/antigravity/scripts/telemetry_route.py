"""Telemetry attribution — A3 (#31): which run's ``hooks.jsonl`` an event belongs to.

The pre-A3 hook appended every event to the ``.atlas/*/state.json`` with the newest
modification time, ignoring the session id it had parsed, so with two runs (or two
sessions) in one repository events landed in the wrong run — and ContextGraph injects
a run's ``hooks.jsonl`` into that run's coder packet. Telemetry stays ADVISORY: this
module never writes ``state.json`` or ``log.jsonl`` and never feeds the gate.

Rule: ATTACH ONLY WHEN UNAMBIGUOUS; otherwise record the event as unattributed with
the reason. ``route`` decides, in order:

1. **Dispatch.** A subagent's ``agent_id`` is bound at its ``SubagentStart`` to the
   run that dispatched it: the single outstanding ``expect`` declaration (a weave node
   run declares every dispatch it makes), else — when nothing is outstanding — the
   session's driven run. Several outstanding declarations make the whole batch of
   starts that consumes them unattributable (``?``): no binding is ever inferred from
   start order. Declarations are tied to the root run that was active when they were
   made and expire with it (or after ``EXPECT_TTL_S``). A bound run must still be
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
``expect <base> <session_id> <run_key>`` declares the next dispatch's run.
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

EXPECT_TTL_S = 3600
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


def _drives(base: str, sid: str, run_id: str, st) -> bool:
    """The session drives a root run it owns or adopted with consent (one rule, A2)."""
    owner = resume.run_owner(st, run_id)
    if owner == sid:
        return RunLedger.adoption_owner(base, run_id, exclude=sid) is None
    return RunLedger.adoption(base, sid) == (run_id, owner)


def _driven_unfinished(base: str, sid: str) -> list[str]:
    out = []
    for r in resume.scan_runs(base):
        if r["state"] in resume.TERMINAL_RUN_STATES:
            continue
        d, st = _state(base, r["run_id"])
        if d and _unfinished(st) and _drives(base, sid, r["run_id"], st):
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
            if d and rst is not None and _drives(base, sid, root, rst):
                return d, "dispatch"
            return None, "dispatch-not-driven"
    runs = _driven_unfinished(base, sid)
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


def expect(base: str, session_id: str, run_key: str) -> None:
    """Declare that the next subagent dispatch of ``session_id`` works for ``run_key``."""
    if not resume.valid_id(session_id) or not _valid_key(run_key):
        raise ValueError("unsafe session or run key")
    sdir = _session_dir(base, session_id)
    if sdir is None:
        raise ValueError("symlinked run base or session dir")
    head, _, rest = run_key.partition("/")
    active = RunLedger.active_run_id(base, session_id)
    if head == session_id and active:
        run_key = active + ("/" + rest if rest else "")
    with _locked(sdir):
        path = os.path.join(sdir, "expect.json")
        pending = _read_json(path)
        pending = pending if isinstance(pending, dict) else {}
        items = [e for e in pending.get("items", []) if isinstance(e, dict)]
        items.append({"key": run_key, "root": active, "ts": time.time()})
        pending["items"] = items
        _write_json(path, pending)


def _bind_agent(base: str, sid: str, agent: str) -> None:
    sdir = _session_dir(base, sid)
    if sdir is None:
        return
    with _locked(sdir):
        exp_path = os.path.join(sdir, "expect.json")
        pending = _read_json(exp_path)
        pending = pending if isinstance(pending, dict) else {}
        active = RunLedger.active_run_id(base, sid)
        now = time.time()
        items = [e for e in pending.get("items", [])
                 if isinstance(e, dict) and _valid_key(e.get("key"))
                 and e.get("root") == active and now - float(e.get("ts") or 0) < EXPECT_TTL_S]
        ambiguous_left = int(pending.get("ambiguous_left") or 0)
        if ambiguous_left > 0 and pending.get("ambiguous_root") == active:
            target, ambiguous_left = "?", ambiguous_left - 1
        elif len(items) > 1:
            target, ambiguous_left, items = "?", len(items) - 1, []
        elif items:
            target, items, ambiguous_left = items[0]["key"], [], 0
        else:
            runs = _driven_unfinished(base, sid)
            target = runs[0] if len(runs) == 1 else "?"
            ambiguous_left = 0
        agents_path = os.path.join(sdir, "agents.json")
        agents = _read_json(agents_path)
        agents = agents if isinstance(agents, dict) else {}
        agents[agent] = target
        _write_json(agents_path, agents)
        if items or ambiguous_left:
            _write_json(exp_path, {"items": items, "ambiguous_left": ambiguous_left,
                                   "ambiguous_root": active})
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
            and resume.valid_id(agent)):
        _bind_agent(base, sid, agent)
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
                json.dumps({"reason": why, "event": record.get("event"),
                            "tool": record.get("tool_name"), "kind": record.get("kind")},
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
