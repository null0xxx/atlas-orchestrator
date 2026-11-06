"""Per-run role dispatch records -- who did what, on which model (A7, #35).

A host that dispatches Atlas roles as native subagents (Antigravity's
``invoke_subagent``) gives each dispatch its own id at the moment it is made. The
orchestrator records one entry per dispatch, immediately after the host returns
that id, so "the scout grounded this run on model X" is read from primary
evidence on disk instead of being asserted at OUTPUT.

Record shape (one element of ``<run dir>/dispatches.json``, a JSON list)::

    {"seq": 1, "role": "context-scout", "model": "flash",
     "dispatch_id": "6447da33-...", "host": "antigravity", "stage": "GROUNDED"}

Invariants:

- ``role`` is one of the seven shipped roles; ``host`` is a known host name;
  ``dispatch_id`` is a single safe token (the host's own id, never invented);
  ``model`` is the model the dispatch actually ran on, as the host named it, a
  single printable line. Anything else raises ``ValueError`` and writes nothing.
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
FIELDS = ("seq", "role", "model", "dispatch_id", "host", "stage")
_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_MODEL_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9 ._:/()+-]{0,127}\Z")


def _validate(role: str, model: str, dispatch_id: str, host: str) -> None:
    if role not in ROLES:
        raise ValueError("unknown role %r" % (role,))
    if host not in HOSTS:
        raise ValueError("unknown host %r" % (host,))
    if not isinstance(dispatch_id, str) or not _ID_RE.match(dispatch_id):
        raise ValueError("dispatch_id is not a single safe token: %r" % (dispatch_id,))
    if not isinstance(model, str) or not _MODEL_RE.match(model):
        raise ValueError("model is not a single printable name: %r" % (model,))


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


def record(base: str, key: str, role: str, model: str, dispatch_id: str, host: str) -> dict:
    """Validate and append one dispatch record to the run ``key`` resolves to."""
    _validate(role, model, dispatch_id, host)
    records = load(base, key)
    if any(r.get("dispatch_id") == dispatch_id for r in records):
        raise ValueError("dispatch_id %r is already recorded" % (dispatch_id,))
    stage = ctxstore.get_state(base, key).get("current_state") or ""
    entry = {"seq": len(records) + 1, "role": role, "model": model,
             "dispatch_id": dispatch_id, "host": host, "stage": stage}
    ctxstore.write_artifact_confined(base, key, ARTIFACT, records + [entry])
    return entry


def check(records: list[dict], required_roles=()) -> list[str]:
    """Problems with a list of records (pure); ``[]`` means complete."""
    problems: list[str] = []
    seen: set[str] = set()
    for i, rec in enumerate(records, start=1):
        for field in ("role", "model", "dispatch_id"):
            if not isinstance(rec.get(field), str) or not rec.get(field):
                problems.append("record %d: missing %s" % (i, field))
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
    r.add_argument("--model", required=True)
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
            entry = record(args.base, args.key, args.role, args.model, args.dispatch_id, args.host)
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
