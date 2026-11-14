"""Per-run role dispatch records -- who did what, on which model (A7, #35).

A host that dispatches Atlas roles as native subagents (Antigravity's
``invoke_subagent``) gives each dispatch its own id at the moment it is made. The
orchestrator records one entry per dispatch, immediately after the host returns
that id, so "the scout grounded this run on model X" is read from primary
evidence on disk instead of being asserted at OUTPUT.

Record shape (one element of ``<run dir>/dispatches.json``, a JSON list)::

    {"seq": 1, "role": "context-scout", "model": "flash", "tier": "flash",
     "tier_source": "host-requested-tier", "model_id": "unavailable",
     "model_id_reason": "host exposes only requested tier, not resolved concrete model ID",
     "dispatch_id": "6447da33-...", "host": "antigravity", "stage": "GROUNDED"}

Invariants:

- ``role`` is one of the seven shipped roles; ``host`` is a known host name;
  ``dispatch_id`` is a single safe token (the host's own id, never invented);
  ``tier`` is the host-exposed tier and ``tier_source`` its source (for Antigravity,
  ``"host-requested-tier"``); ``model_id`` is the concrete resolved model ID or
  ``"unavailable"`` with a non-empty ``model_id_reason``. Requesting a tier
  (``flash``, ``pro``, ``inherit``) never counts as proof of concrete model
  execution and is rejected as ``model_id``. Anything invalid raises ``ValueError``
  and writes nothing.
- A dispatch id is recorded at most once per run.
- ``stage`` is read from the run's own ``state.json`` (``current_state``), never
  supplied by the caller.
- Writes go through ``ctxstore.write_artifact_confined`` (no traversal, no
  symlinked component, atomic replace); the run is addressed by run id or session
  handle exactly like every other ``ctxstore`` call.
- A record file that is not a JSON list of objects fails closed (``ValueError``)
  on read and on append.

- ``source`` says where ``dispatch_id`` came from: ``"host"`` (the id the host returned
  for the dispatch -- Antigravity's ``conversationId``; the default, as before) or
  ``"root-assigned"`` (the host returned none the root could see, so the id is the
  root's own, by one rule per role -- :func:`assigned_id_ok`: ``scout-grounded-<n>``,
  ``coder-pass-<n>``, ``critic-<spec|standards|security>-pass-<n>``, and for the one sanctioned
  critic re-dispatch of a pass ``critic-<axis>-pass-<n>-retry-1``). Every record of a
  role with such a rule carries ``assigned_id`` (refused otherwise): a root-assigned
  record's ``dispatch_id`` IS it; a host record names the one it stands for. It is the
  join key to every activation record's ``details.assigned_id``. The weave-only roles
  (``planner``, ``integration-critic``) have no rule and are out of the B10 scope.
- Every host records: the SKILL runs the same ``record`` command at every role
  dispatch. Without ``--model`` the CLI resolves the REQUESTED model from the shipped
  role definition (:func:`requested_model`) and records ``model_id: "unavailable"`` --
  the root sees what it asked for, never what the host resolved.
- A critic re-dispatch (the SKILL sanctions exactly ONE per critic per pass) is its own
  dispatch with its own record, ``assigned_id`` = :func:`critic_retry_id` of the original
  (``record --assign --retry``, or ``--assigned-id`` in that form). A critic record is
  refused (``ValueError``, nothing written) when a record of the same role already joins
  its ``assigned_id`` -- a second original or a second retry of the pass, whatever its
  host id -- and a retry is refused unless a record of the same role joins the original
  id: ``-retry-1`` is exact, so a pass records at most one original and one retry per
  critic. The original's record is never touched. (Coder and scout ids are unchanged.) A judge binds the retry record to the next host call
  of that role after the call the original stands for.

In-flight dispatches and completion (#69 d):

- On a host whose ``Agent`` tool has no ``run_in_background`` parameter every dispatch
  returns at once and the role's result arrives later as a notification, so the root
  has to end its turn while the role works. ``record --in-flight --host-task-id ID``
  writes the normal record plus ``state: "in_flight"``, the host's task id (the
  ``agentId`` the launch result names; REQUIRED, because the Stop hook defers only for
  a launch its transcript shows under that id) and a ``lease_deadline`` (``now +
  lease``, the deadline rule of the weave scheduler's ``leaseclock.stamp``, with the
  caller's ``now``; :data:`DEFAULT_LEASE_S` unless ``--lease-s`` names another lease in
  ``(0, MAX_LEASE_S]``). :func:`complete` records ``state: "completed"`` on that same
  record, joined by its ``assigned_id`` (or its ``dispatch_id``), with the optional
  ``duration_s`` / ``input_tokens`` / ``output_tokens`` / ``total_tokens`` the host
  reported. Completion happens once: a second ``complete`` is a no-op that says so and
  rewrites nothing. A record with no ``state`` is a completed dispatch, so every record
  written before #69 keeps its meaning, and ``complete`` may add the host's numbers to
  one (a foreground critic dispatch).
- Every refusal rule above applies to an in-flight record unchanged. There is no way
  to extend a lease: ``complete`` never touches ``lease_deadline`` and nothing else
  rewrites it.
- :func:`lease_live` is the one in-flight predicate (pure, injected ``now``): ``state``
  exactly ``"in_flight"``, a known role, a safe dispatch id, and a finite numeric
  ``lease_deadline`` with ``now < lease_deadline <= now + MAX_LEASE_S``. Every other
  shape is NOT in flight. :func:`honoured_in_flight` adds the record rules back on the
  READ side (the file is plain JSON on disk and anyone with write access to the run
  directory can edit it): the role's assigned-id form, a dispatch id that occurs once in
  the file, a safe ``host_task_id``, and ``stage`` equal to the run's current stage.
- ABUSE BOUND, stated as what it is. The record file (:data:`ARTIFACT`) sits inside
  ``.atlas/``, which is inside the interactive coder's writable root, and the target's
  build runs with a writable cwd -- so the root, the coder or the build can write an
  in-flight record. A record alone therefore NEVER defers the Stop hook.
  ``scripts/stop_completeness.py`` honours one only when (1) the session TRANSCRIPT --
  written by the host, not by any tool -- shows, after the atlas invocation, an
  ``Agent`` launch whose host-built result says ``async_launched`` under an ``agentId``
  equal to the record's ``host_task_id`` and shows no completion notification for that
  id after it; and (2) the transcript timestamp of that launch is less than
  :data:`MAX_LEASE_S` old -- while, as for every in-flight record, the record's own lease
  is unexpired (:func:`lease_live`; ``lease_deadline`` defaults to ``now +``
  :data:`DEFAULT_LEASE_S`). Those are the two time bounds; whichever ends first ends the
  deferral, so a root that expects a dispatch to run past :data:`DEFAULT_LEASE_S`
  records it with ``--lease-s`` up to :data:`MAX_LEASE_S`. The launch-age bound is the
  one that holds against tampering, because it is read from host-written evidence: a
  rewritten deadline, a chain of new records or a rewritten session record gain nothing
  past it. There is no cap on an invocation's total deferral -- each pause needs a real
  host launch of its own, and the number of leases a run can mint is NOT bounded by its
  dispatch ids (scout ids grow, host ids are free tokens). A deferral only postpones a
  block; it never makes a run look complete or ``VERIFIED``.

Advisory effort flag (#69 e2): :func:`low_effort` flags a CRITIC record whose recorded
``duration_s`` is below :data:`LOW_EFFORT_MIN_DURATION_S`, or whose stated tokens are
below :data:`LOW_EFFORT_INPUT_FRACTION` of its packet's estimated tokens
(``packet_bytes / BYTES_PER_TOKEN``). ``packet_bytes`` is measured, never claimed:
:func:`record` stores, for a critic, the byte size of the run's captured ``diff.patch``,
which every critic packet carries verbatim -- a LOWER bound on the packet, so the floor
it implies errs towards flagging nothing. The tokens judged are ``input_tokens`` when the
host states them, else ``total_tokens`` (Claude Code's ``<usage>`` states only a total;
a total is an UPPER bound on the input read, so a total below the floor is an input
below it too). It is surfaced at OUTPUT as an informational line and is read by no
gate: ``verdict.merge``/``verdict.gate`` and the ``floorsynth`` synthesizers never import
this module.

The ledger (``log.jsonl``) is not touched: this is an artifact beside it, and
recording is advisory evidence, never a gate input.

CLI (stdlib only)::

    python3 -m scripts.dispatchlog record <base> <key> --role R --model M --dispatch-id D --host H
    python3 -m scripts.dispatchlog record <base> <key> --role R --host H --assign [--dispatch-id D --source host]
    python3 -m scripts.dispatchlog record <base> <key> --role <critic> --host H --assign --retry [...]
    python3 -m scripts.dispatchlog record <base> <key> ... --in-flight --host-task-id ID [--lease-s N]
    python3 -m scripts.dispatchlog complete <base> <key> (--assigned-id ID | --dispatch-id ID)
            [--duration-s X] [--input-tokens N] [--output-tokens N] [--total-tokens N]
    python3 -m scripts.dispatchlog show   <base> <key>
    python3 -m scripts.dispatchlog check  <base> <key> [--require ROLE ...]
    python3 -m scripts.dispatchlog low-effort <base> <key>

``record`` prints ``DISPATCH_RECORDED seq=<n>`` (plus ``state=in_flight assigned_id=<id>
dispatch_id=<id> lease_deadline=<t>`` for an in-flight record); ``complete`` prints
``DISPATCH_COMPLETED seq=<n>`` or ``DISPATCH_ALREADY_COMPLETED seq=<n>``; an invalid
record or completion prints ``DISPATCH_INVALID: <reason>`` on stderr and exits 2.
``check`` exits 1 and lists problems on stderr when a record is incomplete or still in
flight, an id repeats, or a required role has no record. ``low-effort`` prints one
``LOW_EFFORT_CRITIC`` line per flagged critic record (validated tokens and numbers only)
and nothing when there is none.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import re
import stat
import sys
import time

_PLUGIN_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_PLUGIN_ROOT) not in sys.path:  # CLI shim: `python3 scripts/dispatchlog.py ...`
    sys.path.insert(0, str(_PLUGIN_ROOT))

from scripts import ctxstore, frontmatter  # noqa: E402  (path shim precedes this import)

ARTIFACT = "dispatches.json"
ROLES = (
    "code-quality-critic", "context-scout", "correctness-critic", "elite-coder",
    "integration-critic", "planner", "security-critic",
)
HOSTS = ("antigravity", "claude", "codex", "opencode")
TIERS = ("flash", "inherit", "pro")
ANTIGRAVITY_TIER_SOURCE = "host-requested-tier"
ANTIGRAVITY_MODEL_ID_REASON = "host exposes only requested tier, not resolved concrete model ID"
FIELDS = ("seq", "role", "model", "tier", "tier_source", "model_id", "model_id_reason",
          "dispatch_id", "host", "stage", "source")
SOURCES = ("host", "root-assigned")
ROOT_TIER_SOURCE = "role-definition"
ROOT_MODEL_ID_REASON = ("the root sees only the model the role definition requests, not the "
                        "model the host resolved")
#: A record's dispatch state (#69 d). A record with no ``state`` is a completed dispatch.
STATE_IN_FLIGHT, STATE_COMPLETED = "in_flight", "completed"
STATES = (STATE_COMPLETED, STATE_IN_FLIGHT)
#: The in-flight lease: the SKILL's 30-minute subagent estimate by default, and a hard
#: ceiling no lease may exceed -- so no record can defer the Stop hook indefinitely. The
#: default is the weave scheduler's lease (``leaseclock.DEFAULT_TTL_S``; a test pins the
#: two equal) and the deadline is its rule, ``now + lease``. It is not imported, so the
#: runtime closure every host bundle derives from this module's imports stays unchanged.
DEFAULT_LEASE_S = 1800
MAX_LEASE_S = 2 * DEFAULT_LEASE_S
#: Optional per-dispatch numbers a host may report (#69 e2), set by :func:`complete`.
DURATION_FIELD = "duration_s"
COUNT_FIELDS = ("input_tokens", "output_tokens", "total_tokens")
#: The measured lower bound of a critic packet's size, set by :func:`record` (#69 e2):
#: the byte size of the run's captured diff, which every critic packet carries verbatim.
PACKET_BYTES_FIELD, PACKET_SOURCE = "packet_bytes", "diff.patch"
#: The advisory low-effort thresholds: a critic review faster than this many seconds,
#: or stating fewer tokens than this fraction of its packet's estimated tokens
#: (``packet_bytes / BYTES_PER_TOKEN``), is flagged -- never blocked.
LOW_EFFORT_MIN_DURATION_S = 20.0
LOW_EFFORT_INPUT_FRACTION = 0.5
BYTES_PER_TOKEN = 4
# ---------------------------------------------------------------------- declared id rules
# The ONE place every dispatch/activation id rule is declared; activation_contract,
# grounding, review_axis and reproduction all ask this module.

#: Values that name no dispatch (compared case-insensitively). Empty fails the token rule.
PLACEHOLDER_IDS = frozenset({"pending", "none", "null", "unknown", "tbd"})

#: The root's own activities: they are no role dispatch, so their id IS their join key.
#: clarify-root = CLARIFY grilling (root), repro-root = diagnosing-bugs phase 1 (root runner),
#: differential = the red/green verifier (redgreen).
CLARIFY_ROOT_ID, REPRO_ROOT_ID, DIFFERENTIAL_ID = "clarify-root", "repro-root", "differential"
ROOT_OWNED_IDS = frozenset({CLARIFY_ROOT_ID, REPRO_ROOT_ID, DIFFERENTIAL_ID})

#: A refine pass number: 0..9999, no leading zero (one rule for every per-pass id).
_PASS = r"(?:0|[1-9][0-9]{0,3})"
MAX_PASS = 9999
_CODER_PASS_RE = re.compile(r"\Acoder-pass-(" + _PASS + r")\Z")

#: The one sanctioned critic re-dispatch of a pass: exactly one, so the suffix is exact.
RETRY_SUFFIX = "-retry-1"
_CRITIC_ID_RE = re.compile(r"\A(critic-(?:spec|standards|security)-pass-" + _PASS + r")(-retry-1)?\Z")


def _critic_rule(axis: str):
    return re.compile(r"\Acritic-" + axis + r"-pass-" + _PASS + r"(?:-retry-1)?\Z")


#: The root-assigned dispatch id rule, per role (the ids the activation records use).
_ASSIGNED_RE = {
    "context-scout": re.compile(r"\Ascout-grounded-[1-9][0-9]{0,3}\Z"),
    "elite-coder": _CODER_PASS_RE,
    "correctness-critic": _critic_rule("spec"),
    "code-quality-critic": _critic_rule("standards"),
    "security-critic": _critic_rule("security"),
}
ID_RULE_ROLES = frozenset(_ASSIGNED_RE)


def critic_retry_id(original: str) -> str:
    """The id of the one sanctioned re-dispatch of the critic dispatch ``original`` (pure; raises ``ValueError``)."""
    m = _CRITIC_ID_RE.match(original) if isinstance(original, str) else None
    if m is None or m.group(2):
        raise ValueError("not an original critic dispatch id: %r" % (original,))
    return original + RETRY_SUFFIX


def retry_original(assigned_id) -> str | None:
    """The original critic id a ``-retry-1`` id re-dispatches, or ``None`` when it is no retry id (pure)."""
    m = _CRITIC_ID_RE.match(assigned_id) if isinstance(assigned_id, str) else None
    return m.group(1) if m and m.group(2) else None


def is_dispatch_token(value) -> bool:
    """True iff ``value`` is a single safe token that names a dispatch (not a placeholder)."""
    return isinstance(value, str) and bool(_ID_RE.match(value)) and value.lower() not in PLACEHOLDER_IDS


def is_declared_id(value) -> bool:
    """True iff ``value`` is a root-owned id or conforms to some role's root-assigned rule."""
    return isinstance(value, str) and (value in ROOT_OWNED_IDS
                                       or any(rx.match(value) for rx in _ASSIGNED_RE.values()))


def _check_pass(pass_no) -> int:
    if not isinstance(pass_no, int) or isinstance(pass_no, bool) or not 0 <= pass_no <= MAX_PASS:
        raise ValueError("refine pass must be an int in 0..%d: %r" % (MAX_PASS, pass_no))
    return pass_no


def coder_pass_id(pass_no: int) -> str:
    """The root-assigned coder dispatch id of refine pass ``pass_no`` (pure)."""
    return "coder-pass-%d" % _check_pass(pass_no)


def coder_pass_of(assigned_id) -> int:
    """The refine pass a ``coder-pass-<n>`` id names (raises ``ValueError``)."""
    m = _CODER_PASS_RE.match(assigned_id) if isinstance(assigned_id, str) else None
    if m is None:
        raise ValueError("not a coder dispatch id: %r" % (assigned_id,))
    return int(m.group(1))
_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_MODEL_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9 ._:/()+-]{0,127}\Z")


def _validate(role: str, model: str, dispatch_id: str, host: str,
              tier: str, tier_source: str, model_id: str, model_id_reason: str) -> None:
    if role not in ROLES:
        raise ValueError("unknown role %r" % (role,))
    if host not in HOSTS:
        raise ValueError("unknown host %r" % (host,))
    if not is_dispatch_token(dispatch_id):
        raise ValueError("dispatch_id is not a single safe token naming a dispatch: %r" % (dispatch_id,))
    if not isinstance(model, str) or not _MODEL_RE.match(model):
        raise ValueError("model is not a single printable name: %r" % (model,))
    if not isinstance(tier, str) or not _MODEL_RE.match(tier):
        raise ValueError("tier is not a single printable name: %r" % (tier,))
    if not isinstance(tier_source, str) or not _MODEL_RE.match(tier_source):
        raise ValueError("tier_source is not a single printable name: %r" % (tier_source,))
    if not isinstance(model_id, str) or not _MODEL_RE.match(model_id):
        raise ValueError("model_id is not a single printable name: %r" % (model_id,))
    if model_id in TIERS:
        raise ValueError("tier %r is not a concrete model_id; requesting a tier is not proof "
                         "of concrete model execution" % (model_id,))
    if tier_source in (ANTIGRAVITY_TIER_SOURCE, ROOT_TIER_SOURCE) and model_id != "unavailable":
        raise ValueError("tier_source %r requires model_id 'unavailable', got %r"
                         % (tier_source, model_id))
    if model_id == "unavailable":
        if not isinstance(model_id_reason, str) or not model_id_reason.strip() or "\n" in model_id_reason:
            raise ValueError("model_id 'unavailable' requires a non-empty single-line model_id_reason")
    elif not isinstance(model_id_reason, str) or "\n" in model_id_reason:
        raise ValueError("model_id_reason must be a single-line string")


def assigned_id_ok(role: str, assigned_id) -> bool:
    """True iff ``assigned_id`` is the root-assigned dispatch id form for ``role`` (pure)."""
    rx = _ASSIGNED_RE.get(role)
    return bool(rx and isinstance(assigned_id, str) and rx.match(assigned_id))


def _frontmatter_model(path: pathlib.Path) -> str:
    """The ``model:`` of a role file's YAML frontmatter, strictly (raises ``ValueError``).

    The file must open with a complete frontmatter fence (``scripts/frontmatter.py``, the one
    canonical primitive): no closing ``---``, text before the fence, or a ``model:`` only in
    the body all fail closed -- a role definition that cannot be read names no model.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError("unreadable role definition %s: %s" % (path, exc)) from exc
    # parse_fields raises ValueError without a complete leading fence; an absent or empty
    # model is refused by requested_model's own model-name check.
    return frontmatter.parse_fields(text).get("model", "").strip()


def requested_model(host: str, role: str, plugin_root: pathlib.Path | str = _PLUGIN_ROOT) -> str:
    """The model the shipped role definition requests for ``role`` on ``host`` (raises ``ValueError``).

    claude / antigravity: the role file's ``model:`` (``agents/<role>.md`` of that host's
    plugin root); codex: ``runtimes/codex/economy.json``; opencode: role files name no
    model, so the subagent inherits the session's -- ``"inherit"``.
    """
    if role not in ROLES:
        raise ValueError("unknown role %r" % (role,))
    root = pathlib.Path(plugin_root)
    if host in ("claude", "antigravity"):
        model = _frontmatter_model(root / "agents" / ("%s.md" % role))
        if host == "antigravity" and model not in TIERS:
            # a source checkout's agents/ carry the Claude names; the bundle maps them
            try:
                profile = json.loads((root / "references" / "host-profiles" / "antigravity.json")
                                     .read_text(encoding="utf-8"))
                model = profile["agents"]["model_map"].get(model)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                model = None
    elif host == "codex":
        try:
            economy = json.loads((root / "runtimes" / "codex" / "economy.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            economy = {}
        entry = economy.get(role) or economy.get("default") or {}
        model = entry.get("model") if isinstance(entry, dict) else None
    elif host == "opencode":
        model = "inherit"
    else:
        raise ValueError("unknown host %r" % (host,))
    if not isinstance(model, str) or not _MODEL_RE.match(model):
        raise ValueError("no requested model for %s on %s" % (role, host))
    return model


#: The axis (or lens) a critic's root-assigned id names.
_CRITIC_AXIS = {"correctness-critic": "spec", "code-quality-critic": "standards",
                "security-critic": "security"}

#: The roles whose records carry ``packet_bytes`` and that :func:`low_effort` judges
#: (#69 e2): the three critics above plus ``integration-critic``. The integration critic
#: is a reviewer too, so its effort is measured the same way; it is absent from
#: ``_CRITIC_AXIS`` only because it has no axis id and no sanctioned re-dispatch (it is
#: recorded under its host id). Named, never matched by suffix, so a new role joins on
#: purpose.
PACKET_MEASURED_ROLES = (*_CRITIC_AXIS, "integration-critic")


def next_assigned_id(base: str, key: str, role: str, retry: bool = False) -> str:
    """The root-assigned id of ``role``'s next dispatch, derived from the run itself (raises ``ValueError``).

    The coder and the critics are dispatched once per refine pass, so their id names the
    ledger's refine-pass count; the scout is the run's n-th scout dispatch (one retry).
    ``retry`` names the one sanctioned re-dispatch of a critic in the current pass.
    """
    if retry:
        if role not in _CRITIC_AXIS:
            raise ValueError("only a critic has a sanctioned re-dispatch id, not %r" % (role,))
        return critic_retry_id(next_assigned_id(base, key, role))
    if role == "context-scout":
        n = 1 + sum(1 for r in load(base, key) if r.get("role") == "context-scout")
        return "scout-grounded-%d" % n
    passes = _check_pass(ctxstore.get_refine_passes(base, key))
    if role == "elite-coder":
        return coder_pass_id(passes)
    if role in _CRITIC_AXIS:
        return "critic-%s-pass-%d" % (_CRITIC_AXIS[role], passes)
    raise ValueError("no root-assigned dispatch id rule for role %r" % (role,))


def load(base: str, key: str) -> list[dict]:
    """The run's dispatch records, oldest first; ``[]`` when none were made."""
    try:
        data = ctxstore.read_artifact(base, key, ARTIFACT)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise ValueError("unreadable %s: %s" % (ARTIFACT, exc)) from exc
    if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
        raise ValueError("%s is not a JSON list of objects" % ARTIFACT)
    return data


def _is_number(value) -> bool:
    """A finite int/float that is not a bool (pure)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _count(value) -> bool:
    """A non-negative int that is not a bool (pure) -- the token-count rule."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _check_lease(lease_s) -> float:
    if not _is_number(lease_s) or not 0 < lease_s <= MAX_LEASE_S:
        raise ValueError("lease_s must be a number of seconds in (0, %d], got %r" % (MAX_LEASE_S, lease_s))
    return lease_s


def lease_live(rec, now) -> bool:
    """True iff ``rec`` is a dispatch still in flight at ``now`` (pure; never raises).

    Fail closed: anything but ``state == "in_flight"`` with a known role, a safe dispatch
    id and a finite numeric ``lease_deadline`` in ``(now, now + MAX_LEASE_S]`` is NOT in
    flight -- an expired lease (boundary inclusive, as ``leaseclock.expired``), a missing,
    non-numeric or non-finite one, and a deadline beyond the ceiling (a forged lease).
    """
    if not isinstance(rec, dict) or rec.get("state") != STATE_IN_FLIGHT or not _is_number(now):
        return False
    if rec.get("role") not in ROLES or not is_dispatch_token(rec.get("dispatch_id")):
        return False
    deadline = rec.get("lease_deadline")
    return _is_number(deadline) and now < deadline <= now + MAX_LEASE_S


def honoured_in_flight(records, stage, now) -> list[dict]:
    """The in-flight records of one run a reader may honour at ``now`` (pure; never raises).

    The record rules :func:`record` enforces on write, applied again on read, because the
    file is plain JSON that anyone with write access to the run directory can edit. A
    record counts only when :func:`lease_live` accepts it, its ``assigned_id`` has the
    root-assigned form of its role (and a role with no id rule carries none), its
    ``dispatch_id`` occurs exactly once in ``records``, its ``host_task_id`` is a safe
    token, and its ``stage`` is ``stage`` -- the run's current stage. Not a list, or no
    readable stage, honours nothing.
    """
    if not isinstance(records, list) or not isinstance(stage, str) or not stage:
        return []
    ids = [r.get("dispatch_id") for r in records if isinstance(r, dict)]
    out = []
    for rec in records:
        if not lease_live(rec, now) or ids.count(rec["dispatch_id"]) != 1:
            continue
        role, assigned = rec["role"], rec.get("assigned_id")
        if (assigned_id_ok(role, assigned) if role in ID_RULE_ROLES else "assigned_id" not in rec) \
                and is_dispatch_token(rec.get("host_task_id")) and rec.get("stage") == stage:
            out.append(rec)
    return out


def _packet_bytes(base: str, key: str) -> int | None:
    """The byte size of the run's captured diff (:data:`PACKET_SOURCE`), or None.

    Read with ``lstat``: a symlink, a non-regular file or an absent diff measures nothing.
    """
    try:
        st = os.lstat(os.path.join(ctxstore.run_dir(base, key), PACKET_SOURCE))
    except (OSError, ValueError):
        return None
    return st.st_size if stat.S_ISREG(st.st_mode) else None


def record(base: str, key: str, role: str, model: str, dispatch_id: str, host: str,
           *, tier: str | None = None, tier_source: str | None = None,
           model_id: str | None = None, model_id_reason: str | None = None,
           source: str = "host", assigned_id: str | None = None,
           in_flight: bool = False, lease_s=None, host_task_id: str | None = None,
           now=None) -> dict:
    """Validate and append one dispatch record to the run ``key`` resolves to.

    ``in_flight`` (#69 d) adds ``state``, a ``lease_deadline`` of ``now + lease_s``
    (default :data:`DEFAULT_LEASE_S`) and the REQUIRED ``host_task_id`` -- the id the
    host's launch result names, which is what the Stop hook matches in its transcript;
    ``now`` is the caller's clock, never read here. A critic record also stores
    ``packet_bytes``, measured from the run's captured diff (:func:`_packet_bytes`).
    """
    if not in_flight and (lease_s is not None or host_task_id is not None):
        raise ValueError("a lease and a host task id belong to an in-flight record (--in-flight)")
    lease = None
    if in_flight:
        if not _is_number(now):
            raise ValueError("an in-flight record needs the caller's clock (now), got %r" % (now,))
        lease = now + (DEFAULT_LEASE_S if lease_s is None else _check_lease(lease_s))
        if not is_dispatch_token(host_task_id):
            raise ValueError("an in-flight record needs the host's task id of the launch "
                             "(--host-task-id), a single safe token: got %r" % (host_task_id,))
    if source not in SOURCES:
        raise ValueError("source must be one of %s, got %r" % (SOURCES, source))
    if assigned_id is None and role in _ASSIGNED_RE:
        raise ValueError("a %s dispatch must name the root-assigned id it joins (assigned_id)" % role)
    if assigned_id is not None and not assigned_id_ok(role, assigned_id):
        raise ValueError("assigned_id %r is not the root-assigned id form for %s" % (assigned_id, role))
    if source == "root-assigned" and assigned_id != dispatch_id:
        raise ValueError("a root-assigned dispatch_id must be its assigned_id (got %r / %r)"
                         % (dispatch_id, assigned_id))
    resolved_tier = model if tier is None else tier
    is_tier_only = host == "antigravity" or resolved_tier in TIERS
    resolved_tier_source = (ANTIGRAVITY_TIER_SOURCE if is_tier_only else "host-declared") \
        if tier_source is None else tier_source
    resolved_model_id = ("unavailable" if resolved_tier_source == ANTIGRAVITY_TIER_SOURCE else model) \
        if model_id is None else model_id
    resolved_reason = (ANTIGRAVITY_MODEL_ID_REASON if resolved_model_id == "unavailable" else "") \
        if model_id_reason is None else model_id_reason
    _validate(role, model, dispatch_id, host, resolved_tier, resolved_tier_source,
              resolved_model_id, resolved_reason)
    records = load(base, key)
    if any(r.get("dispatch_id") == dispatch_id for r in records):
        raise ValueError("dispatch_id %r is already recorded" % (dispatch_id,))
    if role in _CRITIC_AXIS:
        # one original and one retry per critic per pass: an assigned id joins one record
        joins = [r.get("assigned_id") for r in records if r.get("role") == role]
        if assigned_id in joins:
            raise ValueError("%s dispatch %r is already recorded: one original and one re-dispatch "
                             "per critic per pass" % (role, assigned_id))
        original = retry_original(assigned_id)
        if original is not None and original not in joins:
            raise ValueError("retry %r has no original %s record joining %r" % (assigned_id, role, original))
    stage = ctxstore.get_state(base, key).get("current_state") or ""
    entry = {"seq": len(records) + 1, "role": role, "model": model,
             "tier": resolved_tier, "tier_source": resolved_tier_source,
             "model_id": resolved_model_id, "model_id_reason": resolved_reason,
             "dispatch_id": dispatch_id, "host": host, "stage": stage, "source": source}
    if assigned_id is not None:
        entry["assigned_id"] = assigned_id
    if lease is not None:
        entry["state"], entry["lease_deadline"] = STATE_IN_FLIGHT, lease
        entry["host_task_id"] = host_task_id
    if role in PACKET_MEASURED_ROLES:
        size = _packet_bytes(base, key)
        if size is not None:
            entry[PACKET_BYTES_FIELD] = size
    ctxstore.write_artifact_confined(base, key, ARTIFACT, records + [entry])
    return entry


def _metrics(duration_s, counts: dict) -> dict:
    """The validated optional numbers of one completion (raises ``ValueError``)."""
    out = {}
    if duration_s is not None:
        if not _is_number(duration_s) or duration_s < 0:
            raise ValueError("duration_s must be a non-negative finite number, got %r" % (duration_s,))
        out[DURATION_FIELD] = duration_s
    for name in COUNT_FIELDS:
        value = counts.get(name)
        if value is None:
            continue
        if not _count(value):
            raise ValueError("%s must be a non-negative integer, got %r" % (name, value))
        out[name] = value
    return out


def complete(base: str, key: str, *, assigned_id: str | None = None, dispatch_id: str | None = None,
             duration_s=None, input_tokens=None, output_tokens=None,
             total_tokens=None) -> tuple[dict, bool]:
    """Record the completion of one dispatch; ``(record, changed)`` (raises ``ValueError``).

    The record is named by exactly one of ``assigned_id`` / ``dispatch_id``. Where an
    assigned id joins several records (a coder re-dispatch under host ids), the single
    one still in flight is meant; otherwise it is ambiguous and refused. A record
    already ``completed`` is returned unchanged with ``changed=False``: completion, and
    the numbers it carries, are recorded once. ``lease_deadline`` is never touched.
    """
    if (assigned_id is None) == (dispatch_id is None):
        raise ValueError("name the dispatch by exactly one of assigned_id / dispatch_id")
    metrics = _metrics(duration_s, {"input_tokens": input_tokens, "output_tokens": output_tokens,
                                    "total_tokens": total_tokens})
    field, wanted = ("assigned_id", assigned_id) if assigned_id is not None else ("dispatch_id", dispatch_id)
    records = load(base, key)
    matches = [i for i, r in enumerate(records) if r.get(field) == wanted]
    if not matches:
        raise ValueError("no recorded dispatch has %s %r" % (field, wanted))
    if len(matches) > 1:
        live = [i for i in matches if records[i].get("state") == STATE_IN_FLIGHT]
        if len(live) != 1:
            raise ValueError("%s %r names %d dispatches, %d in flight; name the dispatch_id"
                             % (field, wanted, len(matches), len(live)))
        matches = live
    i = matches[0]
    if records[i].get("state") == STATE_COMPLETED:
        return records[i], False
    if records[i].get("state") not in (None, STATE_IN_FLIGHT):
        # the file is writable by the coder and the build: name the record, never echo its value
        raise ValueError("record %d has an unknown state" % (i + 1))
    entry = dict(records[i], state=STATE_COMPLETED, **metrics)
    ctxstore.write_artifact_confined(base, key, ARTIFACT, records[:i] + [entry] + records[i + 1:])
    return entry, True


def low_effort(rec) -> list[str]:
    """Why a critic review looks implausibly cheap; ``[]`` when it does not (pure, ADVISORY).

    Only a critic record is judged, and only on numbers it actually carries: a missing
    or malformed number is never evidence. The tokens judged are ``input_tokens`` when
    recorded, else ``total_tokens`` (an upper bound on the input read).
    """
    if not isinstance(rec, dict) or rec.get("role") not in PACKET_MEASURED_ROLES:
        return []
    reasons = []
    duration = rec.get(DURATION_FIELD)
    if _is_number(duration) and 0 <= duration < LOW_EFFORT_MIN_DURATION_S:
        reasons.append("duration_s=%g<%g" % (duration, LOW_EFFORT_MIN_DURATION_S))
    size = rec.get(PACKET_BYTES_FIELD)
    name = next((n for n in ("input_tokens", "total_tokens") if _count(rec.get(n))), None)
    if name is not None and _count(size):
        floor = LOW_EFFORT_INPUT_FRACTION * size / BYTES_PER_TOKEN
        if rec[name] < floor:
            reasons.append("%s=%d<%g(packet_bytes=%d)" % (name, rec[name], floor, size))
    return reasons


def check(records: list[dict], required_roles=()) -> list[str]:
    """Problems with a list of records (pure); ``[]`` means complete."""
    problems: list[str] = []
    seen: set[str] = set()
    for i, rec in enumerate(records, start=1):
        for field in ("role", "model", "tier", "tier_source", "model_id", "dispatch_id"):
            if not isinstance(rec.get(field), str) or not rec.get(field):
                problems.append("record %d: missing %s" % (i, field))
        mid = rec.get("model_id")
        if isinstance(mid, str) and mid in TIERS:
            problems.append("record %d: tier %r recorded as concrete model_id "
                            "(requesting a tier is not proof of concrete model execution)" % (i, mid))
        if rec.get("tier_source") == ANTIGRAVITY_TIER_SOURCE and mid != "unavailable":
            problems.append("record %d: tier_source %r requires model_id 'unavailable', got %r"
                            % (i, ANTIGRAVITY_TIER_SOURCE, mid))
        if mid == "unavailable":
            reason = rec.get("model_id_reason")
            if not isinstance(reason, str) or not reason.strip():
                problems.append("record %d: model_id is 'unavailable' without model_id_reason" % i)
        if rec.get("role") in _ASSIGNED_RE and not rec.get("assigned_id"):
            problems.append("record %d: no assigned_id for %s" % (i, rec.get("role")))
        if "source" in rec and rec["source"] not in SOURCES:
            problems.append("record %d: unknown source %r" % (i, rec["source"]))
        if "state" in rec and rec["state"] not in STATES:
            problems.append("record %d: unknown state" % i)
        elif rec.get("state") == STATE_IN_FLIGHT:
            problems.append("record %d: dispatch %r still in flight (no completion recorded)"
                            % (i, rec.get("assigned_id") or rec.get("dispatch_id")))
        did = rec.get("dispatch_id")
        if isinstance(did, str) and did:
            if did in seen:
                problems.append("record %d: duplicate dispatch_id %s" % (i, did))
            seen.add(did)
    roles = {r.get("role") for r in records}
    for role in required_roles:
        if role not in roles:
            problems.append("no dispatch recorded for role %s" % role)
    return problems


def _parse_number(text, flag: str, kind):
    """``None``, or ``text`` as ``kind`` (raises ``ValueError`` naming ``flag``)."""
    if text is None:
        return None
    try:
        return kind(text)
    except ValueError:
        raise ValueError("%s must be %s, got %r"
                         % (flag, "an integer" if kind is int else "a number", text)) from None


def _low_effort_line(rec: dict, reasons: list[str]) -> str:
    """One advisory line of trusted tokens only: a known role, a safe id, validated numbers."""
    ident = rec.get("assigned_id")
    return "LOW_EFFORT_CRITIC role=%s assigned_id=%s %s" % (
        rec["role"], ident if is_dispatch_token(ident) else "-", " ".join(reasons))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="dispatchlog", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="append one dispatch record")
    for name in ("base", "key"):
        r.add_argument(name)
    r.add_argument("--role", required=True)
    r.add_argument("--model", default=None)
    r.add_argument("--tier", default=None)
    r.add_argument("--tier-source", default=None)
    r.add_argument("--model-id", default=None)
    r.add_argument("--model-id-reason", default=None)
    r.add_argument("--dispatch-id", default=None)
    r.add_argument("--assign", action="store_true",
                   help="derive the root-assigned id from the run; it is the dispatch id unless "
                        "--dispatch-id names the host's own (--source host)")
    r.add_argument("--retry", action="store_true",
                   help="with --assign: the one sanctioned re-dispatch of a critic in this pass")
    r.add_argument("--host", required=True)
    r.add_argument("--source", default="host", choices=SOURCES)
    r.add_argument("--assigned-id", default=None)
    r.add_argument("--in-flight", action="store_true",
                   help="the dispatch returned before its result: record it in flight under a lease")
    r.add_argument("--lease-s", default=None, help="with --in-flight: lease seconds, at most %d "
                   "(default %d)" % (MAX_LEASE_S, DEFAULT_LEASE_S))
    r.add_argument("--host-task-id", default=None,
                   help="required with --in-flight: the task id the host's launch result names")
    c = sub.add_parser("complete", help="record the completion of one recorded dispatch")
    for name in ("base", "key"):
        c.add_argument(name)
    c.add_argument("--assigned-id", default=None)
    c.add_argument("--dispatch-id", default=None)
    for name in ("--duration-s", "--input-tokens", "--output-tokens", "--total-tokens"):
        c.add_argument(name, default=None)
    for name in ("show", "check", "low-effort"):
        p = sub.add_parser(name)
        p.add_argument("base")
        p.add_argument("key")
        if name == "check":
            p.add_argument("--require", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        if args.cmd == "complete":
            entry, changed = complete(
                args.base, args.key, assigned_id=args.assigned_id, dispatch_id=args.dispatch_id,
                duration_s=_parse_number(args.duration_s, "--duration-s", float),
                input_tokens=_parse_number(args.input_tokens, "--input-tokens", int),
                output_tokens=_parse_number(args.output_tokens, "--output-tokens", int),
                total_tokens=_parse_number(args.total_tokens, "--total-tokens", int))
            sys.stdout.write("%s seq=%d\n" % ("DISPATCH_COMPLETED" if changed else
                                              "DISPATCH_ALREADY_COMPLETED", entry["seq"]))
            return 0
        if args.cmd == "record":
            assigned, did, source = args.assigned_id, args.dispatch_id, args.source
            if args.retry and not args.assign:
                raise ValueError("--retry derives the retry id and needs --assign")
            if args.assign:
                if assigned is not None:
                    raise ValueError("--assign derives --assigned-id; pass one or the other")
                assigned = next_assigned_id(args.base, args.key, args.role, retry=args.retry)
                if did is None:
                    did, source = assigned, "root-assigned"
            if did is None:
                raise ValueError("--dispatch-id is required without --assign")
            extra = {}
            if args.model is None and args.tier is None:
                # the requested model, from the shipped role definition (never a guess)
                model = requested_model(args.host, args.role)
                if args.host != "antigravity":
                    extra = {"tier_source": ROOT_TIER_SOURCE, "model_id": "unavailable",
                             "model_id_reason": ROOT_MODEL_ID_REASON}
            else:
                model = args.model if args.model is not None else (args.tier or "")
            entry = record(args.base, args.key, args.role, model, did, args.host,
                           tier=args.tier, tier_source=extra.get("tier_source", args.tier_source),
                           model_id=extra.get("model_id", args.model_id),
                           model_id_reason=extra.get("model_id_reason", args.model_id_reason),
                           source=source, assigned_id=assigned, in_flight=args.in_flight,
                           lease_s=_parse_number(args.lease_s, "--lease-s", float),
                           host_task_id=args.host_task_id,
                           now=time.time() if args.in_flight else None)
            # the ids `complete` joins on, so the root never has to derive them again
            tail = (" state=%s assigned_id=%s dispatch_id=%s lease_deadline=%d"
                    % (STATE_IN_FLIGHT, entry.get("assigned_id") or "-", entry["dispatch_id"],
                       entry["lease_deadline"]) if args.in_flight else "")
            sys.stdout.write("DISPATCH_RECORDED seq=%d%s\n" % (entry["seq"], tail))
            return 0
        records = load(args.base, args.key)
    except (ValueError, OSError) as exc:
        sys.stderr.write("DISPATCH_INVALID: %s\n" % exc)
        return 2
    if args.cmd == "show":
        sys.stdout.write(json.dumps(records, indent=2, sort_keys=True) + "\n")
        return 0
    if args.cmd == "low-effort":
        for rec in records:
            reasons = low_effort(rec)
            if reasons:
                sys.stdout.write(_low_effort_line(rec, reasons) + "\n")
        return 0
    problems = check(records, args.require)
    if problems:
        sys.stderr.write("DISPATCH_INCOMPLETE:\n  " + "\n  ".join(problems) + "\n")
        return 1
    sys.stdout.write("DISPATCH_COMPLETE records=%d\n" % len(records))
    return 0


if __name__ == "__main__":
    sys.exit(main())
