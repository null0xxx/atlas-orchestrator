"""Claude Code Stop-hook completeness control for atlas runs (B10, #28, #51-#54).

WHY. Measured live on Claude Code 2.1.319 (headless ``claude -p
'/atlas-orchestrator:atlas ...'``, candidate dd27652): in one scenario the root
loaded the atlas skill, then bypassed the state machine entirely -- no
``.atlas/`` run ledger was ever created -- and ended with a success-looking
report; in another the run reached OUTPUT ``VERIFIED`` without ever running
``scripts/redgreen.py``, so the selected ``tdd`` skill had no observed record for
``coder-pass-0``. The same scenarios passed on an earlier candidate: model
non-determinism, so the control has to be deterministic and outside the model.

WHAT. ``hooks/stop-completeness.sh`` runs this module on Claude Code's ``Stop``
event. The hook input is ``{session_id, transcript_path, cwd,
stop_hook_active, ...}``. The DETECTION RULE reads the session transcript (JSONL)
and takes the LAST main-chain (``isSidechain`` false) atlas invocation of THIS
session (a record whose ``sessionId`` names another session -- history copied in
by a fork -- is ignored), in either shape:

* a slash command -- a human ``type: "user"`` record (not ``isMeta``, not a tool
  result) whose text holds ``<command-name>/atlas-orchestrator:atlas</command-name>``
  (or ``atlas-weave`` / ``atlas-resume``), with ``<command-args>`` as its arguments
  (measured in the live evidence);
* a ``Skill`` tool_use whose ``input.skill`` is ``atlas-orchestrator:<skill>``
  (the documented Skill tool input; no live sample in the evidence).

Only the namespaced form counts: every live sample is namespaced, and a bare
``/atlas`` may be another plugin's or the user's own command.

The INIT resume check's sanctioned terminal abort is recognised only as a line
opening ``ATLAS-PRECONDITION-FAILED`` in the result of THE resume-check Bash call
(bound by ``tool_use_id`` to a command carrying the check's own text), never as
the token printed by any other command.

The run is the session's ACTIVE run (``RunLedger.active_run_id`` through the
validated ``.atlas/sessions/<session>.json`` pointer), looked up under the
invocation record's own ``cwd`` first and the hook's ``cwd`` second. For
``atlas``/``atlas-weave`` the run must have been created no earlier than the
invocation (``state.json`` ``created_ts``, else the ``r-<UTC>-`` run id stamp; a
run with neither cannot be shown to belong to this request): a pointer still
naming an EARLIER request's finished run does not vouch for this one, which is
exactly the bypass shape. ``atlas-resume`` continues an older run, so it is not
time-bound.

LEGITIMATE STOPS (silent): no atlas invocation (the fast path, for every
ordinary session); the user moved on (:func:`user_moved_on`, the PROGRESS RULE:
the last human prompt after the invocation is newer than the run's last ledger
progress -- a CLARIFY answer the run then acted on is older than that progress,
so enforcement stays on; weave node logs count as progress; built-in housekeeping
commands (``/compact``, ``/model``, ... or any command the host answered locally),
hook feedback and task notifications are never prompts, while any other slash
command is; a headless run has exactly one prompt);
``ping`` or an empty request (slash form only: a ``Skill``
call's ``args`` are the model's text, not the user's); ``atlas-resume`` with no
active run (its safe no-op); the sanctioned precondition abort with no run; a run
parked with ``clarify_status: awaiting_input`` (``scripts/headless_gate.py`` exit
3); an interactive run paused at ``CLARIFY`` or at ``GROUNDED`` with ``plan.md``
persisted (the pre-CODE approval gate); a run at a terminal state
(``resume.TERMINAL_RUN_STATES``) whose ``final_status`` is recorded and either
claims no success (UNVERIFIED -- a cancelled run included) or is backed by its
ledger: for the single-change machine no mandatory stage missing
(``verdict.missing_stages``), no broken stage shape
(``floorsynth.stale_verdict_defects``: stage order, ``fsm.legal_transition`` over the
ledger, and a mandatory stage with no record), no refine pass the REFINE? rule owed and
the ledger never recorded (``floorsynth.refine_skipped_defects`` over a READABLE
``merged_critic.json`` -- an unreadable one fails closed) and the VERIFIED evidence the SKILL writes (:data:`ATLAS_VERIFIED_EVIDENCE`);
for a weave root (only for an ``atlas-weave`` invocation, or ``atlas-resume`` of a run
marked weave -- ``machine.json`` never re-labels a plain ``/atlas`` run) at least one
node run under ``tasks/`` holding that evidence, or the root itself holding it (the
degraded 1-node DAG).

INCOMPLETE (any other stop of an invoked run). For an UNFINISHED run (or none)
the hook BLOCKS the stop with ``{"decision": "block", "reason": ...}`` naming what
is missing. LOOP BOUND: at most :data:`MAX_BLOCKS` blocks per invocation, counted
in a session-scoped record; while ``stop_hook_active`` is true a block is only
issued if its count was persisted first, so no state of the disk can make the
hook block forever. Past the bound the stop is let through, the record is marked
``INCOMPLETE``/``UNVERIFIED`` (copied into the run directory as
``completeness.json`` when a run exists), and one ``systemMessage`` says so.
For a FINISHED run whose ``VERIFIED`` the ledger does not back, nothing can be
legally repaired, so the run's own ``final_status`` is downgraded to UNVERIFIED
through the one sanctioned writer (``ctxstore.downgrade_final_status``) -- the
primary record then no longer claims success -- and the stop is blocked once so
the root reports UNVERIFIED; the next stop is a silent UNVERIFIED.

IN-FLIGHT DISPATCH (#69 d). On a host whose ``Agent`` tool has no
``run_in_background`` parameter every role dispatch returns at once and its result
arrives later as a notification, so the root has to END ITS TURN while a role works.
Such a stop of an unfinished run (incomplete, non-terminal, bound) is DEFERRED -- no
decision is emitted, the block count is not incremented, and the session record says
``outcome: DEFERRED`` with the same ``blocks``, naming the dispatches -- only while ALL
of these hold:

* the TRANSCRIPT (host-written; no tool can write into it) shows, after the atlas
  invocation, an ``Agent`` launch whose host-built ``toolUseResult`` says
  ``status: "async_launched"`` under an ``agentId``, bound by ``tool_use_id`` to an
  ``Agent`` call, and shows no completion for that id after it (a
  ``<task-notification>`` naming it in ``<task-id>`` with a ``<status>``, or a subagent
  hand-back from it -- either is enough, so doubt resolves towards the block);
* that launch is younger than ``dispatchlog.MAX_LEASE_S`` by its transcript timestamp
  -- one of the two time bounds, per launch, and the one that holds against tampering:
  it is read from host-written evidence, so no rewritten dispatch record or session
  record can extend it;
* the session's run, or a weave node run, holds a dispatch record that
  ``dispatchlog.honoured_in_flight`` accepts (an unexpired lease -- the other time bound,
  ``dispatchlog.DEFAULT_LEASE_S`` unless recorded longer -- the role's assigned-id
  form, a dispatch id that occurs once, ``stage`` equal to that run's current stage)
  whose ``host_task_id`` IS that launch's ``agentId``. Node runs are read only for a
  weave run (the :func:`is_weave` rule) and only for the node ids its weave plan
  (:data:`WEAVE_PLAN`) lists.

There is no cap on the total deferral of an invocation: a run that keeps launching
roles keeps deferring, each pause bounded by its own launch and record, and a run whose
launches have all completed, whose leases have expired or whose launches have aged past
``dispatchlog.MAX_LEASE_S`` blocks again.

A record alone never defers: ``.atlas/`` is writable by the interactive coder and by the
target's build, so the record only says WHICH launch the root is waiting on, and the
transcript bounds it. A deferral never makes a run look complete and never touches a
finished run: an unbacked ``VERIFIED`` is downgraded regardless. FAIL CLOSED: every
dispatch record, node state (``.atlas/<run_id>/tasks/<node>/state.json``), weave plan
and the session record is read with ``O_NOFOLLOW`` and ``O_NONBLOCK``, only as a regular
file of at most :data:`MAX_DISPATCH_BYTES`, never through a symlinked run or node
directory; an unreadable or malformed file, a launch without a readable timestamp and a
DEFERRED record that cannot be written all mean the stop blocks as it would have.

RECORDS (sorted keys, no timestamps): ``.atlas/sessions/<session>.completeness/
stop.json`` (beside, never inside, the ``*.json`` pointers -- the
``<session>.telemetry/`` convention) and ``.atlas/<run_id>/completeness.json``.
When the hook is the first to create ``.atlas/``, it first appends ``.atlas/`` to
``.git/info/exclude`` exactly as INIT does. An unfinished run's ``state.json`` is
never written: a ``final_status`` there would make ``headless_gate`` and resume
refuse it.

ADVISORY (#28 four layers). At a complete OUTPUT, every coder pass whose
``selected`` layer holds a ``tdd`` row (``coder-pass-<n>``) but has no
``scripts/redgreen.py`` record (``dispatch_id: differential``) in ``observed``
gets an ``observed`` row ``status: EVIDENCE_MISSING`` stamped
``recorded_by: stop-completeness``. It never blocks the stop and never touches
``verdict``/``final_status``: the activation contract is advisory and never
feeds the gate.

FAIL-OPEN: any internal error, unreadable input or unexpected shape exits 0 with
no output, so a bug can never wedge a session -- the guarantee is a stop the
hook can prove incomplete, never a stop it merely could not read.
"""
from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import stat
import sys
import time

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

#: Blocks one invocation can receive before its stop is let through as INCOMPLETE.
MAX_BLOCKS = 2
#: The three published skills; ``atlas-orchestrator:`` is the plugin namespace.
SKILLS = ("atlas", "atlas-weave", "atlas-resume")
RECORD_SCHEMA = "atlas-stop-completeness/1"
RECORD_DIR_SUFFIX = ".completeness"
RECORD_NAME = "stop.json"
RUN_ARTIFACT = "completeness.json"
RECORDED_BY = "stop-completeness"
#: The VERIFIED artifacts skills/atlas/SKILL.md writes before any OUTPUT verdict:
#: Lens 5 (runcheck), the deterministic floor (det_evidence), and Step 4+5's merged
#: critic verdict and gate results.
ATLAS_VERIFIED_EVIDENCE = ("runcheck.json", "det_evidence.json", "merged_critic.json", "gate_results.json")
#: A weave root's DECOMPOSED artifact (skills/atlas-weave/SKILL.md).
WEAVE_PLAN = "plan.dag.json"
#: Transcripts above this size are not read (fail open: nothing is claimed).
MAX_TRANSCRIPT_BYTES = 512 * 1024 * 1024
#: A dispatch record, node state, weave plan or session record above this size is not read.
MAX_DISPATCH_BYTES = 1024 * 1024
#: The session-record outcomes: a counted block, a stop let through incomplete, and a stop
#: deferred by an in-flight dispatch (#69 d).
BLOCKED, INCOMPLETE, DEFERRED = "BLOCKED", "INCOMPLETE", "DEFERRED"
#: The host tool that dispatches a role, and the status its result carries when the role
#: was launched in the background (measured: ``toolUseResult.status``, ``.agentId``).
AGENT_TOOLS = ("Agent", "Task")
ASYNC_LAUNCHED = "async_launched"
_TASK_ID_RE = re.compile(r"<task-id>([^<\s]+)</task-id>")

_CMD_RE = re.compile(r"<command-name>/?atlas-orchestrator:(atlas-weave|atlas-resume|atlas)</command-name>")
_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.S)
_PRECONDITION_RE = re.compile(r"(?m)^\s*ATLAS-PRECONDITION-FAILED")
#: The INIT resume check's own text (skills/atlas/SKILL.md, INIT -> INTENT_CAPTURED). Both
#: markers must be in the Bash command, so a ``grep``/``echo`` printing the token never counts.
PRECONDITION_COMMAND_MARKERS = ('getattr(sys.flags, "safe_path"', "resume.scan_runs(")
#: Synthetic user-role text that is not a human prompt.
_NOT_A_PROMPT_PREFIXES = ("[Request interrupted", "<local-command-", "<system-reminder>", "Caveat:",
                          "<task-notification>", "<user-prompt-submit-hook>")
#: Built-in housekeeping slash commands: running one mid-run is not the user leaving the
#: run. Any OTHER slash command (a plugin's ``/other:review``, a custom command) is the
#: user asking for something else and counts as a prompt -- unless the host answered it
#: locally (its record is followed by ``<local-command-stdout>``), which is housekeeping too.
HOUSEKEEPING_COMMANDS = frozenset({"compact", "model", "clear", "cost", "context", "help", "config",
                                   "status", "memory", "permissions"})
_CMD_NAME_RE = re.compile(r"<command-name>/?([^<\s]+)</command-name>")
_LOCAL_STDOUT = "<local-command-stdout>"
#: Hook feedback the host feeds back as user-role text (``Stop hook feedback:``, and the
#: same form for the other events): this hook's own block must never read as the user.
_HOOK_FEEDBACK_RE = re.compile(r"\A[A-Za-z]+(?::\S+)? hook (?:feedback|error|blocking error)\b", re.I)
#: Cheap byte filters: a line matching none of these is never JSON-parsed.
_NEEDLES = (b"<command-name>", b'"Skill"', b"ATLAS-PRECONDITION-FAILED", b"safe_path",
            b"queued_command", b'"Agent"', b'"Task"')
#: The two invocation shapes, as bytes. A transcript holding neither has no atlas
#: invocation, so it is never parsed. (The bare namespace is NOT a usable signal: every
#: session with the plugin installed carries ``atlas-orchestrator:`` in its
#: ``skill_listing`` / ``agent_listing_delta`` attachments.)
_INVOCATION_BYTES_RE = re.compile(rb'<command-name>/?atlas-orchestrator:|"skill"\s*:\s*"atlas-orchestrator:')
_INVOCATION_OVERLAP = 64
_USER_RECORD_RE = re.compile(rb'"type"\s*:\s*"user"')
_RUN_ID_STAMP_RE = re.compile(r"\Ar-(\d{8}T\d{6}Z)-")


# --------------------------------------------------------------------------- pure: transcript
def _texts(content) -> list[str]:
    """The text blocks of a message ``content`` (a string, or a list of blocks)."""
    if isinstance(content, str):
        return [content]
    out = []
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            out.append(block["text"])
    return out


def _tool_results(content) -> list[tuple[str, list[str]]]:
    """``(tool_use_id, texts)`` for every tool_result block of a user record."""
    out = []
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == "tool_result":
            tid = block.get("tool_use_id")
            out.append((tid if isinstance(tid, str) else "", _texts(block.get("content"))))
    return out


def _skill_name(value) -> str | None:
    """The skill a ``Skill`` call names, in the plugin-namespaced form only."""
    if not isinstance(value, str):
        return None
    name = value.strip().lstrip("/")
    if not name.startswith("atlas-orchestrator:"):
        return None
    name = name[len("atlas-orchestrator:"):]
    return name if name in SKILLS else None


def _invocation(record: dict, skill: str, args: str, via: str) -> dict:
    return {"skill": skill, "args": args, "via": via,
            "uuid": record.get("uuid") if isinstance(record.get("uuid"), str) else "",
            "timestamp": record.get("timestamp") if isinstance(record.get("timestamp"), str) else "",
            "cwd": record.get("cwd") if isinstance(record.get("cwd"), str) else "",
            "precondition_failed": False, "superseded": False, "last_prompt_ts": "",
            "async_launches": {}}


def _async_launch(rec: dict, agent_ids: set) -> tuple[str, int] | None:
    """``(agentId, launch second)`` when ``rec`` is the host's async launch result of an
    ``Agent`` call in ``agent_ids``, else None (pure).

    Judged on the host-built ``toolUseResult`` (``status`` / ``agentId``), never on the
    tool_result text, bound to exactly one tool_result whose ``tool_use_id`` is an
    ``Agent`` call; a launch without a readable timestamp cannot be bounded, so it is none.
    """
    from scripts import dispatchlog
    tur = rec.get("toolUseResult")
    if not isinstance(tur, dict) or tur.get("status") != ASYNC_LAUNCHED:
        return None
    msg = rec.get("message")
    results = _tool_results(msg.get("content") if isinstance(msg, dict) else None)
    if len(results) != 1 or results[0][0] not in agent_ids:
        return None
    agent_id, second = tur.get("agentId"), _epoch(rec.get("timestamp"))
    if not dispatchlog.is_dispatch_token(agent_id) or second is None:
        return None
    return agent_id, second


def _finished_task_ids(rec: dict) -> list[str]:
    """Task ids ``rec`` reports finished (pure): the ``<task-id>`` of a host
    ``<task-notification>`` text that carries a ``<status>`` (a user record's own text or
    a ``queued_command`` attachment's prompt -- both delivery shapes are measured), and
    the sender of a subagent hand-back (``origin.handback``).

    Only the notification's head -- the text before its first ``<result>`` -- is read, and
    never a tool_result block: notification-shaped text a role returned, or a tool
    printed, is data and names no task finished (#69 d)."""
    if rec.get("type") == "attachment":
        att = rec.get("attachment")
        texts = [att["prompt"]] if isinstance(att, dict) and isinstance(att.get("prompt"), str) else []
    else:
        msg = rec.get("message")
        texts = _texts(msg.get("content") if isinstance(msg, dict) else None)
    heads = [t.split("<result>", 1)[0] for t in texts]
    ids = [m.group(1) for h in heads if "<task-notification>" in h and "<status>" in h
           for m in _TASK_ID_RE.finditer(h)]
    origin = rec.get("origin")
    if isinstance(origin, dict) and origin.get("handback") is True \
            and isinstance(origin.get("senderTaskId"), str):
        ids.append(origin["senderTaskId"])
    return ids


def _text_kind(text: str) -> str | None:
    """``prompt`` | ``command`` (a non-housekeeping slash-command record) | None (pure)."""
    t = text.strip()
    if not t:
        return None
    if t.startswith("<command-"):
        m = _CMD_NAME_RE.search(t)
        if not m or m.group(1).lstrip("/") in HOUSEKEEPING_COMMANDS:
            return None
        return "command"
    if t.startswith("/") and t[1:].split(None, 1)[:1] and t[1:].split(None, 1)[0] in HOUSEKEEPING_COMMANDS:
        return None  # e.g. a queued "/compact" delivered as plain text
    if t.startswith(_NOT_A_PROMPT_PREFIXES) or _HOOK_FEEDBACK_RE.match(t):
        return None
    return "prompt"


def _record_kind(rec: dict) -> str | None:
    """``prompt`` | ``command`` | ``local-stdout`` | None for one main-chain record (pure)."""
    if not isinstance(rec, dict) or rec.get("isSidechain") is True:
        return None
    if rec.get("type") == "attachment":
        att = rec.get("attachment")
        if isinstance(att, dict) and att.get("type") == "queued_command" and isinstance(att.get("prompt"), str):
            return _text_kind(att["prompt"])
        return None
    if rec.get("type") != "user" or rec.get("isMeta") or rec.get("isCompactSummary") \
            or "toolUseResult" in rec or "sourceToolAssistantUUID" in rec:
        return None
    msg = rec.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                         for b in content):
        return None
    texts = _texts(content)
    if any(t.strip().startswith(_LOCAL_STDOUT) for t in texts):
        return "local-stdout"
    kinds = {_text_kind(t) for t in texts}
    return "prompt" if "prompt" in kinds else ("command" if "command" in kinds else None)


def is_human_prompt(rec: dict) -> bool:
    """A main-chain prompt a human typed (pure), judged on the record alone.

    Not a tool result, skill body, hook feedback, task notification or built-in
    housekeeping command (:data:`HOUSEKEEPING_COMMANDS`). A ``queued_command`` attachment
    (a message typed while the model was working) COUNTS when it is plain text -- it is
    the user speaking mid-run, exactly what a cancel looks like; the host uses the same
    attachment for its own ``<task-notification>`` deliveries (measured), which never
    count. Any other slash command counts here; :func:`find_invocation` additionally
    discards one the host answered locally (followed by ``<local-command-stdout>``).
    """
    return _record_kind(rec) in ("prompt", "command")


def find_invocation(records, session_id: str | None = None) -> dict | None:
    """The LAST main-chain atlas invocation in ``records`` (parsed transcript lines), or None (pure).

    Returns ``{skill, args, via, uuid, timestamp, cwd, precondition_failed, superseded,
    last_prompt_ts, async_launches}``.

    * ``precondition_failed``: a Bash call issued after the invocation whose command
      carries :data:`PRECONDITION_COMMAND_MARKERS` (the INIT resume check) returned,
      under its own ``tool_use_id``, a line opening ``ATLAS-PRECONDITION-FAILED``.
    * ``superseded`` / ``last_prompt_ts``: a later human prompt (:func:`is_human_prompt`)
      followed it, and the timestamp of the last such prompt. Whether that means the user
      moved on is decided against the run's progress in :func:`user_moved_on`.
    * ``async_launches``: ``{agentId: launch second}`` of every background ``Agent`` launch
      after the invocation (:func:`_async_launch`) with no completion after it
      (:func:`_finished_task_ids`) -- the only evidence an in-flight dispatch record is
      ever honoured against (#69 d).

    Skill bodies (``isMeta``), subagent records (``isSidechain``) and tool output never
    count. With ``session_id``, a record whose ``sessionId`` names a different session
    is ignored.
    """
    found = None
    check_ids: set[str] = set()
    agent_ids: set[str] = set()    # Agent tool_use ids issued after the invocation
    pending = None  # a non-housekeeping slash command: a prompt unless answered locally

    def prompted(r):
        found["superseded"] = True
        found["last_prompt_ts"] = r.get("timestamp") if isinstance(r.get("timestamp"), str) else ""

    for rec in records:
        if not isinstance(rec, dict) or rec.get("isSidechain") is True:
            continue
        rec_sid = rec.get("sessionId")
        if session_id and isinstance(rec_sid, str) and rec_sid and rec_sid != session_id:
            continue
        msg = rec.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        kind = rec.get("type")
        rkind = _record_kind(rec)
        if found is not None and kind in ("user", "attachment"):
            for tid in _finished_task_ids(rec):
                found["async_launches"].pop(tid, None)
        if kind == "attachment":
            if found is not None and rkind == "prompt":
                prompted(rec)
            continue
        if rkind == "local-stdout":
            pending = None  # the preceding command was answered by the host itself
            continue
        if kind in ("user", "assistant") and pending is not None:
            if found is not None:
                prompted(pending)
            pending = None
        if kind == "user":
            if found is not None:
                for tid, texts in _tool_results(content):
                    if tid in check_ids and any(_PRECONDITION_RE.search(t) for t in texts):
                        found["precondition_failed"] = True
                launch = _async_launch(rec, agent_ids)
                if launch is not None:
                    found["async_launches"][launch[0]] = launch[1]
            hit = None
            if not (rec.get("isMeta") or _tool_results(content)):
                for text in _texts(content):
                    head = text.lstrip()
                    m = _CMD_RE.search(head) if head.startswith("<command-") else None
                    if m:
                        a = _ARGS_RE.search(head)
                        hit = _invocation(rec, m.group(1), a.group(1) if a else "", "slash")
                        break
            if hit is not None:
                found, check_ids, agent_ids = hit, set(), set()
            elif found is not None and rkind == "prompt":
                prompted(rec)
            elif found is not None and rkind == "command":
                pending = rec
        elif kind == "assistant" and isinstance(content, list):
            for block in content:
                if not (isinstance(block, dict) and block.get("type") == "tool_use"
                        and isinstance(block.get("input"), dict)):
                    continue
                if block.get("name") == "Skill":
                    skill = _skill_name(block["input"].get("skill"))
                    if skill:
                        args = block["input"].get("args")
                        found = _invocation(rec, skill, args if isinstance(args, str) else "", "tool")
                        check_ids, agent_ids = set(), set()
                elif block.get("name") in AGENT_TOOLS and found is not None and isinstance(block.get("id"), str):
                    agent_ids.add(block["id"])
                elif block.get("name") == "Bash" and found is not None and isinstance(block.get("id"), str):
                    cmd = block["input"].get("command")
                    if isinstance(cmd, str) and all(mk in cmd for mk in PRECONDITION_COMMAND_MARKERS):
                        check_ids.add(block["id"])
    if pending is not None and found is not None:
        prompted(pending)
    return found


def is_ping(invocation: dict) -> bool:
    """``ping`` or an empty request (pure) -- the SLASH form only.

    There the arguments are the user's own text; a ``Skill`` call's ``args`` are the
    model's, and an omitted ``args`` is not a request to ping.
    """
    return invocation.get("via") == "slash" and invocation.get("skill") in ("atlas", "atlas-weave") \
        and str(invocation.get("args") or "").strip() in ("", "ping")


def _epoch(stamp) -> int | None:
    """Whole UTC seconds of an ISO-8601 ``...Z`` stamp, or None (pure)."""
    if not isinstance(stamp, str) or not stamp:
        return None
    s = stamp.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return int(dt.timestamp())


def _run_created(state: dict, run_id: str) -> int | None:
    """The run's creation second: ``created_ts``, else the ``r-<UTC>-`` id stamp (pure)."""
    created = _epoch(state.get("created_ts")) if isinstance(state, dict) else None
    if created is not None:
        return created
    m = _RUN_ID_STAMP_RE.match(run_id or "")
    if not m:
        return None
    try:
        dt = datetime.datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ")
    except ValueError:
        return None
    return int(dt.replace(tzinfo=datetime.timezone.utc).timestamp())


def run_is_bound(invocation: dict, state: dict, run_id: str = "") -> bool:
    """True when the run can belong to this invocation (pure).

    ``atlas-resume`` continues an older run. Otherwise the run must have been created
    no earlier than the invocation (second granularity). A run whose creation time
    cannot be read cannot be shown to belong to this request, so it is NOT bound; an
    invocation without a readable timestamp gives nothing to compare, so the run is.
    """
    if invocation.get("skill") == "atlas-resume":
        return True
    inv = _epoch(invocation.get("timestamp"))
    if inv is None:
        return True
    created = _run_created(state, run_id)
    return created is not None and created >= inv


# --------------------------------------------------------------------------- pure: evaluation
def is_weave(invocation: dict, machine) -> bool:
    """Whether the run is judged by the weave rules (pure).

    The run's machine record is model-writable: it may select the weave rules only for a weave
    invocation, or for a resume of a run that marked itself a weave. A plain /atlas run
    is always judged by the single-change rules, whatever it wrote.
    """
    skill = invocation.get("skill")
    return skill == "atlas-weave" or (skill == "atlas-resume" and machine == "weave")


def tdd_observation_gaps(state: dict, activations: dict) -> list[int]:
    """Coder passes whose selected ``tdd`` row has no ``redgreen`` observed record (pure).

    ``scripts/redgreen.py`` appends exactly one ``observed`` record per run of the
    differential (``dispatch_id: differential``, skill ``tdd`` or ``tests-ran``) and
    runs once per VERIFIED, so the n-th selected pass is covered by the n-th record.
    Records this module wrote (``recorded_by``) never count as coverage.
    """
    from scripts import dispatchlog
    passes = []
    for e in activations.get("selected", []) if isinstance(activations, dict) else []:
        if not (isinstance(e, dict) and e.get("skill") == "tdd" and e.get("status") == "SELECTED"
                and e.get("role") == "elite-coder" and isinstance(e.get("details"), dict)):
            continue
        try:
            p = dispatchlog.coder_pass_of(e["details"].get("assigned_id"))
        except ValueError:
            continue
        if p not in passes:
            passes.append(p)
    passes.sort()
    observed = [e for e in activations.get("observed", []) if isinstance(e, dict)
                and e.get("dispatch_id") == dispatchlog.DIFFERENTIAL_ID
                and e.get("skill") in ("tdd", "tests-ran")
                and (e.get("details") or {}).get("recorded_by") != RECORDED_BY]
    return passes[len(observed):]


def user_moved_on(invocation: dict, view: dict | None) -> bool:
    """The PROGRESS RULE: the user left the run only if they spoke after it last moved (pure).

    True when the last human prompt after the invocation is newer (whole seconds) than
    the run's last ledger progress -- the newest ``log.jsonl`` ``ts``, or the run's
    creation time when the log is empty. A reply the run then acted on (a plain-text
    CLARIFY answer followed by ``advance``) is older than the progress it caused, so
    enforcement stays on. With no run bound to the invocation there is no progress to
    compare: any later prompt means the user moved on. A prompt without a readable
    timestamp cannot be shown newer, so it never switches enforcement off.
    """
    if not invocation.get("superseded"):
        return False
    if view is None or not view.get("bound"):
        return True
    prompt = _epoch(invocation.get("last_prompt_ts"))
    if prompt is None:
        return False
    # A weave root's own log stands still while its nodes run: node progress counts too.
    ts = [r.get("ts") for r in (view.get("log") or []) if isinstance(r, dict)]
    ts += list(view.get("child_log_ts") or [])
    stamps = [s for s in (_epoch(t) for t in ts) if s is not None]
    progress = max(stamps) if stamps else _run_created(view.get("state") or {}, view.get("run_id") or "")
    return progress is not None and prompt > progress


def evaluate(invocation: dict | None, view: dict | None) -> dict:
    """Classify one stop (pure).

    ``view`` is ``None`` (no active run for the session) or ``{run_id, state, log,
    machine, activations, artifacts, merged_critic, node_evidence, child_log_ts, has_plan,
    bound}`` (``merged_critic``: the parsed artifact, ``None`` when absent or unreadable). Returns
    ``{"verdict": "pass"|"incomplete", "kind": <rule>, "missing": [...],
    "advisory_passes": [...], "terminal": bool}``.
    """
    from scripts import floorsynth, verdict
    from scripts.ctxstore import MANDATORY_STAGES, TERMINAL_RUN_STATES

    def out(v, kind, missing=(), advisory=(), terminal=False):
        return {"verdict": v, "kind": kind, "missing": list(missing),
                "advisory_passes": list(advisory), "terminal": terminal}

    if invocation is None:
        return out("pass", "not-invoked")
    if user_moved_on(invocation, view):
        return out("pass", "user-moved-on")
    if is_ping(invocation):
        return out("pass", "ping")
    skill = invocation.get("skill")
    if view is None or not view.get("bound"):
        if skill == "atlas-resume" and view is None:
            return out("pass", "resume-noop")
        if invocation.get("precondition_failed"):
            return out("pass", "precondition-abort")
        return out("incomplete", "no-ledger",
                   ["a run ledger (.atlas/<run_id>/) started by this invocation -- "
                    "ctxstore.start_run was never called, so no stage was recorded"])
    st = view.get("state") if isinstance(view.get("state"), dict) else {}
    log = [r for r in (view.get("log") or []) if isinstance(r, dict)]
    weave = is_weave(invocation, view.get("machine"))
    current = st.get("current_state")
    if st.get("clarify_status") == "awaiting_input":
        return out("pass", "awaiting-input")
    done = st.get("stages") if isinstance(st.get("stages"), dict) else {}
    if current not in TERMINAL_RUN_STATES:
        if st.get("invocation_form") == "interactive" and current == "CLARIFY":
            return out("pass", "interactive-clarify")
        if st.get("invocation_form") == "interactive" and current == "GROUNDED" and view.get("has_plan"):
            # The pre-CODE approval gate: the preview is persisted and awaits the human.
            return out("pass", "interactive-approval")
        remaining = ["OUTPUT"] if weave else [s for s in MANDATORY_STAGES if s not in done]
        return out("incomplete", "stopped-before-output",
                   ["stage(s) %s (the run stopped at %s)" % (", ".join(remaining) or "OUTPUT", current)])
    final = st.get("final_status")
    if not isinstance(final, str) or not final:
        return out("incomplete", "no-final-status", ["the OUTPUT final_status"], terminal=True)
    cancelled = bool(log) and log[-1].get("stage") == "OUTPUT" and bool(log[-1].get("cancelled"))
    if cancelled or final != "VERIFIED":
        return out("pass", "complete")
    artifacts = set(view.get("artifacts") or ())
    if weave:
        # Backed at NODE level: every node is an inner atlas run at <root>/tasks/<node_id>
        # (skills/atlas-weave/SKILL.md, SCHEDULE step 4), so at least one node run must hold
        # the four VERIFIED artifacts. The degraded 1-node DAG "runs the inner atlas once"
        # without naming where; the root run dir holding the four artifacts is accepted for
        # it. A plan file or a recorded DECOMPOSED alone backs nothing.
        if view.get("node_evidence") or all(a in artifacts for a in ATLAS_VERIFIED_EVIDENCE):
            return out("pass", "complete")
        return out("incomplete", "missing-evidence",
                   ["a node run under tasks/ (or the degraded 1-node run) holding the VERIFIED "
                    "evidence %s" % ", ".join(ATLAS_VERIFIED_EVIDENCE)], terminal=True)
    skipped = verdict.missing_stages(st)
    stale = floorsynth.stale_verdict_defects(log, diagnose=True)
    absent = [a for a in ATLAS_VERIFIED_EVIDENCE if a not in artifacts]
    # B10: the REFINE? decision re-taken over the final merged critic, for a root that skipped
    # the OUTPUT fold too. FAIL-CLOSED when the critic is present but unreadable: it is already
    # mandatory VERIFIED evidence, and a VERIFIED the rule cannot be checked against is unbacked.
    merged = view.get("merged_critic")
    unreadable = "merged_critic.json" in artifacts and not isinstance(merged, dict)
    refine = floorsynth.refine_skipped_defects(merged, log, diagnose=True) if isinstance(merged, dict) else []
    if skipped or stale or absent or unreadable or refine:
        missing = ["mandatory stage(s) %s were never recorded" % ", ".join(skipped)] if skipped else []
        # Quote the DIAGNOSIS of each fired condition only (fold M-1): the run is finished, so the
        # fold's in-loop remedies ("re-run CODED → VERIFIED") would tell the model to rewind it.
        # The log's missing stages are dropped only when ``skipped`` (state.json) already names
        # every one of them; a log gap the state does not show is still reported.
        log_seen = {r.get("stage") for r in log if isinstance(r, dict)}
        log_gap = {s for s in MANDATORY_STAGES if s != "OUTPUT" and s not in log_seen}
        missing += ["a consistent stage ledger (%s)" % why for cond, why in stale
                    if not (cond == "missing" and log_gap <= set(skipped))]
        if absent:
            missing.append("the VERIFIED evidence %s" % ", ".join(absent))
        if unreadable:
            missing.append("a readable merged_critic.json (the REFINE? rule cannot be checked "
                           "against an unparseable or non-object critic)")
        missing += ["the refine pass the deterministic rule owed: %s" % why for _k, why in refine]
        kind = ("skipped-stages" if (skipped or stale) else
                "skipped-refine" if refine else "missing-evidence")
        return out("incomplete", kind, missing, terminal=True)
    return out("pass", "complete", advisory=tdd_observation_gaps(st, view.get("activations") or {}))


def in_flight_dispatches(view: dict | None, launches, now: float) -> list[str]:
    """``"<role> <assigned id or dispatch id>"`` of every dispatch that may defer a stop (pure).

    ``view["dispatches"]`` holds one ``{"stage", "records"}`` per run read -- the
    session's run, then each weave node run -- ``records`` the parsed file or ``None``.
    A record counts only when ``dispatchlog.honoured_in_flight`` accepts it against that
    run's stage AND its ``host_task_id`` names a launch in ``launches`` (the transcript's
    still-running background launches, ``{agentId: launch second}``) younger than
    ``dispatchlog.MAX_LEASE_S``.
    """
    from scripts import dispatchlog
    out = set()
    launches = launches if isinstance(launches, dict) else {}
    runs = (view or {}).get("dispatches")
    for run in runs if isinstance(runs, list) else ():
        if not isinstance(run, dict):
            continue
        for rec in dispatchlog.honoured_in_flight(run.get("records"), run.get("stage"), now):
            launched = launches.get(rec["host_task_id"])
            if isinstance(launched, int) and launched <= now < launched + dispatchlog.MAX_LEASE_S:
                ident = rec.get("assigned_id")
                out.add("%s %s" % (rec["role"], ident if dispatchlog.is_dispatch_token(ident)
                                   else rec["dispatch_id"]))
    return sorted(out)


def deferring_dispatches(evaluation: dict, view: dict | None, invocation: dict,
                         now: float) -> list[str]:
    """The in-flight dispatches that defer THIS stop's block; ``[]`` defers nothing (pure).

    Only an incomplete, NON-terminal verdict over a bound run is ever deferred (a pass
    needs no deferral, and a finished run's unbacked ``VERIFIED`` is never shielded).
    """
    if evaluation.get("verdict") != "incomplete" or evaluation.get("terminal"):
        return []
    if not (view and view.get("bound")):
        return []
    return in_flight_dispatches(view, invocation.get("async_launches"), now)


def decide(evaluation: dict, record: dict | None, invocation_uuid: str, in_flight=()) -> str:
    """``silent`` | ``defer`` | ``block`` | ``release`` | ``released`` for one stop (pure).

    ``block`` is only returned under the bound; the hand still refuses to emit it while
    ``stop_hook_active`` unless the incremented count was persisted. ``released``
    means this invocation was already let through as INCOMPLETE, so the stop stays
    silent (no repeated systemMessage on every later turn). ``defer`` (#69 d): the
    ``in_flight`` dispatches (:func:`deferring_dispatches`) let this stop through with no
    block counted; it never reopens a released invocation.
    """
    if evaluation.get("verdict") != "incomplete":
        return "silent"
    same = isinstance(record, dict) and record.get("invocation_uuid") == invocation_uuid
    blocks = record.get("blocks", 0) if same and isinstance(record.get("blocks"), int) else 0
    if same and record.get("outcome") == INCOMPLETE:
        return "released"
    if in_flight:
        return "defer"
    return "block" if blocks < MAX_BLOCKS else "release"


def build_record(session_id: str, invocation: dict, view: dict | None, evaluation: dict,
                 blocks: int, outcome: str) -> dict:
    """The deterministic completeness record (pure; sorted on write, no timestamps)."""
    rec = {
        "schema": RECORD_SCHEMA,
        "session_id": session_id,
        "invocation_uuid": invocation.get("uuid") or "",
        "invocation": {"skill": invocation.get("skill"), "via": invocation.get("via")},
        "run_id": (view or {}).get("run_id") if view and view.get("bound") else None,
        "kind": evaluation.get("kind"),
        "missing": list(evaluation.get("missing") or []),
        "blocks": blocks,
        "max_blocks": MAX_BLOCKS,
        "outcome": outcome,
    }
    if outcome == INCOMPLETE:
        rec["final_status"] = "UNVERIFIED"
    return rec


def _missing_text(evaluation: dict) -> str:
    return "; ".join(evaluation.get("missing") or [evaluation.get("kind") or "unknown"])


def block_reason(invocation: dict, evaluation: dict, blocks: int, downgraded: bool = False) -> str:
    skill = invocation.get("skill") or "atlas"
    # A finished run is blocked exactly once (the downgrade ends the loop), so it is never
    # told it has further attempts.
    which = "one-time notice" if evaluation.get("terminal") else "attempt %d of %d" % (blocks, MAX_BLOCKS)
    head = ("ATLAS COMPLETENESS CHECK (Stop hook, %s): this session invoked "
            "/atlas-orchestrator:%s, but the run is not complete -- missing: %s."
            % (which, skill, _missing_text(evaluation)))
    if evaluation.get("terminal"):
        tail = ("The run has already finished, so this cannot be repaired: %s Do NOT call "
                "ctxstore.advance and do NOT re-run a stage. Report the result as UNVERIFIED and "
                "name what is missing." % (
                    "its final_status was downgraded to UNVERIFIED in state.json." if downgraded
                    else "treat it as UNVERIFIED."))
    else:
        tail = ("Continue the atlas state machine from the ledger's current stage through OUTPUT now, "
                "in this turn, exactly as the skill prescribes (start with the INIT resume check and "
                "ctxstore.start_run when no run exists). A change made outside the state machine is "
                "not a result. If you are waiting on a human at a sanctioned gate, ask with "
                "AskUserQuestion. If the run genuinely cannot continue, say it is INCOMPLETE and "
                "UNVERIFIED -- never present it as a success.")
    return head + " " + tail


def release_message(invocation: dict, evaluation: dict, blocks: int, persisted: bool) -> str:
    """The one systemMessage for a stop let through incomplete; states only what happened."""
    count = ("after %d completeness block%s" % (blocks, "" if blocks == 1 else "s")) if blocks \
        else "without a completeness block"
    where = "and was recorded UNVERIFIED" if persisted else \
        "and is UNVERIFIED (the completeness record could not be written)"
    return ("atlas-orchestrator: the /atlas-orchestrator:%s run in this session is INCOMPLETE (%s) "
            "%s, %s -- treat any success wording above as unverified."
            % (invocation.get("skill") or "atlas", _missing_text(evaluation), where, count))


def advisory_entry(pass_no: int) -> dict:
    """The ``observed`` row for a selected ``tdd`` pass with no redgreen record (pure)."""
    from scripts import activation_contract, dispatchlog
    coder = activation_contract.coder_dispatch_id(pass_no)
    return {
        "skill": "tdd",
        "dispatch_id": dispatchlog.DIFFERENTIAL_ID,
        "role": "root",
        "stage": "CODED" if pass_no == 0 else "REFINE",
        "status": "EVIDENCE_MISSING",
        "reason": "redgreen-not-run: scripts/redgreen.py recorded no observed differential for %s"
                  % coder,
        "details": {"assigned_id": dispatchlog.DIFFERENTIAL_ID, "coder_dispatch": coder,
                    "differential": "not-run", "recorded_by": RECORDED_BY},
    }


# --------------------------------------------------------------------------- hands
def mentions_atlas(path: pathlib.Path) -> bool:
    """Whether the file holds an atlas INVOCATION shape (the fast no-op for other sessions).

    Searches for ``<command-name>/atlas-orchestrator:`` (the slash form) and
    ``"skill": "atlas-orchestrator:`` (a Skill call, any whitespace after the colon), in
    1 MB chunks with an overlap so a match split across a boundary is still found. The
    plugin's ``skill_listing`` / ``agent_listing_delta`` attachments name the namespace in
    every session, so the namespace alone would never let a session skip the parse.
    """
    tail = b""
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                return False
            if _INVOCATION_BYTES_RE.search(tail + chunk):
                return True
            tail = (tail + chunk)[-_INVOCATION_OVERLAP:]


def iter_transcript(path: str):
    """Parsed transcript records that can matter; every other line is skipped unparsed."""
    p = pathlib.Path(path)
    if not p.is_file() or p.stat().st_size > MAX_TRANSCRIPT_BYTES or not mentions_atlas(p):
        return
    with p.open("rb") as fh:
        for line in fh:
            if not (any(n in line for n in _NEEDLES) or _USER_RECORD_RE.search(line)):
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                yield rec


def _safe_dir(path: pathlib.Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _read_json_file(path: pathlib.Path):
    """The parsed JSON at ``path``, or None; never raises.

    The parent directory must not be a symlink, the file is opened ``O_NOFOLLOW`` (and
    ``O_NONBLOCK``, so a FIFO cannot stall the hook) and read only when it is a regular
    file of at most :data:`MAX_DISPATCH_BYTES`.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if not _safe_dir(path.parent):
            return None
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_DISPATCH_BYTES:
                return None
            data = fh.read(MAX_DISPATCH_BYTES + 1)
        if len(data) > MAX_DISPATCH_BYTES:
            return None
        return json.loads(data.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def _dispatch_runs(run_dir: pathlib.Path, state: dict, weave: bool) -> list[dict]:
    """``{"stage", "records"}`` of the run and -- for a weave run only -- of each node run
    whose id its weave plan (:data:`WEAVE_PLAN`) lists (a safe id, a non-symlinked ``tasks/<id>``)."""
    from scripts import ctxstore, dispatchlog
    runs = [{"stage": state.get("current_state"), "records": _read_json_file(run_dir / dispatchlog.ARTIFACT)}]
    if not weave or not _safe_dir(run_dir / "tasks"):
        return runs
    dag = _read_json_file(run_dir / WEAVE_PLAN)
    nodes = dag.get("nodes") if isinstance(dag, dict) else None
    for node_id in sorted(nodes) if isinstance(nodes, dict) else ():
        node = run_dir / "tasks" / node_id
        if not (ctxstore.valid_run_id(node_id) and _safe_dir(node)):
            continue
        node_state = _read_json_file(node / "state.json")
        runs.append({"stage": node_state.get("current_state") if isinstance(node_state, dict) else None,
                     "records": _read_json_file(node / dispatchlog.ARTIFACT)})
    return runs


def _node_runs(run_dir: pathlib.Path) -> tuple[bool, list[str]]:
    """``(any node run holds all VERIFIED evidence, every node log ts)`` under ``tasks/``."""
    tasks = run_dir / "tasks"
    evidence, stamps = False, []
    if not _safe_dir(tasks):
        return evidence, stamps
    for child in sorted(tasks.iterdir()):
        if not _safe_dir(child) or not (child / "state.json").is_file():
            continue
        if all((child / a).is_file() and not (child / a).is_symlink() for a in ATLAS_VERIFIED_EVIDENCE):
            evidence = True
        log = child / "log.jsonl"
        if log.is_file() and not log.is_symlink():
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and isinstance(rec.get("ts"), str):
                    stamps.append(rec["ts"])
    return evidence, stamps


def load_view(bases: list[str], session_id: str, invocation: dict) -> tuple[str | None, dict | None]:
    """``(atlas_base, view)`` for the session's active run, or ``(first_base, None)``."""
    from scripts import activation_contract, ctxstore
    first = None
    for cwd in bases:
        if not os.path.isdir(cwd):
            continue
        base = os.path.join(cwd, ".atlas")
        first = first or base
        if not ctxstore.valid_run_id(session_id):
            continue
        run_id = ctxstore.active_run_id(base, session_id)
        if not run_id:
            continue
        run_dir = pathlib.Path(base) / run_id
        try:
            state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        try:
            machine = json.loads((run_dir / "machine.json").read_text(encoding="utf-8")).get("machine")
        except (OSError, ValueError, AttributeError):
            machine = None
        artifacts = sorted(n for n in ATLAS_VERIFIED_EVIDENCE + (WEAVE_PLAN,)
                           if (run_dir / n).is_file() and not (run_dir / n).is_symlink())
        node_evidence, child_log_ts = _node_runs(run_dir)
        merged_critic = None
        if "merged_critic.json" in artifacts:
            try:
                merged_critic = json.loads((run_dir / "merged_critic.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                merged_critic = None   # judged by evaluate(): unreadable is not clean
        view = {"run_id": run_id, "state": state, "machine": machine,
                "has_plan": (run_dir / "plan.md").is_file(),
                "artifacts": artifacts, "node_evidence": node_evidence, "child_log_ts": child_log_ts,
                "merged_critic": merged_critic,
                "dispatches": _dispatch_runs(run_dir, state, is_weave(invocation, machine)),
                "log": list(ctxstore.RunLedger._iter_log_records(base, run_id)),
                "activations": activation_contract.load_activations(base, run_id),
                "bound": run_is_bound(invocation, state, run_id)}
        return base, view
    return first, None


def _record_dir(base: str, session_id: str) -> pathlib.Path | None:
    """``<base>/sessions/<sid>.completeness`` when no component is a symlink, else None."""
    from scripts import ctxstore
    if not ctxstore.valid_run_id(session_id):
        return None
    b = pathlib.Path(base)
    d = b / "sessions" / (session_id + RECORD_DIR_SUFFIX)
    for p in (b, b / "sessions", d):
        if p.is_symlink():
            return None
    return d


def read_record(base: str, session_id: str) -> dict | None:
    d = _record_dir(base, session_id)
    if d is None:
        return None
    data = _read_json_file(d / RECORD_NAME)
    return data if isinstance(data, dict) else None


def exclude_atlas(base: str) -> None:
    """Append ``.atlas/`` to ``<repo>/.git/info/exclude`` when absent -- INIT's own rule.

    skills/atlas/SKILL.md (INIT, "protect the tracked tree") does exactly this before it
    creates ``.atlas/``: a per-clone ignore that never touches the user's ``.gitignore``.
    Only a plain ``.git`` directory is handled (as INIT does); best effort, never raises.
    """
    ex = pathlib.Path(base).parent / ".git" / "info" / "exclude"
    try:
        if not _safe_dir(ex.parent) or ex.is_symlink():
            return
        existing = ex.read_text(errors="replace") if ex.exists() else ""
        if ".atlas/" not in existing:
            with ex.open("a") as fh:
                fh.write("\n.atlas/\n")
    except OSError:
        pass


def write_record(base: str, session_id: str, record: dict) -> bool:
    """Persist the session record (no symlink is followed); True on success."""
    d = _record_dir(base, session_id)
    if d is None:
        return False
    try:
        if not os.path.lexists(base):
            exclude_atlas(base)
        d.mkdir(parents=True, exist_ok=True)
        if not _safe_dir(d):
            return False
        target = d / RECORD_NAME
        tmp = d / ("%s.%d.%d.tmp" % (RECORD_NAME, os.getpid(), time.time_ns()))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, sort_keys=True, indent=2)
        os.replace(tmp, target)
        return True
    except OSError:
        return False


def _write_run_artifact(base: str, view: dict | None, record: dict) -> None:
    if not (view and view.get("bound")):
        return
    try:
        from scripts import ctxstore
        ctxstore.write_artifact_confined(base, view["run_id"], RUN_ARTIFACT, record)
    except (OSError, ValueError):
        pass


def record_advisory(base: str, run_id: str, passes: list[int]) -> int:
    """Append one advisory ``observed`` row per uncovered pass, idempotently; returns rows written."""
    from scripts import activation_contract
    written = 0
    for p in passes:
        entry = advisory_entry(p)
        ledger = activation_contract.load_activations(base, run_id)
        if any(isinstance(e, dict) and (e.get("details") or {}).get("recorded_by") == RECORDED_BY
               and (e.get("details") or {}).get("coder_dispatch") == entry["details"]["coder_dispatch"]
               for e in ledger.get("observed", [])):
            continue
        if activation_contract.record_activation(base, run_id, "observed", entry):
            written += 1
    return written


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, sort_keys=True) + "\n")


def _downgrade(base: str, view: dict, evaluation: dict) -> bool:
    """Downgrade a finished run's VERIFIED through the sanctioned ledger writer."""
    try:
        from scripts import ctxstore
        ctxstore.downgrade_final_status(base, view["run_id"],
                                        "stop-completeness: " + _missing_text(evaluation), RECORDED_BY)
        return True
    except (OSError, ValueError, KeyError):
        return False


def handle(payload: dict) -> int:
    """Run the control for one Stop hook payload; writes the hook's stdout. Always returns 0."""
    event = payload.get("hook_event_name")
    if event not in (None, "Stop"):
        return 0
    transcript = payload.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return 0
    session_id = payload.get("session_id") if isinstance(payload.get("session_id"), str) else ""
    invocation = find_invocation(iter_transcript(transcript), session_id or None)
    if invocation is None:
        return 0
    bases = []
    for cwd in (invocation.get("cwd"), payload.get("cwd")):
        if isinstance(cwd, str) and cwd and os.path.isabs(cwd) and cwd not in bases:
            bases.append(cwd)
    if not bases:
        return 0
    base, view = load_view(bases, session_id, invocation)
    if base is None:
        return 0
    evaluation = evaluate(invocation, view)
    if evaluation["verdict"] == "pass":
        if evaluation["advisory_passes"] and view:
            record_advisory(base, view["run_id"], evaluation["advisory_passes"])
        return 0
    stop_hook_active = payload.get("stop_hook_active") is True
    uuid = invocation.get("uuid") or ""
    record = read_record(base, session_id)
    same = isinstance(record, dict) and record.get("invocation_uuid") == uuid
    prior = record.get("blocks", 0) if same and isinstance(record.get("blocks"), int) else 0
    now = time.time()
    in_flight = deferring_dispatches(evaluation, view, invocation, now)
    if evaluation.get("terminal") and view and view.get("bound") and _downgrade(base, view, evaluation):
        # The primary record no longer claims success; the next stop is a silent UNVERIFIED.
        blocks = prior + 1 if not stop_hook_active else prior
        final = build_record(session_id, invocation, view, evaluation, blocks, INCOMPLETE)
        persisted = write_record(base, session_id, final)
        _write_run_artifact(base, view, final)
        if stop_hook_active:
            _emit({"systemMessage": release_message(invocation, evaluation, blocks, persisted)})
        else:
            _emit({"decision": "block", "reason": block_reason(invocation, evaluation, blocks, True)})
        return 0
    action = decide(evaluation, record, uuid, in_flight)
    if action == "released":
        return 0
    if action == "defer":
        # #69 (d): the root ended its turn to receive a role result -- a sanctioned pause.
        # Silent and uncounted, but only once the DEFERRED record is persisted: a stop let
        # through with no trace of why would be indistinguishable from a lost block.
        deferred = build_record(session_id, invocation, view, evaluation, prior, DEFERRED)
        deferred["in_flight"] = in_flight
        if write_record(base, session_id, deferred):
            return 0
        action = decide(evaluation, record, uuid)
    if action == "block":
        blocks = prior + 1
        persisted = write_record(base, session_id,
                                 build_record(session_id, invocation, view, evaluation, blocks, BLOCKED))
        if persisted or not stop_hook_active:
            _emit({"decision": "block", "reason": block_reason(invocation, evaluation, blocks)})
            return 0
    final = build_record(session_id, invocation, view, evaluation, prior, INCOMPLETE)
    persisted = write_record(base, session_id, final)
    _write_run_artifact(base, view, final)
    _emit({"systemMessage": release_message(invocation, evaluation, prior, persisted)})
    return 0


def main(argv=None) -> int:
    """CLI: ``hook`` reads one Stop payload on stdin. Fail-open: always exits 0."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["hook"]:
        sys.stderr.write("usage: stop_completeness.py hook < stop-payload.json\n")
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return 0
    if not isinstance(payload, dict):
        return 0
    try:
        return handle(payload)
    except Exception as exc:  # fail OPEN: a bug must never wedge a session
        sys.stderr.write("stop_completeness: %s\n" % exc)
        return 0


if __name__ == "__main__":
    sys.exit(main())
