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
and takes the LAST main-chain (``isSidechain`` false) atlas invocation, in either
measured shape:

* a slash command -- a ``type: "user"`` record, not ``isMeta``, whose text holds
  ``<command-name>/atlas-orchestrator:atlas</command-name>`` (bare ``/atlas``,
  ``atlas-weave`` and ``atlas-resume`` too), with ``<command-args>`` as its
  arguments (measured in the live evidence);
* a ``Skill`` tool_use whose ``input.skill`` names one of the three skills
  (the documented Skill tool input; no live sample in the evidence).

An ``ATLAS-PRECONDITION-FAILED`` line opening a ``tool_result`` AFTER that
invocation is the INIT resume check's sanctioned terminal abort.

The run is the session's ACTIVE run (``RunLedger.active_run_id`` through the
validated ``.atlas/sessions/<session>.json`` pointer), looked up under the
invocation record's own ``cwd`` first and the hook's ``cwd`` second. For
``atlas``/``atlas-weave`` the run must also have been created no earlier than the
invocation (``state.json`` ``created_ts``, second-granular): a pointer still
naming an EARLIER request's finished run does not vouch for this one, which is
exactly the bypass shape. ``atlas-resume`` continues an older run, so it is not
time-bound.

LEGITIMATE STOPS (silent): no atlas invocation at all (the fast path, for every
ordinary session); ``ping`` or an empty request; ``atlas-resume`` with no active
run (its safe no-op); the sanctioned precondition abort with no run; a run
parked with ``clarify_status: awaiting_input`` (``scripts/headless_gate.py``
exit 3); an interactive run paused at ``CLARIFY`` (the grilling rounds wait for
the human) or at ``GROUNDED`` with ``plan.md`` persisted (the pre-CODE approval
gate); a run at a terminal state (``resume.TERMINAL_RUN_STATES``) with its
``final_status`` recorded -- a cancelled run (``cancelled=True`` at OUTPUT,
which ``final_status`` records as UNVERIFIED) included -- and, for the
single-change machine, no mandatory stage missing (``verdict.missing_stages``)
and no broken stage shape (``floorsynth.stale_verdict_defects``, which is
``fsm.legal_transition`` over the ledger) behind a ``VERIFIED``.

INCOMPLETE (any other stop of an invoked run): no ledger for this invocation,
a run stopped before OUTPUT, OUTPUT with no ``final_status``, or a
``VERIFIED`` whose ledger skipped a mandatory stage. The hook BLOCKS the stop
with ``{"decision": "block", "reason": ...}`` naming what is missing. LOOP BOUND:
at most :data:`MAX_BLOCKS` blocks per invocation, counted in a session-scoped
record; while ``stop_hook_active`` is true a block is only issued if its count
was persisted first, so no state of the disk can make the hook block forever.
Past the bound the stop is let through, the record is marked
``INCOMPLETE``/``UNVERIFIED`` (and copied into the run directory as
``completeness.json`` when a run exists), and one ``systemMessage`` says so.

RECORDS (sorted keys, no timestamps): ``.atlas/sessions/<session>.completeness/
stop.json`` (beside, never inside, the ``*.json`` pointers -- the
``<session>.telemetry/`` convention) and ``.atlas/<run_id>/completeness.json``.
``state.json`` is never written: a ``final_status`` on an unfinished run would
make ``headless_gate`` and resume refuse it.

ADVISORY (#28 four layers). At a complete OUTPUT, every coder pass whose
``selected`` layer holds a ``tdd`` row (``coder-pass-<n>``) but has no
``scripts/redgreen.py`` record (``dispatch_id: differential``) in ``observed``
gets an ``observed`` row ``status: EVIDENCE_MISSING`` stamped
``recorded_by: stop-completeness``. It never blocks the stop and never touches
``verdict``/``final_status``: the activation contract is advisory and never
feeds ``verdict.merge``/``gate`` (both untouched here).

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
#: Transcripts above this size are not read (fail open: nothing is claimed).
MAX_TRANSCRIPT_BYTES = 512 * 1024 * 1024

_CMD_RE = re.compile(r"<command-name>/?(?:atlas-orchestrator:)?(atlas-weave|atlas-resume|atlas)</command-name>")
_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.S)
_PRECONDITION_RE = re.compile(r"(?m)^\s*ATLAS-PRECONDITION-FAILED")
#: Cheap byte filters: a line holding none of these is never JSON-parsed.
_NEEDLES = (b"<command-name>", b'"Skill"', b"ATLAS-PRECONDITION-FAILED")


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


def _tool_result_texts(content) -> list[str]:
    out = []
    for block in content if isinstance(content, list) else []:
        if not (isinstance(block, dict) and block.get("type") == "tool_result"):
            continue
        inner = block.get("content")
        out.extend(_texts(inner))
    return out


def _skill_name(value) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip().lstrip("/")
    if name.startswith("atlas-orchestrator:"):
        name = name[len("atlas-orchestrator:"):]
    return name if name in SKILLS else None


def _invocation(record: dict, skill: str, args: str, via: str) -> dict:
    return {"skill": skill, "args": args, "via": via,
            "uuid": record.get("uuid") if isinstance(record.get("uuid"), str) else "",
            "timestamp": record.get("timestamp") if isinstance(record.get("timestamp"), str) else "",
            "cwd": record.get("cwd") if isinstance(record.get("cwd"), str) else "",
            "precondition_failed": False}


def find_invocation(records) -> dict | None:
    """The LAST main-chain atlas invocation in ``records`` (parsed transcript lines), or None (pure).

    Returns ``{skill, args, via, uuid, timestamp, cwd, precondition_failed}``.
    ``precondition_failed`` is True when a ``tool_result`` after the invocation has
    a line opening with ``ATLAS-PRECONDITION-FAILED``. Skill bodies (``isMeta``),
    subagent records (``isSidechain``) and tool output never count as invocations.
    """
    found = None
    for rec in records:
        if not isinstance(rec, dict) or rec.get("isSidechain") is True:
            continue
        msg = rec.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        kind = rec.get("type")
        if kind == "user":
            if found is not None:
                if any(_PRECONDITION_RE.search(t) for t in _tool_result_texts(content)):
                    found["precondition_failed"] = True
            if rec.get("isMeta"):
                continue
            for text in _texts(content):
                head = text.lstrip()
                if not head.startswith("<command-"):
                    continue
                m = _CMD_RE.search(head)
                if m:
                    a = _ARGS_RE.search(head)
                    found = _invocation(rec, m.group(1), a.group(1) if a else "", "slash")
                    break
        elif kind == "assistant" and isinstance(content, list):
            for block in content:
                if (isinstance(block, dict) and block.get("type") == "tool_use"
                        and block.get("name") == "Skill" and isinstance(block.get("input"), dict)):
                    skill = _skill_name(block["input"].get("skill"))
                    if skill:
                        args = block["input"].get("args")
                        found = _invocation(rec, skill, args if isinstance(args, str) else "", "tool")
    return found


def is_ping(invocation: dict) -> bool:
    """``ping`` or an empty request: the skill answers one line and stops (pure)."""
    return invocation.get("skill") in ("atlas", "atlas-weave") and \
        str(invocation.get("args") or "").strip() in ("", "ping")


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


def run_is_bound(invocation: dict, state: dict) -> bool:
    """True when the run can belong to this invocation (pure).

    ``atlas-resume`` continues an older run; otherwise the run must have been created
    no earlier than the invocation (second granularity). An unparsable stamp on
    either side cannot prove the run is stale, so it is accepted.
    """
    if invocation.get("skill") == "atlas-resume":
        return True
    inv = _epoch(invocation.get("timestamp"))
    created = _epoch(state.get("created_ts")) if isinstance(state, dict) else None
    if inv is None or created is None:
        return True
    return created >= inv


# --------------------------------------------------------------------------- pure: evaluation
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


def evaluate(invocation: dict | None, view: dict | None) -> dict:
    """Classify one stop (pure).

    ``view`` is ``None`` (no active run for the session) or ``{run_id, state, log,
    machine, activations, bound}``. Returns ``{"verdict": "pass"|"incomplete",
    "kind": <rule>, "missing": [...], "advisory_passes": [...]}``.
    """
    from scripts import floorsynth, verdict
    from scripts.ctxstore import MANDATORY_STAGES, TERMINAL_RUN_STATES

    def out(v, kind, missing=(), advisory=()):
        return {"verdict": v, "kind": kind, "missing": list(missing), "advisory_passes": list(advisory)}

    if invocation is None:
        return out("pass", "not-invoked")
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
    weave = view.get("machine") == "weave" or skill == "atlas-weave"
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
        return out("incomplete", "no-final-status", ["the OUTPUT final_status"])
    cancelled = bool(log) and log[-1].get("stage") == "OUTPUT" and bool(log[-1].get("cancelled"))
    if weave or cancelled:
        return out("pass", "complete")
    if final == "VERIFIED":
        skipped = verdict.missing_stages(st)
        stale = floorsynth.stale_verdict_defects(log)
        if skipped or stale:
            missing = ["mandatory stage(s) %s were never recorded" % ", ".join(skipped)] if skipped else []
            missing += ["a legal stage order (%s)" % d.get("reason", d.get("id", "stale-verdict")) for d in stale]
            return out("incomplete", "skipped-stages", missing)
    return out("pass", "complete", advisory=tdd_observation_gaps(st, view.get("activations") or {}))


def decide(evaluation: dict, record: dict | None, invocation_uuid: str, stop_hook_active: bool) -> str:
    """``silent`` | ``block`` | ``release`` | ``released`` for one stop (pure).

    ``block`` is only returned under the bound; the hand must still refuse to emit
    it while ``stop_hook_active`` unless the incremented count was persisted.
    ``released`` means this invocation was already let through as INCOMPLETE, so
    the stop stays silent (no repeated systemMessage on every later turn).
    """
    if evaluation.get("verdict") != "incomplete":
        return "silent"
    same = isinstance(record, dict) and record.get("invocation_uuid") == invocation_uuid
    blocks = record.get("blocks", 0) if same and isinstance(record.get("blocks"), int) else 0
    if same and record.get("outcome") == "INCOMPLETE":
        return "released"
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
    if outcome == "INCOMPLETE":
        rec["final_status"] = "UNVERIFIED"
    return rec


def block_reason(invocation: dict, evaluation: dict, blocks: int) -> str:
    skill = invocation.get("skill") or "atlas"
    lines = [
        "ATLAS COMPLETENESS CHECK (Stop hook, attempt %d of %d): this session invoked "
        "/atlas-orchestrator:%s, but the run is not complete -- missing: %s."
        % (blocks, MAX_BLOCKS, skill, "; ".join(evaluation.get("missing") or [evaluation.get("kind")])),
    ]
    kind = evaluation.get("kind")
    if kind == "skipped-stages":
        lines.append(
            "Do NOT call ctxstore.advance to repair the ledger and do NOT re-run a stage: report the "
            "result as UNVERIFIED and name the missing stage(s) in it.")
    else:
        lines.append(
            "Continue the atlas state machine from the ledger's current stage through OUTPUT now, "
            "in this turn, exactly as the skill prescribes (start with the INIT resume check and "
            "ctxstore.start_run when no run exists). A change made outside the state machine is "
            "not a result. If you are waiting on a human at a sanctioned gate, ask with "
            "AskUserQuestion. If the run genuinely cannot continue, say it is INCOMPLETE and "
            "UNVERIFIED -- never present it as a success.")
    return " ".join(lines)


def release_message(invocation: dict, evaluation: dict) -> str:
    return ("atlas-orchestrator: the /atlas-orchestrator:%s run in this session is INCOMPLETE "
            "(%s) and was recorded UNVERIFIED after %d completeness blocks -- treat any "
            "success wording above as unverified." % (
                invocation.get("skill") or "atlas",
                "; ".join(evaluation.get("missing") or [evaluation.get("kind")]), MAX_BLOCKS))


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
def iter_transcript(path: str):
    """Parsed transcript records that can matter; every other line is skipped unparsed."""
    p = pathlib.Path(path)
    if not p.is_file() or p.stat().st_size > MAX_TRANSCRIPT_BYTES:
        return
    with p.open("rb") as fh:
        for line in fh:
            if not any(n in line for n in _NEEDLES):
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                yield rec


def _safe_dir(path: pathlib.Path) -> bool:
    return path.is_dir() and not path.is_symlink()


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
        view = {"run_id": run_id, "state": state, "machine": machine,
                "has_plan": (run_dir / "plan.md").is_file(),
                "log": list(ctxstore.RunLedger._iter_log_records(base, run_id)),
                "activations": activation_contract.load_activations(base, run_id),
                "bound": run_is_bound(invocation, state)}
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
    try:
        fd = os.open(d / RECORD_NAME, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        with os.fdopen(fd, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_record(base: str, session_id: str, record: dict) -> bool:
    """Persist the session record (no symlink is followed); True on success."""
    d = _record_dir(base, session_id)
    if d is None:
        return False
    try:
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


def handle(payload: dict) -> int:
    """Run the control for one Stop hook payload; writes the hook's stdout. Always returns 0."""
    event = payload.get("hook_event_name")
    if event not in (None, "Stop"):
        return 0
    transcript = payload.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return 0
    invocation = find_invocation(iter_transcript(transcript))
    if invocation is None:
        return 0
    session_id = payload.get("session_id") if isinstance(payload.get("session_id"), str) else ""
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
    record = read_record(base, session_id)
    action = decide(evaluation, record, invocation.get("uuid") or "", stop_hook_active)
    if action == "released":
        return 0
    same = isinstance(record, dict) and record.get("invocation_uuid") == (invocation.get("uuid") or "")
    prior = record.get("blocks", 0) if same and isinstance(record.get("blocks"), int) else 0
    if action == "block":
        blocks = prior + 1
        persisted = write_record(base, session_id,
                                 build_record(session_id, invocation, view, evaluation, blocks, "BLOCKED"))
        if persisted or not stop_hook_active:
            _emit({"decision": "block", "reason": block_reason(invocation, evaluation, blocks)})
            return 0
    final = build_record(session_id, invocation, view, evaluation, prior, "INCOMPLETE")
    write_record(base, session_id, final)
    if view and view.get("bound"):
        try:
            from scripts import ctxstore
            ctxstore.write_artifact_confined(base, view["run_id"], RUN_ARTIFACT, final)
        except (OSError, ValueError):
            pass
    _emit({"systemMessage": release_message(invocation, evaluation)})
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
