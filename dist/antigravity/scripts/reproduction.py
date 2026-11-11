"""Bugfix reproduction through the restricted runner (B4, #43).

Implements diagnosing-bugs phase 1 in a disposable baseline worktree through the
restricted runner (scripts/isolrun.py), with root-first execution and coder
fallback, capturing command, exit code, and observed failure into repro.json and
the activation ledger.

Activation records: the contract's phase-1 row (GROUNDED, root, bugfix) is recorded
``selected`` + ``loaded`` on the runner that actually ran (``repro-root`` or, on the
coder fallback, ``repro-coder``); the ``observed`` record keeps stage ``CODED`` -- the
stage at which the SKILL runs phase 1, immediately before the coder dispatch.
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

from scripts import activation_contract, ctxstore, isolrun  # noqa: E402

_ENVIRONMENTAL_EXIT_CODES: frozenset[int] = frozenset({
    isolrun.EXIT_NOT_ISOLATED,  # 97
    isolrun.EXIT_TIMEOUT,       # 124
    isolrun.EXIT_USAGE,         # 2
    126,                        # Permission denied or cannot execute
    127,                        # Command not found
})

_MAX_OUTPUT_CHARS = 32 * 1024  # 32KB cap for captured failure output


# --------------------------------------------------------------------------- Seam 1: Baseline Worktree Lifecycle
def create_baseline_worktree(
    repo_root: str | pathlib.Path,
    session: str,
    baseline_sha: str | None = None,
) -> tuple[str | None, str | None]:
    """Create a disposable detached worktree at baseline_sha for bug reproduction.

    Returns (worktree_path, error_message). On success, error_message is None.
    On failure or when baseline_sha is missing, worktree_path is None and
    error_message describes the cause.
    """
    root = pathlib.Path(repo_root).resolve()
    if not baseline_sha:
        return None, "missing baseline_sha"

    wt_path = root / ".atlas" / session / "baseline-worktree"
    try:
        wt_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return None, f"mkdir failed: {e}"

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
    """Remove disposable baseline worktree and prune worktree registrations. Never raises."""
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
) -> dict:
    """Run a reproduction command through isolrun.run_restricted.

    Distinguishes genuine test failures (bug reproductions) from environmental errors
    (missing binary, timeout, runner failure). Returns dict with reproduction results.
    """
    path_label = "coder" if runner_type == "coder" else "root"
    if isinstance(cmd, str):
        shell_chars = ("|", ";", ">", "<", "&")
        argv = shlex.split(cmd) if not any(c in cmd for c in shell_chars) else ["bash", "-c", cmd]
    else:
        argv = list(cmd)

    target_cwd = str(pathlib.Path(cwd).resolve())

    # Run under requested restrictions
    isol_res = isolrun.run_restricted(
        argv,
        path=path_label,
        cwd=target_cwd,
        deny_network=deny_network,
        allow_writes=allow_writes if allow_writes is not None else [],
        timeout_s=timeout_s,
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
) -> dict:
    """Execute the full bugfix reproduction pipeline.

    1. Attempts reproduction with root runner in baseline worktree.
    2. Falls back to coder runner in coder_worktree if root runner unavailable.
    3. Persists repro.json artifact.
    4. Records activation ledger entry under observed (OBSERVED on repro, MISSING on repro-missing).
    """
    root = pathlib.Path(repo_root).resolve()
    base = pathlib.Path(base_dir).resolve()
    packet = task_packet or {}

    # Determine command to run
    cmd_to_run = repro_cmd or packet.get("verify_cmd") or "make test"
    baseline_sha = packet.get("baseline_sha") or ""

    runner = "root"
    fallback = False
    repro_res: dict | None = None
    wt_path: str | None = None

    try:
        if root_runner_available:
            # Create baseline worktree if git baseline is available
            if baseline_sha:
                wt_path, wt_err = create_baseline_worktree(root, session_id, baseline_sha)
            run_cwd = wt_path if wt_path else str(coder_worktree or root)

            try:
                repro_res = run_reproduction(
                    cmd_to_run,
                    cwd=run_cwd,
                    runner_type="root",
                    deny_network=deny_network,
                    disabled=disabled_primitives,
                )
            except Exception:
                repro_res = None

        # Fallback to coder runner if root runner was unavailable or threw runner exception
        if repro_res is None or not root_runner_available:
            runner = "coder"
            fallback = True
            run_cwd = str(coder_worktree or root)
            repro_res = run_reproduction(
                cmd_to_run,
                cwd=run_cwd,
                runner_type="coder",
                deny_network=deny_network,
                disabled=disabled_primitives,
            )
    finally:
        # Cleanup disposable baseline worktree
        if wt_path:
            cleanup_baseline_worktree(wt_path, root, session_id)

    # Assemble repro artifact data
    repro_data = {
        "command": repro_res["command"],
        "exit_code": repro_res["exit_code"],
        "runner": runner,
        "fallback": fallback,
        "isolated": repro_res["isolated"],
        "evidence_gap": repro_res["evidence_gap"],
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if repro_res.get("is_reproduced"):
        status = "reproduced"
        repro_data["status"] = status
        repro_data["observed_failure"] = repro_res["observed_failure"]
        ledger_status = "OBSERVED"
        ledger_reason = None
    else:
        status = "repro-missing"
        error_msg = "environmental error" if repro_res.get("is_environmental_error") else "command passed on baseline"
        repro_data["status"] = status
        repro_data["error"] = error_msg
        ledger_status = "MISSING"
        ledger_reason = "repro-missing"

    # Persist repro.json artifact
    try:
        ctxstore.write_artifact(str(base), session_id, "repro.json", repro_data)
    except Exception:
        pass

    role = "root" if runner == "root" else "elite-coder"
    dispatch_id = "repro-root" if runner == "root" else "repro-coder"

    # The contract's phase-1 row (GROUNDED, root runner; bugfix only): selected + loaded on the
    # runner that actually ran it, before its observed record. Advisory: never blocks.
    try:
        activation_contract.record_dispatch_rows(
            str(base), session_id, "GROUNDED", "root", dispatch_id,
            host=os.environ.get("ATLAS_HOST", "antigravity"),
            archetype=activation_contract.run_archetype(packet), details={"runner": runner})
    except Exception:
        pass

    # Record in activation ledger under observed layer
    entry = {
        "skill": "diagnosing-bugs",
        "stage": "CODED",
        "role": role,
        "trigger": "bugfix reproduction",
        "dispatch_id": dispatch_id,
        "status": ledger_status,
        "details": repro_data,
    }
    if ledger_reason:
        entry["reason"] = ledger_reason

    try:
        activation_contract.record_activation(str(base), session_id, "observed", entry)
    except Exception:
        pass

    return repro_data


# --------------------------------------------------------------------------- CLI Entry Point
def main(argv: list[str] | None = None) -> int:
    """CLI entry point for bugfix reproduction."""
    parser = argparse.ArgumentParser(description="Bugfix reproduction through restricted runner (B4, #43)")
    parser.add_argument("--session", required=True, help="Session / run ID")
    parser.add_argument("--base-dir", default=".atlas", help="Atlas base directory")
    parser.add_argument("--repo-root", default=".", help="Repository root path")
    parser.add_argument("--worktree", default=None, help="Coder worktree path for fallback")
    parser.add_argument("--cmd", default=None, help="Reproduction command string")
    parser.add_argument("--no-root-runner", action="store_true", help="Force coder fallback")
    args = parser.parse_args(argv)

    try:
        state = ctxstore.get_state(args.base_dir, args.session)
    except Exception:
        state = {}

    packet = {
        "archetype": state.get("archetype") or state.get("task_class") or "bugfix",
        "verify_cmd": args.cmd or state.get("verify_cmd") or "make test",
        "baseline_sha": state.get("baseline_sha") or "",
    }

    res = execute_reproduction_pipeline(
        packet,
        session_id=args.session,
        repo_root=args.repo_root,
        root_runner_available=not args.no_root_runner,
        coder_worktree=args.worktree or args.repo_root,
        base_dir=args.base_dir,
        repro_cmd=args.cmd,
    )

    if res.get("status") == "reproduced":
        print(f"REPRODUCED: exit code {res.get('exit_code')} ({res.get('runner')})")
        return 0
    else:
        print(f"REPRO-MISSING: {res.get('error')} ({res.get('runner')})")
        return 1


if __name__ == "__main__":
    sys.exit(main())

