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

The ledger (``log.jsonl``) is not touched: this is an artifact beside it, and
recording is advisory evidence, never a gate input.

CLI (stdlib only)::

    python3 -m scripts.dispatchlog record <base> <key> --role R --model M --dispatch-id D --host H
    python3 -m scripts.dispatchlog record <base> <key> --role R --host H --assign [--dispatch-id D --source host]
    python3 -m scripts.dispatchlog record <base> <key> --role <critic> --host H --assign --retry [...]
    python3 -m scripts.dispatchlog show   <base> <key>
    python3 -m scripts.dispatchlog check  <base> <key> [--require ROLE ...]

``record`` prints ``DISPATCH_RECORDED seq=<n>``; an invalid record prints
``DISPATCH_INVALID: <reason>`` on stderr and exits 2. ``check`` exits 1 and lists
problems on stderr when a record is incomplete, an id repeats, or a required role
has no record.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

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


def record(base: str, key: str, role: str, model: str, dispatch_id: str, host: str,
           *, tier: str | None = None, tier_source: str | None = None,
           model_id: str | None = None, model_id_reason: str | None = None,
           source: str = "host", assigned_id: str | None = None) -> dict:
    """Validate and append one dispatch record to the run ``key`` resolves to."""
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
    ctxstore.write_artifact_confined(base, key, ARTIFACT, records + [entry])
    return entry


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
    for name in ("show", "check"):
        p = sub.add_parser(name)
        p.add_argument("base")
        p.add_argument("key")
        if name == "check":
            p.add_argument("--require", action="append", default=[])
    args = parser.parse_args(argv)
    try:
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
                           source=source, assigned_id=assigned)
            sys.stdout.write("DISPATCH_RECORDED seq=%d\n" % entry["seq"])
            return 0
        records = load(args.base, args.key)
    except (ValueError, OSError) as exc:
        sys.stderr.write("DISPATCH_INVALID: %s\n" % exc)
        return 2
    if args.cmd == "show":
        sys.stdout.write(json.dumps(records, indent=2, sort_keys=True) + "\n")
        return 0
    problems = check(records, args.require)
    if problems:
        sys.stderr.write("DISPATCH_INCOMPLETE:\n  " + "\n  ".join(problems) + "\n")
        return 1
    sys.stdout.write("DISPATCH_COMPLETE records=%d\n" % len(records))
    return 0


if __name__ == "__main__":
    sys.exit(main())
