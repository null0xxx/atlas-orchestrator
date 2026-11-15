"""Lens 5 DOES-IT-RUN as ONE call: runcheck, then the advisory red-green differential (P4).

THE DEFECT (B10 diagnosis, candidate 23b4197). Step 2a used to carry two separate
statements: ``runcheck.run`` + its ``runcheck.json`` write, and a ``try`` around
``redgreen.execute_differential_pipeline``. Measured on Claude Code in the ``failing``
scenario (and on an earlier candidate in ``unavailable``), the root ran its own condensed
Step 2a that kept the first and dropped the second, so no ``redgreen.json`` and no
``tdd`` observed record existed. A model condensing a block keeps what looks
load-bearing; two statements are two things it can choose between. :func:`run_lens5` is
one, so the differential can only be skipped by skipping runcheck too — which the floor
then reports (``det_evidence.json`` never appears).

INVARIANTS.

* **runcheck is the floor and is never softened.** It runs first, its result is written
  to ``runcheck.json`` before anything else happens, and an exception from runcheck
  itself propagates (a lens that could not run must fail the block, never read green).
* **redgreen stays ADVISORY.** It is attempted on EVERY call, red or green, AFTER
  ``runcheck.json`` exists; any ``Exception`` it raises — including failing to import —
  is caught and reported as a status string. It never receives runcheck's result, and
  nothing it does changes the returned ``runcheck`` value, the artifact, or the gate:
  ``verdict.merge``/``gate`` (FROZEN) never see it.
* **The limits come from the run, and are re-checked here** (#67 c). The memory cap and
  the wall-clock budget are resolved from ``state`` by :func:`scripts.runlimits.resolve`:
  the packet's ``mem_limit_mb`` / ``timeout_s`` when it set them, else the unchanged
  defaults :data:`MEM_LIMIT_MB` / :data:`TIMEOUT_S`. A stored value outside
  ``runlimits.BOUNDS`` is never passed to runcheck: the default is used and the fault is
  returned under ``limits["errors"]``. The limits only parameterise the one
  ``runcheck.run`` call; they are not a predicate and nothing in the gate reads them.

The returned ``redgreen`` status (``"ATTEMPTED"`` or ``"ERROR: <type>: <msg>"``) is for
the summary line only; the differential's own evidence is ``redgreen.json`` and its
activation records, written by :mod:`scripts.redgreen` itself.
"""
from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import ctxstore, runcheck, runlimits  # noqa: E402

#: runcheck's DEFAULT hard wall-clock bound (25 min) and resident-memory cap: what a run
#: whose packet sets no ``timeout_s`` / ``mem_limit_mb`` gets (``scripts/runlimits.py``).
TIMEOUT_S = runlimits.DEFAULT_TIMEOUT_S
MEM_LIMIT_MB = runlimits.DEFAULT_MEM_LIMIT_MB


def run_lens5(
    base_dir: str,
    run_id: str,
    state: dict,
    review_root: str,
    *,
    repo_root: str = ".",
    timeout_s: int | None = None,
    mem_limit_mb: int | None = None,
) -> dict:
    """Run lens 5 in ``review_root``, write ``runcheck.json``, then attempt the differential.

    The memory cap and the wall-clock budget are the run's own: ``state``'s
    ``mem_limit_mb`` / ``timeout_s`` when the packet set them inside
    ``runlimits.BOUNDS``, else the defaults. A ``timeout_s`` / ``mem_limit_mb`` given
    here overrides the resolved value of that one limit and is passed through as it
    is (a caller-supplied number is the caller's responsibility; Step 2a passes none).

    Returns ``{"verify_cmd": <resolved cmd>, "runcheck": <runcheck.run result>,
    "redgreen": "ATTEMPTED" | "ERROR: ...", "limits": {"mem_limit_mb", "timeout_s",
    "source": {field: "packet" | "default" | "caller"}, "errors": [...]}}``.
    ``limits["errors"]`` lists every stored limit that was refused and replaced by its
    default.
    """
    st = state or {}
    limits = runlimits.resolve(st)
    for field, given in (("timeout_s", timeout_s), ("mem_limit_mb", mem_limit_mb)):
        if given is not None:
            limits[field], limits["source"][field] = given, runlimits.SOURCE_CALLER
    cmd = runcheck.discover_verify_cmd(st.get("verify_cmd", ""), review_root)
    rc = runcheck.run(cmd, review_root, timeout_s=limits["timeout_s"],
                      mem_limit_mb=limits["mem_limit_mb"])
    ctxstore.write_artifact(base_dir, run_id, "runcheck.json", rc)

    # B5 (#44): red-to-green differential for test-first evidence -- advisory, never blocks.
    # The import is inside the try on purpose: a redgreen that cannot even load is the
    # same advisory miss as one that raises, and must not take runcheck down with it.
    # It stays a STATIC import statement: hostbundle's import closure (ast-walked) is what
    # ships `redgreen.py` in the Antigravity bundle, and importlib would hide it.
    try:
        from scripts import redgreen

        redgreen.execute_differential_pipeline(
            st,
            session_id=run_id,
            repo_root=repo_root,
            change_root=review_root,
            baseline_sha=st.get("baseline_sha"),
            base_dir=base_dir,
            test_cmd=cmd,
        )
        status = "ATTEMPTED"
    except Exception as exc:  # noqa: BLE001 -- advisory isolation is the contract
        status = "ERROR: %s: %s" % (type(exc).__name__, exc)
    return {"verify_cmd": cmd, "runcheck": rc, "redgreen": status, "limits": limits}
