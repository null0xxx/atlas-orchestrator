"""Bugfix reproduction through the restricted runner (B4, #43).

Implements diagnosing-bugs phase 1 in a disposable baseline worktree through the
restricted runner (scripts/isolrun.py), with root-first execution and coder
fallback, capturing command, exit code, and observed failure into repro.json and
the activation ledger.

Stages, per the contract table: the root runner runs phase 1 at GROUNDED (after the
scout digest, before the PRE-CODE HUMAN GATE) and records the phase-1 row ``selected``,
``loaded`` and ``observed`` at GROUNDED on ``repro-root``. Only when it cannot run does
the coder fallback run, at CODED, recorded ``observed`` under the coder's dispatch id.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import shlex
import subprocess
import sys
import time

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import activation_contract, ctxstore, dispatchlog, isolrun, proccap  # noqa: E402

_ENVIRONMENTAL_EXIT_CODES: frozenset[int] = frozenset({
    isolrun.EXIT_NOT_ISOLATED,  # 97
    isolrun.EXIT_TIMEOUT,       # 124
    isolrun.EXIT_USAGE,         # 2
    126,                        # Permission denied or cannot execute
    127,                        # Command not found
})

_MAX_OUTPUT_CHARS = 32 * 1024  # 32KB cap for captured failure output


# --------------------------------------------------------------------------- Seam 1: Baseline Worktree Lifecycle
def baseline_worktree_path(
    session: str,
    base_dir: str | pathlib.Path,
) -> pathlib.Path:
    """Where the baseline worktree of the run ``session`` names lives (no I/O beyond
    reading the session pointer): ``<base>/<run_id>/baseline-worktree``, absolute.

    ``session`` is a run KEY -- a run id, or the session HANDLE the SKILL passes
    (``$ATLAS_SESSION_ID``). Since A1 (#29) a handle is not a directory: it resolves
    through ``<base>/sessions/<session>.json`` to the run the request started, and
    ``ctxstore.run_dir`` is the one resolver every other write of this module already
    goes through. Joining the raw handle instead put the worktree in
    ``<base>/<session>/`` -- outside the run, shared by every run of the session (#61).
    A key with no pointer is taken literally (legacy runs, explicit run ids).

    ``base_dir`` is the ledger base the key is resolved in -- the one the calling
    pipeline writes its artifacts to. It is required: the pipelines own the only default
    (``.atlas``, relative to the cwd), so a second one here could name a different
    directory. It is made absolute HERE, once, because the result is handed to
    ``git -C <repo> worktree add``, which reads a relative path against the repo rather
    than the cwd the base was given in. ``ValueError`` when ``session`` is not a
    ``ctxstore.valid_run_key``: a traversal is refused, not joined.
    """
    if not ctxstore.valid_run_key(session):
        raise ValueError("unsafe run key: %r" % (session,))
    base = pathlib.Path(base_dir).resolve()
    return pathlib.Path(ctxstore.run_dir(str(base), session)) / "baseline-worktree"


def create_baseline_worktree(
    repo_root: str | pathlib.Path,
    session: str,
    baseline_sha: str | None = None,
    *,
    base_dir: str | pathlib.Path,
) -> tuple[str | None, str | None]:
    """Create a disposable detached worktree at baseline_sha for bug reproduction.

    The worktree is built inside the run directory ``session`` resolves to in the
    ledger base ``base_dir`` (:func:`baseline_worktree_path`; required, keyword-only),
    never under the raw session handle (#61).

    Returns (worktree_path, error_message). On success, error_message is None.
    On failure, when baseline_sha is missing, or when ``session`` is not a valid run
    key, worktree_path is None and error_message describes the cause.
    """
    if not baseline_sha:
        return None, "missing baseline_sha"

    try:
        wt_path = baseline_worktree_path(session, base_dir)
    except ValueError as e:
        return None, str(e)
    try:
        wt_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return None, f"mkdir failed: {e}"

    root = pathlib.Path(repo_root).resolve()
    cmd = ["git", "-C", str(root), "worktree", "add", "--detach", str(wt_path), str(baseline_sha)]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            return None, (res.stderr or res.stdout or "git worktree add failed").strip()
        return str(wt_path), None
    except (subprocess.SubprocessError, OSError) as e:
        return None, str(e)


def cleanup_baseline_worktree(
    worktree: str | None,
    repo_root: str | pathlib.Path,
    _session: str = "",
) -> None:
    """Remove disposable baseline worktree and prune worktree registrations. Never raises.

    ``worktree`` is the path :func:`create_baseline_worktree` returned -- already inside
    the run directory -- so nothing is resolved again here and ``_session`` stays unused.
    """
    if not worktree:
        return
    root = pathlib.Path(repo_root).resolve()
    try:
        subprocess.run(
            ["git", "-C", str(root), "worktree", "remove", "--force", str(worktree)],
            capture_output=True,
            timeout=30,
        )
        subprocess.run(
            ["git", "-C", str(root), "worktree", "prune"],
            capture_output=True,
            timeout=30,
        )
    except Exception:
        pass


# --------------------------------------------------------------------------- Seam 2: Reproduction Execution
def run_reproduction(
    cmd: list[str] | str,
    cwd: str,
    runner_type: str = "root",
    deny_network: bool = True,
    allow_writes: list[str] | None = None,
    timeout_s: float = 60.0,
    disabled: object = (),
    env: dict[str, str] | None = None,
) -> dict:
    """Run a reproduction command through isolrun.run_restricted.

    Distinguishes genuine test failures (bug reproductions) from environmental errors
    (missing binary, timeout, runner failure). Returns dict with reproduction results.

    Unless ``env`` is explicitly provided, uses :func:`proccap.target_env` so the
    plugin's session-wide ``PYTHONSAFEPATH`` / ``PYTHONNOUSERSITE`` switches and
    pinned ``PYTHONPATH`` do not leak into the target's reproduction command.
    """
    path_label = "coder" if runner_type == "coder" else "root"
    if isinstance(cmd, str):
        shell_chars = ("|", ";", ">", "<", "&")
        argv = shlex.split(cmd) if not any(c in cmd for c in shell_chars) else ["bash", "-c", cmd]
    else:
        argv = list(cmd)

    target_cwd = str(pathlib.Path(cwd).resolve())
    child_env = proccap.target_env() if env is None else env

    # Run under requested restrictions
    isol_res = isolrun.run_restricted(
        argv,
        path=path_label,
        cwd=target_cwd,
        deny_network=deny_network,
        allow_writes=allow_writes if allow_writes is not None else [],
        timeout_s=timeout_s,
        env=child_env,
        disabled=disabled,
    )

    cmd_info = isol_res.get("command", {})
    ran = bool(cmd_info.get("ran", False))
    timed_out = bool(cmd_info.get("timed_out", False))
    rc = int(cmd_info.get("returncode", -1))
    stdout = str(cmd_info.get("stdout", ""))
    stderr = str(cmd_info.get("stderr", ""))
    combined_output = (stdout + "\n" + stderr).strip()
    if len(combined_output) > _MAX_OUTPUT_CHARS:
        combined_output = combined_output[:_MAX_OUTPUT_CHARS] + "\n...[truncated]"

    # Environmental error checking:
    # 1. Did the runner fail to execute or time out?
    # 2. Did the child process fail to launch (FileNotFoundError / No such file or directory in wrapper)?
    # 3. Was the returncode an environmental code (124, 126, 127, 2, 97, 125)?
    is_exec_failure = (
        "FileNotFoundError" in stderr
        or "could not start:" in stderr
        or "command not found" in stderr.lower()
        or "isolrun-landlock:" in stderr
        or "No such file or directory" in stderr
    )
    is_env_error = (
        not ran
        or timed_out
        or rc in _ENVIRONMENTAL_EXIT_CODES
        or is_exec_failure
    )

    # A bug is reproduced when command ran, did not time out, exited non-zero
    # (without an environmental failure), and produced observable failure output.
    is_reproduced = (not is_env_error) and (rc != 0)

    isolated = bool(isol_res.get("isolated", False))
    gaps = isol_res.get("gaps", [])
    evidence_gap = None
    if not isolated:
        evidence_gap = "Isolation evidence gap: restrictions could not be fully proved: " + (
            "; ".join(gaps) if gaps else "restricted runner reported unisolated"
        )

    return {
        "command": argv,
        "ran": ran,
        "timed_out": timed_out,
        "exit_code": rc,
        "observed_failure": combined_output,
        "is_reproduced": is_reproduced,
        "is_environmental_error": is_env_error,
        "isolated": isolated,
        "evidence_gap": evidence_gap,
        "isolrun_result": isol_res,
    }


# --------------------------------------------------------------------------- Seam 3: Pipeline & Ledger
def execute_reproduction_pipeline(
    task_packet: dict,
    session_id: str,
    repo_root: str | pathlib.Path,
    root_runner_available: bool = True,
    coder_worktree: str | pathlib.Path | None = None,
    base_dir: str = ".atlas",
    repro_cmd: list[str] | str | None = None,
    disabled_primitives: object = (),
    deny_network: bool = True,
    coder_dispatch_id: str | None = None,
    coder_assigned_id: str | None = None,
) -> dict:
    """Run diagnosing-bugs phase 1 on ONE runner, as the contract table assigns it.

    * Root runner (``root_runner_available=True``, at GROUNDED): reproduces in a disposable
      baseline worktree; records the phase-1 row ``selected`` + ``loaded`` and its
      ``observed`` at stage GROUNDED on ``repro-root``. When the root runner cannot run,
      nothing else is run: ``observed`` is ``MISSING`` (``root-runner-unavailable``),
      ``repro.json`` says ``deferred-to-coder``, and the coder fallback follows at CODED.
    * Coder fallback (``root_runner_available=False``, at CODED): reproduces in the coder's
      worktree; ``observed`` is stage CODED, role elite-coder, under the coder's dispatch
      (``coder_dispatch_id``, joined by ``coder_assigned_id`` = ``coder-pass-<n>``). Both
      ids are required and checked before anything runs (``ValueError``). The coder's own
      CODED row was recorded selected/loaded at its dispatch.
    """
    root = pathlib.Path(repo_root).resolve()
    base = pathlib.Path(base_dir).resolve()
    packet = task_packet or {}

    if not root_runner_available:
        activation_contract.require_dispatch_id(coder_dispatch_id)
        _coder_pass(coder_assigned_id)  # coder-pass-<n>, or ValueError

    cmd_to_run = repro_cmd or packet.get("verify_cmd") or "make test"
    baseline_sha = packet.get("baseline_sha") or ""
    runner = "root" if root_runner_available else "coder"
    repro_res: dict | None = None
    wt_path: str | None = None

    try:
        if runner == "root":
            if baseline_sha:
                wt_path, _wt_err = create_baseline_worktree(
                    root, session_id, baseline_sha, base_dir=base)
            run_cwd = wt_path if wt_path else str(coder_worktree or root)
            try:
                repro_res = run_reproduction(cmd_to_run, cwd=run_cwd, runner_type="root",
                                             deny_network=deny_network, disabled=disabled_primitives)
            except Exception:
                repro_res = None
        else:
            repro_res = run_reproduction(cmd_to_run, cwd=str(coder_worktree or root), runner_type="coder",
                                         deny_network=deny_network, disabled=disabled_primitives)
    finally:
        if wt_path:
            cleanup_baseline_worktree(wt_path, root, session_id)

    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if repro_res is None:
        repro_data = {"command": cmd_to_run if isinstance(cmd_to_run, list) else [cmd_to_run],
                      "runner": "root", "fallback": False, "status": "deferred-to-coder",
                      "error": "root runner could not run", "isolated": False,
                      "evidence_gap": "root runner could not run; the coder performs phase 1 at CODED",
                      "timestamp": stamp}
        ledger_status, ledger_reason = "MISSING", "root-runner-unavailable"
    else:
        repro_data = {
            "command": repro_res["command"],
            "exit_code": repro_res["exit_code"],
            "runner": runner,
            "fallback": runner == "coder",
            "isolated": repro_res["isolated"],
            "evidence_gap": repro_res["evidence_gap"],
            "timestamp": stamp,
        }
        if repro_res.get("is_reproduced"):
            repro_data["status"] = "reproduced"
            repro_data["observed_failure"] = repro_res["observed_failure"]
            ledger_status, ledger_reason = "OBSERVED", None
        else:
            repro_data["status"] = "repro-missing"
            repro_data["error"] = ("environmental error" if repro_res.get("is_environmental_error")
                                   else "command passed on baseline")
            ledger_status, ledger_reason = "MISSING", "repro-missing"

    try:
        ctxstore.write_artifact(str(base), session_id, "repro.json", repro_data)
    except Exception:
        pass

    if runner == "root":
        stage, role = "GROUNDED", "root"
        dispatch_id = assigned = dispatchlog.REPRO_ROOT_ID
        # the contract's phase-1 row, on the runner that ran it, before its observed record
        activation_contract.record_dispatch_rows(
            str(base), session_id, "GROUNDED", "root", dispatch_id,
            host=os.environ.get("ATLAS_HOST", "antigravity"),
            archetype=activation_contract.run_archetype(packet), details={"runner": runner})
    else:
        stage, role, dispatch_id, assigned = "CODED", "elite-coder", coder_dispatch_id, coder_assigned_id

    entry = {
        "skill": "diagnosing-bugs",
        "stage": stage,
        "role": role,
        "trigger": "bugfix reproduction",
        "dispatch_id": dispatch_id,
        "status": ledger_status,
        "details": dict(repro_data, assigned_id=assigned),
    }
    if ledger_reason:
        entry["reason"] = ledger_reason
    try:
        activation_contract.record_activation(str(base), session_id, "observed", entry)
    except Exception:
        pass
    return repro_data


def _coder_pass(assigned_id: str) -> int:
    """The pass a coder assigned id names -- ``dispatchlog``'s one coder-pass rule."""
    return dispatchlog.coder_pass_of(assigned_id)


# --------------------------------------------------------------------------- CLI Entry Point
def main(argv: list[str] | None = None) -> int:
    """CLI: phase 1 on the root runner (GROUNDED) or, with ``--no-root-runner``, the coder
    fallback (CODED). Prints REPRODUCED / REPRO-MISSING / REPRO-DEFERRED / REPRO-NOT-APPLICABLE."""
    parser = argparse.ArgumentParser(description="Bugfix reproduction through restricted runner (B4, #43)")
    parser.add_argument("--session", required=True, help="Session / run ID")
    parser.add_argument("--base-dir", default=".atlas", help="Atlas base directory")
    parser.add_argument("--repo-root", default=".", help="Repository root path")
    parser.add_argument("--worktree", default=None,
                        help="Coder worktree for the fallback (default: the run's review_root)")
    parser.add_argument("--cmd", default=None, help="Reproduction command string")
    parser.add_argument("--no-root-runner", action="store_true",
                        help="the coder fallback at CODED, under this pass's coder dispatch")
    args = parser.parse_args(argv)

    try:
        state = ctxstore.get_state(args.base_dir, args.session)
    except Exception:
        state = {}
    # a run frozen with another class is not a bugfix; a legacy run with none keeps the old default
    archetype = state.get("archetype") or state.get("task_class") or "bugfix"
    if archetype != "bugfix":
        sys.stdout.write("REPRO-NOT-APPLICABLE: archetype %s\n" % archetype)
        return 0

    packet = {
        "archetype": "bugfix",
        "verify_cmd": args.cmd or state.get("verify_cmd") or "make test",
        "baseline_sha": state.get("baseline_sha") or "",
    }
    kwargs: dict = {}
    worktree = args.worktree or args.repo_root
    if args.no_root_runner:
        assigned = activation_contract.coder_dispatch_id(ctxstore.get_refine_passes(args.base_dir, args.session))
        did = activation_contract.recorded_dispatch_id(args.base_dir, args.session, "elite-coder",
                                                       "assigned_id", assigned)
        if did is None:
            sys.stderr.write("REPRO-UNBOUND: no coder dispatch recorded for %s\n" % assigned)
            return 2
        kwargs = {"coder_dispatch_id": did, "coder_assigned_id": assigned}
        if args.worktree is None:
            try:
                worktree = ctxstore.read_artifact(args.base_dir, args.session, "review_root") or worktree
            except Exception:
                pass

    res = execute_reproduction_pipeline(
        packet,
        session_id=args.session,
        repo_root=args.repo_root,
        root_runner_available=not args.no_root_runner,
        coder_worktree=worktree,
        base_dir=args.base_dir,
        repro_cmd=args.cmd,
        **kwargs,
    )

    if res.get("status") == "reproduced":
        sys.stdout.write(f"REPRODUCED: exit code {res.get('exit_code')} ({res.get('runner')})\n")
        return 0
    if res.get("status") == "deferred-to-coder":
        sys.stdout.write("REPRO-DEFERRED: the root runner could not run; the coder performs phase 1 at CODED\n")
        return 1
    sys.stdout.write(f"REPRO-MISSING: {res.get('error')} ({res.get('runner')})\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())

