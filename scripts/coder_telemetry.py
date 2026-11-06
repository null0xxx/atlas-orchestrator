"""atlas-orchestrator coder_telemetry — coder self-verification telemetry in hooks.jsonl.

Ticket #25. When CODED completes (initial implementation and every REFINE re-entry),
the root orchestrator records ONE `coder_self_verify` event in the run's canonical
event log (`.atlas/<run_id>/hooks.jsonl`, via ``ctxevents``).

Invariants this module exists to keep:

* **Advisory only.** Nothing here is read by ``verdict.gate``, ``verdict.merge``,
  ``merged_critic.json``, or the REFINE decision. Telemetry presence, absence, or
  corruption cannot change a run's outcome. Every entry point is fail-open: it
  writes at most a diagnostic to stderr and never raises into the orchestrator.
* **Root attestation, coder claims demarcated.** ``run_id``, ``stage``, ``pass`` and
  ``source`` are stamped by the root — ``pass`` is read from the on-disk ledger
  (``ctxstore.get_refine_passes``), never from the coder's text — while every
  coder-supplied value is confined to a ``reported_*`` key.
* **stdlib only.** The parser never imports YAML (or any other third-party
  package). A fence body is accepted as JSON or as a flat ``key: value`` subset of
  YAML; anything else degrades to ``None`` fields instead of guessing.
* **Untrusted text is DATA.** The coder response is parsed, never executed, and a
  linear line scan replaces the backtracking fence regex so hostile model output
  cannot turn parsing into quadratic work.

The event file is ``hooks.jsonl`` (the telemetry log), NEVER ``log.jsonl``: the
append-only ledger and the monotonic refine-pass counter stay untouched.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import ctxevents, ctxstore

# A coder response is model output: bound the scan so an adversarial or runaway
# report cannot make the advisory parser expensive. Anything past the cap is
# simply not examined (the fence either fits or the fields stay null — fail-open).
_MAX_TEXT_CHARS = 4 * 1024 * 1024

# An opening fence line: at least three of the same ` or ~, then an info string.
_FENCE_OPEN_RE = re.compile(r"\A([`~])\1{2,}[ \t]*(.*)\Z")
# A closing fence line: at least three of the same character and nothing else.
_FENCE_CLOSE_RE = re.compile(r"\A([`~])\1{2,}[ \t]*\Z")
# One flat `key: value` line of the accepted YAML subset.
_KEY_LINE_RE = re.compile(r"\A([A-Za-z_][A-Za-z0-9_]*)[ \t]*:[ \t]*(.*)\Z")
# The existing role-file STATUS contract (COMPLETE / INCOMPLETE).
_STATUS_RE = re.compile(r"\bSTATUS[ \t]*:[ \t]*(COMPLETE|INCOMPLETE)\b", re.IGNORECASE)

_SELF_CHECK_INFO = "self-check"
_NULL_LITERALS = frozenset({"null", "Null", "NULL", "~"})
_TRUE_LITERALS = frozenset({"true", "True", "TRUE"})
_FALSE_LITERALS = frozenset({"false", "False", "FALSE"})


def _extract_self_check_block(text: str) -> str | None:
    """Return the body of the first ```self-check fence, or None when absent/unclosed.

    A single forward pass over the lines: opening fence, matching closing fence of
    the same character and at least the same length. No backtracking.
    """
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        stripped = raw.strip()
        opened = _FENCE_OPEN_RE.match(stripped)
        if opened is None:
            continue
        fence_char, info = opened.group(1), opened.group(2)
        if info != _SELF_CHECK_INFO and not info.startswith(_SELF_CHECK_INFO + " "):
            continue
        open_len = len(stripped) - len(stripped.lstrip(fence_char))
        for j in range(i + 1, len(lines)):
            candidate = lines[j].strip()
            closed = _FENCE_CLOSE_RE.match(candidate)
            if closed is None or closed.group(1) != fence_char:
                continue
            close_len = len(candidate) - len(candidate.lstrip(fence_char))
            if close_len >= open_len:
                return "\n".join(lines[i + 1:j])
        # An opening fence with no matching close is not a claim block. Do not
        # consume the rest of the document looking for a later fence.
        return None
    return None


def _scalar(value: str) -> str | bool | None:
    """Resolve one flat-subset scalar (quoted string, null, bool, or bare text)."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if value in _NULL_LITERALS:
        return None
    if value in _TRUE_LITERALS:
        return True
    if value in _FALSE_LITERALS:
        return False
    return value


def _parse_block(block: str) -> dict | None:
    """Parse a fence body as a JSON object or a flat YAML mapping; None if neither.

    The YAML subset is deliberately strict: flat ``key: value`` lines only. A body
    that is not wholly representable (flow collections, unbalanced brackets, nested
    structures) is rejected as a unit rather than half-parsed into a plausible lie.
    """
    try:
        parsed = json.loads(block)
    except (json.JSONDecodeError, ValueError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed

    data: dict[str, object] = {}
    for raw in block.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        matched = _KEY_LINE_RE.match(line)
        if matched is None:
            return None
        value = matched.group(2).strip()
        if not value:
            data[matched.group(1)] = None
            continue
        # A value that starts with `[` or `{` is flow-style JSON/YAML (or corrupted
        # syntax), which this flat subset deliberately does not guess at.
        if value[0] in "[{":
            return None
        data[matched.group(1)] = _scalar(value)
    return data or None


def _as_text(value) -> str | None:
    """Coerce an arbitrary JSON value to stripped text, or None."""
    if value is None:
        return None
    try:
        return str(value).strip()
    except Exception:  # pragma: no cover - str() on a model-supplied scalar
        return None


def _coerce_exit_code(value) -> int | None:
    """Return an integer exit code, else None (bools are NOT integers here)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            return int(value.strip())
        except (TypeError, ValueError):
            return None
    return None


def parse_self_check(text, status: str | None = None) -> dict:
    """Extract the coder's self-check claim fail-open.

    Returns ``reported_command`` / ``reported_cwd`` / ``reported_exit_code`` /
    ``reported_status``; every missing, malformed, or unparseable value is ``None``.
    An explicit ``status`` (the root's reading of the return line) wins over
    anything inside the fence. This function never raises.
    """
    result: dict[str, str | int | None] = {
        "reported_command": None,
        "reported_cwd": None,
        "reported_exit_code": None,
        "reported_status": None,
    }
    try:
        if status is not None:
            result["reported_status"] = _as_text(status) or None
        if text is None:
            return result
        if not isinstance(text, str):
            text = str(text)
        text = text[:_MAX_TEXT_CHARS]

        if result["reported_status"] is None:
            matched_status = _STATUS_RE.search(text)
            if matched_status is not None:
                result["reported_status"] = matched_status.group(1).upper()

        block = _extract_self_check_block(text)
        if block is None:
            return result
        data = _parse_block(block)
        if not isinstance(data, dict):
            return result

        result["reported_command"] = _as_text(data.get("command"))
        result["reported_cwd"] = _as_text(data.get("cwd"))
        if result["reported_status"] is None:
            result["reported_status"] = _as_text(data.get("status"))
        result["reported_exit_code"] = _coerce_exit_code(data.get("exit_code"))
    except Exception:
        # Fail-open is the contract: a parser bug must never abort a CODED stage.
        pass
    return result


def _confined_run_dir(base: str, run_id) -> pathlib.Path | None:
    """Return the run directory for ``run_id`` when it is a safe RELATIVE key, else None.

    A root run id is a single component, but an atlas-weave task sub-run is the
    hierarchical ``<session>/tasks/<node_id>`` (see ``resume.is_task_subrun``), so a
    flat-name check would silently drop every weave sub-run's telemetry. What is
    rejected is traversing OUT of the run base: absolute paths and any ``.``/``..``
    component. The safety check is lexical; the accepted key is then resolved by
    the ledger (``ctxstore.run_dir``), which maps a session handle to its active
    run through the validated session pointer (A1).
    """
    text = str(run_id)
    if not text:
        return None
    rel = pathlib.PurePosixPath(text)
    if rel.is_absolute():
        return None
    if any(part in ("", ".", "..") for part in rel.parts):
        return None
    return pathlib.Path(ctxstore.run_dir(base, text))


def record_coder_self_verify(
    base: str,
    run_id: str,
    coder_output,
    status: str | None = None,
    ts: str | None = None,
) -> dict:
    """Append ONE root-attested ``coder_self_verify`` event; return its payload.

    Fail-open by construction: an unsafe run id, an unreadable ledger, an invalid
    run directory, or a write failure is reported on stderr and returns ``{}`` —
    the CODED stage continues and the verification gate is never consulted.
    The returned dict is empty exactly when no event was written.
    """
    try:
        run_dir = _confined_run_dir(base, run_id)
        if run_dir is None:
            sys.stderr.write(f"coder_telemetry: refusing unsafe run_id: {run_id!r}\n")
            return {}
        # The authoritative pass MUST come from the ledger. If it cannot be read we
        # skip the event rather than stamp a pass number we cannot attest.
        authoritative_pass = ctxstore.get_refine_passes(base, run_id)
        parsed = parse_self_check(coder_output, status=status)
        payload = {
            "run_id": str(run_id),
            "stage": "CODED",
            "pass": authoritative_pass,
            "source": "coder_self_report",
            "reported_status": parsed["reported_status"],
            "reported_cwd": parsed["reported_cwd"],
            "reported_exit_code": parsed["reported_exit_code"],
            "reported_command": parsed["reported_command"],
        }
        ctxevents.record(str(run_dir), "coder_self_verify", payload, ts=ts)
        return payload
    except Exception as exc:
        sys.stderr.write(f"coder_telemetry: advisory event not recorded: {exc}\n")
        return {}


def main(argv: list[str] | None = None) -> int:
    """CLI seam: ``record --base .atlas --run-id <id> [--coder-output[-file] …]``.

    Always returns 0 for a telemetry failure — the orchestrator may also append
    ``|| true``, but this process must not turn advisory logging into a gate.
    """
    parser = argparse.ArgumentParser(
        prog="coder_telemetry",
        description="Append an advisory coder_self_verify event to a run's hooks.jsonl.",
    )
    # `record` is the sole verb; accept it as an OPTIONAL leading token so both the
    # documented `coder_telemetry record ...` form and the bare `coder_telemetry
    # --run-id ...` seam (used by the in-process tests) drive the same append.
    parser.add_argument("cmd", nargs="?", default="record", choices=["record"],
                        help="the telemetry verb (only 'record')")
    parser.add_argument("--base", default=".atlas", help="the .atlas/ base directory")
    parser.add_argument("--run-id", required=True, help="the root-owned run id")
    parser.add_argument("--status", default=None, help="coder's reported STATUS (optional)")
    parser.add_argument("--coder-output", default=None, help="the coder response text")
    parser.add_argument("--coder-output-file", default=None,
                        help="a file holding the coder response (wins over --coder-output)")
    parser.add_argument("--ts", default=None, help="optional telemetry stamp")
    args = parser.parse_args(argv)

    coder_text = args.coder_output or ""
    if args.coder_output_file:
        try:
            p = pathlib.Path(args.coder_output_file)
            if p.is_file():
                # errors="replace": arbitrary bytes are DATA, never a decode abort.
                coder_text = p.read_text(encoding="utf-8", errors="replace")[:_MAX_TEXT_CHARS]
            else:
                sys.stderr.write(
                    f"coder_telemetry: coder output file is not a file: {args.coder_output_file}\n")
                coder_text = ""
        except Exception as exc:
            sys.stderr.write(f"coder_telemetry: could not read coder output file: {exc}\n")
            coder_text = ""

    try:
        payload = record_coder_self_verify(
            base=args.base,
            run_id=args.run_id,
            coder_output=coder_text,
            status=args.status,
            ts=args.ts,
        )
        if payload:
            sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception as exc:  # pragma: no cover - record_coder_self_verify is fail-open
        sys.stderr.write(f"coder_telemetry: advisory event not recorded: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
