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

The ledger (``log.jsonl``) is not touched: this is an artifact beside it, and
recording is advisory evidence, never a gate input.

CLI (stdlib only)::

    python3 -m scripts.dispatchlog record <base> <key> --role R --model M --dispatch-id D --host H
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

from scripts import ctxstore  # noqa: E402  (path shim precedes this import)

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
          "dispatch_id", "host", "stage")
_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_MODEL_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9 ._:/()+-]{0,127}\Z")


def _validate(role: str, model: str, dispatch_id: str, host: str,
              tier: str, tier_source: str, model_id: str, model_id_reason: str) -> None:
    if role not in ROLES:
        raise ValueError("unknown role %r" % (role,))
    if host not in HOSTS:
        raise ValueError("unknown host %r" % (host,))
    if not isinstance(dispatch_id, str) or not _ID_RE.match(dispatch_id):
        raise ValueError("dispatch_id is not a single safe token: %r" % (dispatch_id,))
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
    if tier_source == ANTIGRAVITY_TIER_SOURCE and model_id != "unavailable":
        raise ValueError("tier_source %r requires model_id 'unavailable', got %r"
                         % (tier_source, model_id))
    if model_id == "unavailable":
        if not isinstance(model_id_reason, str) or not model_id_reason.strip() or "\n" in model_id_reason:
            raise ValueError("model_id 'unavailable' requires a non-empty single-line model_id_reason")
    elif not isinstance(model_id_reason, str) or "\n" in model_id_reason:
        raise ValueError("model_id_reason must be a single-line string")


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
           model_id: str | None = None, model_id_reason: str | None = None) -> dict:
    """Validate and append one dispatch record to the run ``key`` resolves to."""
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
    stage = ctxstore.get_state(base, key).get("current_state") or ""
    entry = {"seq": len(records) + 1, "role": role, "model": model,
             "tier": resolved_tier, "tier_source": resolved_tier_source,
             "model_id": resolved_model_id, "model_id_reason": resolved_reason,
             "dispatch_id": dispatch_id, "host": host, "stage": stage}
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
    r.add_argument("--dispatch-id", required=True)
    r.add_argument("--host", required=True)
    for name in ("show", "check"):
        p = sub.add_parser(name)
        p.add_argument("base")
        p.add_argument("key")
        if name == "check":
            p.add_argument("--require", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        if args.cmd == "record":
            model = args.model if args.model is not None else (args.tier or "")
            entry = record(args.base, args.key, args.role, model, args.dispatch_id, args.host,
                           tier=args.tier, tier_source=args.tier_source,
                           model_id=args.model_id, model_id_reason=args.model_id_reason)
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
