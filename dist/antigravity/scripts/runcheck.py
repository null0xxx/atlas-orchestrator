"""Lens 5 — DOES-IT-RUN: execute the frozen ``verify_cmd`` and judge it.

This is the one *fully deterministic* verification lens (rubric.md lens 5). It
runs at root (a ``plan`` critic has no Bash), wraps the command in an explicit
memory cap (a cgroup ``systemd-run --scope -p MemoryMax=`` RSS limit when the
host supports it, else a legacy ``ulimit -v`` virtual-address cap) plus a hard
wall-clock timeout, and delegates PASS-only run recognition to
:mod:`scripts.runsignal` (keyed by the runner tag :mod:`scripts.langfloor`
resolves from the frozen ``verify_cmd``) so a green result provably means *tests
ran and passed*, not merely "exit 0".

MEMORY-CAP BACKENDS (OPS-3). ``ulimit -v`` caps *virtual* address space, which
Node/V8 (vitest, esbuild, tsc) reserves in bulk regardless of real use — a
2048/4096 MB ``ulimit -v`` makes those runners ``std::bad_alloc``-crash even
though their resident set is tiny, a *false* runcheck RED caused by the cap
itself. A cgroup ``MemoryMax`` caps *resident* memory (RSS = actually-used), so
the very same 2048 MB budget that killed Node under ``ulimit -v`` succeeds under
``systemd-run --scope``. We therefore probe the host once and prefer the cgroup
backend, keeping ``ulimit -v`` only as a fallback for systemd-less hosts and
degrading to no cap (availability guard only) if neither mechanism is usable.
The cap is always **fail-open**: if the capped launch cannot even start, the
build is re-run uncapped rather than reported RED — the cap must never
manufacture a failure.

The workload is launched in its **own process group** (``start_new_session``)
with stdin closed, so a wall-clock timeout kills the *entire* subtree
(``os.killpg``) rather than only the immediate ``sh`` child. This is load-bearing
for the OPS-3 memory cap: verify commands routinely fork long-lived grandchildren
(``pytest-xdist`` workers, ``make``→compiler, ``npm``→node) that would otherwise
survive as orphans and keep consuming the exact RSS the cap exists to bound, and
whose still-open pipes could hang the call past the deadline.

Per V4 a green ``runcheck`` requires **all of** ``ok`` (exit 0, no timeout) AND
``test_count > 0`` AND ``new_tests_collected``. ``revert_red`` (the differential
mutation signal) is a constant ``False`` — **no producer exists**: the run-pair
differential (revert → RED) was designed as a second ``run`` on the reverted
tree but is not currently computed anywhere (deferred with S14(a); it doubles
build time). The key remains for result-shape compatibility and is never
shipped as critic evidence.

The subprocess wrapper is the only side effect; run-signal recognition
(``runsignal.count``) and runner resolution (``langfloor.resolve_runner_tag``)
are pure so the logic is unit-testable without launching a build.

The memory-cap + subprocess mechanics (``_build_wrapper``/``_launch_and_wait``/
``_is_cap_start_failure`` and the systemd-run detection) now live in
:mod:`scripts.proccap` so a future ``nativefloor`` can share ONE cap backend;
``runcheck`` imports those primitives from ``proccap`` byte-equivalently and
retains only its own host-probe/cache seam (kept local for the monkeypatch tests).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys

# Plugin root on sys.path, so the CLI also runs as a plain script path
# (``python3 -I <plugin-root>/scripts/runcheck.py``), where no PYTHONPATH applies.
_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import langfloor, runsignal  # noqa: E402

# The cap/subprocess primitives now live in scripts.proccap (extracted
# byte-equivalent). ``_wrap_command`` is re-exported for back-compat callers/tests.
from scripts.proccap import (  # noqa: E402
    _BACKEND_CGROUP,
    _BACKEND_NONE,
    _BACKEND_ULIMIT,
    _build_wrapper,
    _is_cap_start_failure,
    _launch_and_wait,
    _wrap_command,
    target_env,
)

# A Makefile ``test:`` target header (start-of-line ``test`` then ``:``), matched
# per-line. This is the only runner-facing regex ``runcheck`` still owns: the
# run-signal recognizer now lives in :mod:`scripts.runsignal` (PASS-only, keyed by
# the runner tag) and the runner registry / marker probes in
# :mod:`scripts.langfloor`. ``parse_test_count`` / ``parse_new_tests_collected``
# (the old unanchored pytest/unittest-only parsers) are RETIRED — the gate's two
# fields now come from one source, ``runsignal.count`` (blueprint §2.2).
_TEST_TARGET_RE = re.compile(r"^test\s*:", re.MULTILINE)


def _makefile_has_test_target(makefile_text: str) -> bool:
    """Return True iff a Makefile defines a ``test:`` target (pure)."""
    return bool(_TEST_TARGET_RE.search(makefile_text))


def discover_verify_cmd(explicit_cmd: str, cwd: str) -> str:
    """Resolve the verify command by fixed precedence (blueprint §3, DS-6).

    An explicit ``verify_cmd`` always wins. Otherwise the fixed probe order is
    ``make test`` (only when a Makefile with a ``test`` target exists) →
    ``npm test`` (when a ``package.json`` exists) → **``pytest`` iff
    :func:`langfloor.collectable_pytest`** (a declared pytest config section, or
    any ``test_*.py``/``*_test.py`` anywhere under ``cwd``) → the remaining
    language markers from :data:`langfloor.RUNNERS` (``Cargo.toml`` → cargo,
    ``go.mod`` → go, ``Gemfile``/``.rspec`` → rspec) → **``''``**.

    Language markers are consulted only AFTER pytest declines (R6 COR-1), so a
    Python repo that also carries a ``Cargo.toml`` (maturin/pyo3) or a ``go.mod``
    still resolves to ``pytest``. An unmarked repo yields ``''`` — no positive
    runner signal, so the gate degrades to ``UNVERIFIED`` rather than false-RED'ing
    a repo whose runner we cannot identify (the retired ``'pytest'`` default did
    exactly that). The chosen command is what the orchestrator freezes into the
    task packet.
    """
    if explicit_cmd and explicit_cmd.strip():
        return explicit_cmd.strip()
    root = pathlib.Path(cwd)
    # Fail-safe read (TOCTOU / permission): a Makefile that vanishes or becomes
    # unreadable between the stat and the read must degrade to the next probe,
    # never crash discover with an uncaught OSError (CQ-2). Reuse langfloor's one
    # safe reader so the read discipline lives in a single place.
    makefile_text = langfloor._safe_read(root / "Makefile")
    if makefile_text is not None and _makefile_has_test_target(makefile_text):
        return "make test"
    if (root / "package.json").is_file():
        return "npm test"
    if langfloor.collectable_pytest(cwd):
        return "pytest"
    # Positive language markers (cargo/go/rspec) — ``make test``/``npm test`` are
    # handled above (before pytest); the rest are consulted only now.
    for entry in langfloor.RUNNERS:
        if entry["cmd"] in ("make test", "npm test"):
            continue
        if any((root / marker).is_file() for marker in entry["marker"]):
            return entry["cmd"]
    return ""


# Host-probe/cache seam for the memory cap. The backend *mechanics*
# (``_build_wrapper``/``_launch_and_wait``/``_is_cap_start_failure`` and the
# ``_SYSTEMD_RUN_START_FAIL_RE``/``_BACKEND_*`` constants) are extracted to
# :mod:`scripts.proccap`; ``proccap`` also carries its own canonical copies of the
# probe/detect/cache below. This local copy is retained deliberately so
# ``runcheck``'s own detection stays independently monkeypatchable
# (``tests/test_runcheck.py`` patches ``runcheck._probe_*``/``_detect_mem_backend``);
# a bare re-import could not honour those patches because a function resolves its
# globals in the module where it was defined, not where the name is imported.

# Cached result of the one-time host probe (``None`` = not yet probed).
_MEM_BACKEND: str | None = None


def _probe_cgroup_backend() -> bool:
    """Return True iff a ``systemd-run --scope`` MemoryMax scope actually works.

    Impure: launches a throwaway ``systemd-run --scope --quiet -p MemoryMax=64M
    -- true`` and checks it exited 0. This is the single real-world test of the
    cgroup backend — it fails (non-zero or raises) on hosts without systemd, when
    no user/session bus is reachable, or when scope creation is denied.
    """
    try:
        proc = subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet",
             "-p", "MemoryMax=64M", "--", "true"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _probe_ulimit_backend() -> bool:
    """Return True iff ``sh`` can host the ``ulimit -v`` fallback (impure).

    The wrapper fails the cap open (``|| true``), so all this needs is a working
    ``sh``; a host lacking even that degrades the cap to ``none``.
    """
    try:
        proc = subprocess.run(
            ["sh", "-c", "exit 0"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _detect_mem_backend() -> str:
    """Pick the memory-cap backend for this host, probing once and caching it.

    Impure (probes the environment) but memoised in the module-level
    ``_MEM_BACKEND`` sentinel so the ``systemd-run`` probe runs at most once per
    process. Precedence: the Node-safe cgroup RSS cap when functional, else the
    legacy ``ulimit -v`` virtual cap, degrading to ``"none"`` only when neither
    mechanism is usable.
    """
    global _MEM_BACKEND
    if _MEM_BACKEND is not None:
        return _MEM_BACKEND
    if _probe_cgroup_backend():
        _MEM_BACKEND = _BACKEND_CGROUP
    elif _probe_ulimit_backend():
        _MEM_BACKEND = _BACKEND_ULIMIT
    else:
        _MEM_BACKEND = _BACKEND_NONE
    return _MEM_BACKEND


def _reset_mem_backend_cache() -> None:
    """Clear the cached backend so the next :func:`_detect_mem_backend` re-probes.

    Test hook only — production probes exactly once per process.
    """
    global _MEM_BACKEND
    _MEM_BACKEND = None


def _tail(text: str, max_lines: int = 60, max_chars: int = 4000) -> str:
    """Return the trailing slice of ``text`` (last lines, capped by chars)."""
    if not text:
        return ""
    tail = "\n".join(text.splitlines()[-max_lines:])
    return tail[-max_chars:]


def green(result: dict) -> bool:
    """Return True iff a ``run`` result meets the V4 green bar.

    Green requires ``ok`` (exit 0, no timeout) AND ``test_count > 0`` AND
    ``new_tests_collected`` — a clean build with an empty/uncollected suite is
    NOT green.
    """
    return (
        bool(result.get("ok"))
        and result.get("test_count", 0) > 0
        and bool(result.get("new_tests_collected"))
    )


def run(cmd: str, cwd: str, timeout_s: int, mem_limit_mb: int) -> dict:
    """Execute ``verify_cmd`` under a memory cap + wall-clock timeout (lens 5).

    Returns ``{ok, returncode, test_count, new_tests_collected, revert_red,
    stdout_tail, stderr_tail, timed_out, timeout_s, mem_limit_mb, mem_backend,
    cap_exceeded, cap_evidence}``. ``ok`` is True only on a clean exit-0,
    non-timed-out run that no cap killed. ``timed_out`` reports the wall-clock kill
    (``returncode`` is then ``124``, which a command can also exit with on its own).
    ``cap_exceeded``/``cap_evidence`` are :mod:`scripts.proccap`'s memory-cap kill
    verdict — ``"memory"`` with ``"oom_kill"`` (the kernel confirmed the scope's own
    limit) or ``"heuristic"`` (probable), else ``None`` — and ``mem_backend`` is the
    backend the reported run actually used (``"none"`` after a fail-open re-run), so
    a reader can tell whether a cap was enforced at all. ``timeout_s``/``mem_limit_mb``
    echo the limits this run was given. ``revert_red`` is always ``False`` — no
    orchestrator path computes it (the second-run differential is designed but
    unbuilt, deferred with S14(a));
    it is kept for result-shape compatibility and must not be treated as evidence.
    Use :func:`green` for the composite V4 pass decision.

    The memory cap backend is chosen once via :func:`_detect_mem_backend`
    (Node-safe cgroup RSS cap when available, else legacy ``ulimit -v``, else no
    cap) and rendered by :func:`_build_wrapper`. The cap is **fail-open**: if the
    capped invocation cannot start (``systemd-run`` missing or its scope creation
    errors), the build is transparently re-run uncapped rather than reported RED —
    the cap must never manufacture a failure.

    The command runs in its own session/process group with stdin closed; on
    timeout the *entire* group is SIGKILLed (:func:`_kill_process_group`) before
    the pipes are drained, so ``timeout_s`` is a hard wall-clock bound and no
    grandchild survives to leak RAM past the OPS-3 cap.

    ``cmd`` is the TARGET's own verify command, so the child env comes from
    :func:`proccap.target_env` — the parent environment minus the plugin's
    ``PYTHONSAFEPATH`` import-isolation switch. Inheriting that switch would strip
    the cwd from the target runner's ``sys.path`` and turn this lens false-RED on
    nearly every Python project, the same "never manufacture a failure" rule the
    fail-open memory cap above obeys.
    """
    capped = mem_limit_mb and mem_limit_mb > 0
    backend = _detect_mem_backend() if capped else _BACKEND_NONE
    res = _launch_and_wait(_build_wrapper(cmd, mem_limit_mb, backend), cwd, timeout_s,
                           env=target_env())

    # FAIL-OPEN: never let the cap mechanism itself turn a fine build RED.
    if _is_cap_start_failure(backend, res):
        backend = _BACKEND_NONE
        res = _launch_and_wait(
            _build_wrapper(cmd, mem_limit_mb, _BACKEND_NONE), cwd, timeout_s,
            env=target_env(),
        )

    stdout, stderr = res["stdout"], res["stderr"]
    returncode, timed_out = res["returncode"], res["timed_out"]
    cap_exceeded = res.get("cap_exceeded") or None
    combined = stdout + "\n" + stderr

    # Positively identify the runner from the (frozen) verify ``cmd`` + ``cwd``,
    # then recognize the run signal PASS-only via ``runsignal.count`` — the ONE
    # source of the gate's two fields (``test_count`` / ``new_tests_collected``).
    # An unresolved runner → ``()`` → ``(0, False)`` → the gate degrades to
    # UNVERIFIED; ``returncode==0`` is kept as an additional AND (via ``ok``),
    # never the sole pass signal (a ``|| true``-masked exit must not pass).
    runner_tags = langfloor.resolve_runner_tag(cmd, cwd)
    test_count, new_tests_collected = runsignal.count(combined, runner_tags)
    return {
        # ``not cap_exceeded`` is redundant with ``returncode == 0`` today (proccap
        # never reports a kill for an exit-0 run); it keeps "a cap kill is never
        # green" true even if that ever changes.
        "ok": (returncode == 0) and not timed_out and not cap_exceeded,
        "returncode": returncode,
        "test_count": test_count,
        "new_tests_collected": new_tests_collected,
        "revert_red": False,
        "stdout_tail": _tail(stdout),
        "stderr_tail": _tail(stderr),
        "timed_out": bool(timed_out),
        "timeout_s": timeout_s,
        "mem_limit_mb": mem_limit_mb,
        "mem_backend": backend,
        "cap_exceeded": cap_exceeded,
        "cap_evidence": res.get("cap_evidence") if cap_exceeded else None,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI: run ``--cmd`` exactly as lens 5 does and print the result JSON.

    ``python3 -m scripts.runcheck --cmd <verify_cmd> [--cwd DIR] [--timeout-s N]
    [--mem-limit-mb N]`` — the coder's capped self-verify. The limits default to
    :data:`scripts.doesitrun.TIMEOUT_S` / :data:`scripts.doesitrun.MEM_LIMIT_MB`,
    the values the harness's own lens-5 run uses, and the command goes through the
    same :func:`run`, so the printed JSON has the shape the harness writes to
    ``.atlas/<run_id>/runcheck.json``.
    Exit status: ``0`` iff :func:`green`, ``1`` for any non-green result, ``2`` for a
    usage error (argparse). The JSON is written with ``sys.stdout.write``.

    NO NEW TRUST BOUNDARY: ``--cmd`` is executed through ``sh -c`` exactly as the
    harness already executes the operator-supplied ``verify_cmd``; whoever can run
    this CLI can already run that command in that shell.
    """
    # Imported here, not at module top: doesitrun imports this module.
    from scripts import doesitrun

    parser = argparse.ArgumentParser(
        prog="python3 -m scripts.runcheck",
        description="Run verify_cmd under lens 5's memory cap and wall-clock budget; "
                    "print the runcheck result JSON (exit 0 iff green).",
    )
    parser.add_argument("--cmd", required=True, help="the verify_cmd, as one shell argument")
    parser.add_argument("--cwd", default=".", help="directory to run it in (default: .)")
    parser.add_argument("--timeout-s", type=int, default=doesitrun.TIMEOUT_S,
                        help="wall-clock budget in seconds (default: %(default)s)")
    parser.add_argument("--mem-limit-mb", type=int, default=doesitrun.MEM_LIMIT_MB,
                        help="resident-memory cap in MB, 0 = uncapped (default: %(default)s)")
    args = parser.parse_args(argv)
    if not args.cmd.strip():
        parser.error("--cmd must not be empty")
    if args.timeout_s <= 0:
        parser.error("--timeout-s must be a positive integer")
    if args.mem_limit_mb < 0:
        parser.error("--mem-limit-mb must be 0 (uncapped) or a positive integer")
    if not pathlib.Path(args.cwd).is_dir():
        parser.error("--cwd is not a directory: %s" % args.cwd)
    result = run(args.cmd, args.cwd, timeout_s=args.timeout_s, mem_limit_mb=args.mem_limit_mb)
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0 if green(result) else 1


if __name__ == "__main__":
    sys.exit(main())
