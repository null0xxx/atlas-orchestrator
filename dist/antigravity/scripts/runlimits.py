"""Per-run limits for lens 5's ``verify_cmd``: the memory cap and the wall-clock budget (#67 c).

THE DEFECT. The two limits ``runcheck`` runs the target's ``verify_cmd`` under were
module constants only (2048 MB resident memory, 1500 s wall clock). A suite that
honestly needs more memory than that was killed at the cap on every pass, and no
packet field could say otherwise; a suite known to finish in a minute could not be
given a shorter budget either.

WHAT THIS MODULE IS. The one PURE place that knows the two optional task-packet
fields, ``mem_limit_mb`` and ``timeout_s``: their defaults (unchanged), their bounds,
the rule for refusing a value, how a run's state resolves to effective limits, and the
one line that states them to the coder. No I/O, no imports beyond ``__future__``, so
the ledger (``scripts/run_ledger.py``), the sink (``scripts/doesitrun.py``) and the
tests can all import it without a cycle.

INVARIANTS.

* **Defaults unchanged.** A packet that sets neither field resolves to exactly
  :data:`DEFAULT_MEM_LIMIT_MB` / :data:`DEFAULT_TIMEOUT_S`, the values lens 5 has
  always used, and stores nothing.
* **A present field is a plain in-range integer or the packet is refused.** Never
  coerced, never clamped: ``"4096"``, ``4096.0``, ``True``, ``None`` and anything
  outside :data:`BOUNDS` are errors (:func:`check`, :func:`require`). The lower bounds
  are above zero, so a packet can lower a limit but can never switch one off.
* **The sink re-checks.** :func:`resolve` applies the same rule to whatever the run's
  state holds at the moment lens 5 runs. A stored value that fails it is NOT honoured:
  the default is used and the fault is listed under ``errors``. ``state.json`` lives in
  a directory the coder can write in interactive mode, and the ledger's freeze is a
  check on ``advance``, not on the file; the bounds are what a rewritten value can
  reach at most.
* **Not a gate.** Nothing here decides pass or fail. The limits only parameterise
  the one ``runcheck.run`` call; ``verdict.merge``/``gate`` never see them.

THE BOUNDS, and why these numbers.

* ``mem_limit_mb`` 256-8192. The ceiling is four times the default: a weave runs up to
  three nodes at once (``scheduler.W_MAX``), so that is 24 GB at most, and a cap far
  above the host's RAM is no cap at all. A raised cap is reserved once per node that
  may verify at the same time (``scheduler.plan_wave``). The floor keeps a typo (``2`` meant as GB) from turning every run
  into a cap kill that looks like the suite's fault.
* ``timeout_s`` 60-3600. Each host waits on lens 5 from outside (a poll loop, a tool
  ceiling, a weave node lease); one hour is the longest budget those waits are
  documented to follow. The floor is one minute for the same typo reason
  (``25`` meant as minutes).
"""
from __future__ import annotations

#: Lens 5's long-standing limits: what a run that sets nothing gets.
DEFAULT_MEM_LIMIT_MB = 2048
DEFAULT_TIMEOUT_S = 1500

#: The two optional task-packet fields, in the order they are always reported.
FIELDS: tuple[str, ...] = ("mem_limit_mb", "timeout_s")

DEFAULTS: dict[str, int] = {
    "mem_limit_mb": DEFAULT_MEM_LIMIT_MB,
    "timeout_s": DEFAULT_TIMEOUT_S,
}

#: Inclusive ``(lowest, highest)`` per field. ``references/schemas.json`` carries a
#: copy under ``ranges`` (``task-packet`` and ``context``); a test pins the two equal.
BOUNDS: dict[str, tuple[int, int]] = {
    "mem_limit_mb": (256, 8192),
    "timeout_s": (60, 3600),
}

_UNITS: dict[str, str] = {"mem_limit_mb": "MB", "timeout_s": "s"}

#: A refused integer is echoed in its error only below this magnitude.
_ECHO_LIMIT = 10 ** 12

#: Where an effective limit came from, as :func:`resolve` reports it.
SOURCE_DEFAULT = "default"
SOURCE_PACKET = "packet"
#: An explicit argument to ``doesitrun.run_lens5`` (tests, tools); never a packet value.
SOURCE_CALLER = "caller"

_ORIGIN_TEXT: dict[str, str] = {
    SOURCE_DEFAULT: "default",
    SOURCE_PACKET: "set by this run's packet",
}


class LimitError(ValueError):
    """A task packet (or a CLARIFY update) carries a ``verify_cmd`` limit that is refused."""


def _fault(field: str, value: object) -> str | None:
    """Why ``value`` is refused for ``field``, or ``None`` when it is acceptable."""
    low, high = BOUNDS[field]
    # ``bool`` is an ``int`` subclass: exclude it by exact type, with every other
    # non-integer (str, float, None, containers).
    if type(value) is int and low <= value <= high:
        return None
    # The message reaches the orchestrating model (the freeze block's refusal line,
    # Step 2's summary). Only an integer is echoed; anything else is named by its type,
    # so text planted in a packet or a rewritten ``state.json`` is never repeated to it.
    # (An integer too long to print is named, not formatted: CPython refuses to convert
    # one beyond its digit limit, and this function must never raise.)
    if type(value) is not int:
        got = "a %s" % type(value).__name__
    elif -_ECHO_LIMIT < value < _ECHO_LIMIT:
        got = "%d" % value
    else:
        got = "an integer far outside the range"
    return ("%s must be an integer from %d to %d %s (default %d; omit the field for "
            "the default), got %s"
            % (field, low, high, _UNITS[field], DEFAULTS[field], got))


def check(packet: object) -> list[str]:
    """Return one error per limit field ``packet`` carries with a refused value.

    An absent field is never an error (it means the default). A ``packet`` that is not
    a dict carries no limit, so the list is empty.
    """
    if not isinstance(packet, dict):
        return []
    faults = (_fault(field, packet[field]) for field in FIELDS if field in packet)
    return [fault for fault in faults if fault is not None]


def require(packet: object) -> dict:
    """Return exactly the limit fields ``packet`` sets, or raise :class:`LimitError`.

    The returned dict (empty when the packet sets none) is what the ledger persists.
    The error names every refused field, so one correction round fixes the packet.
    """
    errors = check(packet)
    if errors:
        raise LimitError("; ".join(errors))
    if not isinstance(packet, dict):
        return {}
    return {field: packet[field] for field in FIELDS if field in packet}


def require_value(field: str, value: object) -> int:
    """Return ``value`` when it is acceptable for the limit ``field``, else raise.

    The same rule as :func:`check`, for a consumer that is handed ONE limit as an
    argument (the suite runner's cap, the scheduler's admission cap, the lease clock's
    budget) rather than a packet: there is one rule, and a consumer never keeps a
    looser copy of it. Raises :class:`LimitError` (a ``ValueError``) with the message
    :func:`check` would list. A ``field`` that is not one of :data:`FIELDS` is a caller
    bug and raises ``KeyError``.
    """
    fault = _fault(field, value)
    if fault is not None:
        raise LimitError(fault)
    return value  # type: ignore[return-value]


def resolve(state: object) -> dict:
    """Resolve a run's state to the limits lens 5 runs under.

    Returns ``{"mem_limit_mb", "timeout_s", "source": {field: "packet" | "default"},
    "errors": [str]}``. A field the state does not hold is its default. A field it
    holds with a refused value is ALSO its default, and the fault is appended to
    ``errors``: the stored value is never used, never clamped.
    """
    st = state if isinstance(state, dict) else {}
    out: dict = {"source": {}, "errors": []}
    for field in FIELDS:
        if field not in st:
            out[field], out["source"][field] = DEFAULTS[field], SOURCE_DEFAULT
            continue
        fault = _fault(field, st[field])
        if fault is None:
            out[field], out["source"][field] = st[field], SOURCE_PACKET
        else:
            out[field], out["source"][field] = DEFAULTS[field], SOURCE_DEFAULT
            out["errors"].append("stored value ignored, default used: " + fault)
    return out


def coder_line(state: object) -> str:
    """The one line that states this run's limits in the coder's packet.

    Built from :func:`resolve` only, so every number in it has passed the bounds:
    the line is trusted instruction text and must never carry a refused value. It
    starts with ``VERIFY_LIMITS`` (the token the coder's role file names) and gives
    the capped self-check with the same two numbers.
    """
    limits = resolve(state)
    mem, timeout = limits["mem_limit_mb"], limits["timeout_s"]
    return (
        "VERIFY_LIMITS mem_limit_mb=%d timeout_s=%d -- the harness runs verify_cmd under a "
        "%d MB resident-memory cap (%s) and a %d s wall-clock budget (%s). Self-verify "
        "under the same limits: python3 -I \"$ATLAS_PLUGIN_ROOT/scripts/runcheck.py\" "
        "--cmd '<verify_cmd>' --mem-limit-mb %d --timeout-s %d"
        % (mem, timeout,
           mem, _ORIGIN_TEXT[limits["source"]["mem_limit_mb"]],
           timeout, _ORIGIN_TEXT[limits["source"]["timeout_s"]],
           mem, timeout)
    )
