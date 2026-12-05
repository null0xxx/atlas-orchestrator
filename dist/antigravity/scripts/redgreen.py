"""Red-to-green differential for test-first evidence (B5, #44).

Runs new and changed tests against the baseline source in a disposable baseline
worktree and against the change under restricted execution (scripts/isolrun.py).
Marks red-to-green as OBSERVED only when the baseline fails with an assertion failure
confirmed by a supported test runner, the change passes with test count > 0 and
evidence that the selected tests ran, and the requested runner isolation is proved.
Otherwise tests-ran is OBSERVED (if tests ran) and red-to-green is claimed-only.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import time

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import activation_contract, ctxstore, dispatchlog, isolrun, langfloor, presnap, proccap, reproduction, runsignal  # noqa: E402

_ENVIRONMENTAL_EXIT_CODES: frozenset[int] = frozenset({
    isolrun.EXIT_NOT_ISOLATED,  # 97
    isolrun.EXIT_TIMEOUT,       # 124
    isolrun.EXIT_USAGE,         # 2
    126,                        # Permission denied or cannot execute
    127,                        # Command not found
})

_MAX_OUTPUT_CHARS = 32 * 1024  # 32KB cap for captured output

# Runtime crash signatures (unhandled exceptions, not assertions)
_CRASH_PATTERNS: tuple[str, ...] = (
    "ZeroDivisionError:",
    "TypeError:",
    "AttributeError:",
    "NameError:",
    "KeyError:",
    "IndexError:",
    "ValueError:",
    "RuntimeError:",
    "UnboundLocalError:",
    "RecursionError:",
    "MemoryError:",
    "Segmentation fault",
    "SIGSEGV",
    "panic:",
)


# --------------------------------------------------------------------------- Seam 1: Test Discovery & Hashing
def discover_new_and_changed_tests(
    repo_root: str | pathlib.Path,
    baseline_sha: str | None,
    change_root: str | pathlib.Path,
    test_glob: str | list[str] | None = None,
) -> tuple[list[str], str]:
    """Find test files in change_root that are newly added or modified relative to baseline_sha.

    Returns (sorted_relative_paths, tests_content_sha256_hash).
    """
    root = pathlib.Path(repo_root).resolve()
    c_root = pathlib.Path(change_root).resolve()

    patterns: list[str] = []
    if isinstance(test_glob, str):
        patterns = [test_glob]
    elif isinstance(test_glob, (list, tuple)):
        patterns = list(test_glob)
    if not patterns:
        patterns = ["tests/test_*.py", "test_*.py", "*_test.py", "tests/**/test_*.py"]

    candidate_rel_paths: list[str] = []
    for p in c_root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(c_root).as_posix()
        if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(p.name, pat) for pat in patterns):
            candidate_rel_paths.append(rel)

    selected_tests: list[str] = []

    if not baseline_sha:
        selected_tests = sorted(candidate_rel_paths)
    else:
        for rel in sorted(candidate_rel_paths):
            try:
                disk_content = (c_root / rel).read_bytes()
                res = subprocess.run(
                    ["git", "-C", str(root), "show", f"{baseline_sha}:{rel}"],
                    capture_output=True,
                    timeout=15,
                )
                if res.returncode != 0:
                    selected_tests.append(rel)
                else:
                    if res.stdout != disk_content:
                        selected_tests.append(rel)
            except (subprocess.SubprocessError, OSError):
                selected_tests.append(rel)

    selected_tests = sorted(set(selected_tests))

    hasher = hashlib.sha256()
    for rel in selected_tests:
        hasher.update(rel.encode("utf-8"))
        test_path = c_root / rel
        if test_path.is_file():
            hasher.update(test_path.read_bytes())
        else:
            hasher.update(b"")

    return selected_tests, hasher.hexdigest()


# --------------------------------------------------------------------------- Seam 2: Differential Step Execution
def _is_test_evidenced(t_rel: str, cmd_str: str, output: str) -> bool:
    """True iff there is specific evidence that t_rel was executed or collected by the runner.

    Does NOT accept matching directory names (e.g. 'tests/') or a single file match
    as evidence for other files.
    """
    t_path = pathlib.PurePosixPath(t_rel)
    rel_posix = t_path.as_posix()
    name = t_path.name
    stem = t_path.stem
    mod_repr = rel_posix.replace("/", ".").removesuffix(".py")

    # 1. Exact file or relative path passed as distinct argument in command line
    # Matches e.g. "python3 tests/test_calc.py" or "/abs/path/tests/test_calc.py"
    arg_pattern = re.compile(
        r'(?:^|[\s\'"/])' + re.escape(rel_posix) + r'(?:$|[\s\'"])'
        r'|(?:^|[\s\'"/])' + re.escape(name) + r'(?:$|[\s\'"])'
    )
    if arg_pattern.search(cmd_str):
        return True

    # Also module syntax in command, e.g. -m tests.test_calc
    if re.search(r'(?:^|[\s\'"])' + re.escape(mod_repr) + r'(?:$|[\s\'"])', cmd_str):
        return True

    # 2. Runner execution records in output
    # Unittest verbose / summary lines:
    if re.search(r'\([^)]*\b' + re.escape(stem) + r'\b[^)]*\)\s*\.\.\.\s*(?:ok|FAIL|ERROR|skipped)', output):
        return True
    if re.search(r'(?:FAIL|ERROR):\s+\w+\s+\([^)]*\b' + re.escape(stem) + r'\b[^)]*\)', output):
        return True
    if re.search(r'File\s+["\'][^"\']*\b' + re.escape(name) + r'["\']', output):
        return True

    # Pytest execution/collection lines:
    if re.search(r'\b' + re.escape(rel_posix) + r'(?:::|\s+[\.sFExX]+|\s+(?:PASSED|FAILED|SKIPPED|ERROR))', output):
        return True
    if re.search(r'\b' + re.escape(name) + r'(?:::|\s+[\.sFExX]+|\s+(?:PASSED|FAILED|SKIPPED|ERROR))', output):
        return True

    # Jest / Vitest / Node test runner lines:
    if re.search(r'(?:PASS|FAIL)\s+.*\b' + re.escape(name), output):
        return True

    # Cargo test:
    if re.search(r'test\s+\b' + re.escape(stem) + r'::', output):
        return True

    # Go test:
    if re.search(r'(?:=== RUN|---\s+(?:PASS|FAIL)):\s+\w*' + re.escape(stem), output, re.IGNORECASE):
        return True

    return False


def _detect_runner_assertion(output: str) -> bool:
    """True iff output contains an assertion failure confirmed by a supported runner or traceback.

    Requires corroboration from runner failure markers or an active Python traceback;
    rejects uncorroborated text like bare 'assert' or 'Expected:'.
    """
    # 1. Python traceback ending with AssertionError:
    if "Traceback (most recent call last):" in output and bool(
        re.search(r"^\s*AssertionError(?::|\s*$)", output, re.MULTILINE)
    ):
        return True

    # 2. Python unittest failure records:
    has_ut_fail = bool(re.search(r"^FAIL:\s+\w+", output, re.MULTILINE))
    has_ut_failures = bool(re.search(r"FAILED\s+\((?:.*, )?failures=[1-9]", output))
    if (has_ut_fail or has_ut_failures) and (
        "AssertionError" in output
        or bool(re.search(r"self\.assert\w+", output))
        or "assertion failed" in output.lower()
    ):
        return True

    # 3. Pytest failure records:
    has_pytest_fail = bool(re.search(r"^FAILED\s+\S+", output, re.MULTILINE))
    has_pytest_failures = "=== FAILURES ===" in output or "=== short test summary info ===" in output
    has_pytest_assert = (
        bool(re.search(r"^E\s+assert\b", output, re.MULTILINE))
        or bool(re.search(r"^E\s+AssertionError", output, re.MULTILINE))
        or "AssertionError" in output
    )
    if (has_pytest_fail or has_pytest_failures) and has_pytest_assert:
        return True

    # 4. Cargo test failure records:
    if "test result: FAILED" in output and (
        "assertion failed:" in output or ("panicked at" in output and "assertion" in output)
    ):
        return True

    # 5. Go test failure records:
    if bool(re.search(r"^--- FAIL:\s+\w+", output, re.MULTILINE)) and (
        "assert" in output.lower()
        or "!=" in output
        or "expected" in output.lower()
        or "got" in output.lower()
    ):
        return True

    # 6. Jest / Vitest / Node test runner lines:
    if (bool(re.search(r"^\s*FAIL\s+\S+", output, re.MULTILINE)) or "ERR_ASSERTION" in output) and (
        "expect(" in output or "AssertionError" in output or "ERR_ASSERTION" in output
    ):
        return True

    return False


def _detect_runner_crash(output: str) -> bool:
    """True iff output contains an unhandled runtime crash or runner error."""
    if any(p in output for p in _CRASH_PATTERNS):
        return True
    if bool(re.search(r"FAILED\s+\((?:.*, )?errors=[1-9]", output)):
        return True
    if bool(re.search(r"^ERROR:\s+\w+", output, re.MULTILINE)):
        return True
    if bool(re.search(r"\b[1-9]\d*\s+errors?\b", output)):
        return True
    return False


def run_differential_step(
    cmd: str | list[str],
    cwd: str | pathlib.Path,
    runner_type: str = "root",
    deny_network: bool = True,
    allow_writes: list[str] | None = None,
    timeout_s: float = 600,
    disabled: object = (),
    selected_tests: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> dict:
    """Run tests under isolrun.run_restricted and classify output status.

    Returns dict with status ('green', 'red_assertion', 'runtime_crash', 'mixed_failure',
    'syntax_error', 'generic_failure', 'no_tests_run', 'selected_tests_not_run',
    'import_error', 'dependency_error', 'timeout', 'environmental_error'), exit_code,
    output, test_count, selected_tests_evidenced, and isolation details.

    Unless ``env`` is explicitly provided, uses :func:`proccap.target_env` so the
    plugin's session-wide ``PYTHONSAFEPATH`` / ``PYTHONNOUSERSITE`` switches and
    pinned ``PYTHONPATH`` do not leak into the target's test runner.
    """
    path_label = "coder" if runner_type == "coder" else "root"
    if isinstance(cmd, str):
        shell_chars = ("|", ";", ">", "<", "&")
        argv = shlex.split(cmd) if not any(c in cmd for c in shell_chars) else ["bash", "-c", cmd]
    else:
        argv = list(cmd)

    target_cwd = str(pathlib.Path(cwd).resolve())
    child_env = proccap.target_env() if env is None else env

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

    cmd_str = " ".join(argv) if isinstance(argv, list) else str(cmd)

    # Resolve runner tags for language-aware runner counting
    runner_tags = langfloor.resolve_runner_tag(cmd_str, target_cwd)
    parsed_count, _ = runsignal.count(combined_output, runner_tags)

    if parsed_count == 0:
        ut_match = re.search(r"Ran\s+(\d+)\s+tests?", combined_output)
        pytest_match = re.search(r"(\d+)\s+passed", combined_output)
        jest_match = re.search(r"Tests:\s+(\d+)\s+passed", combined_output)
        cargo_match = re.search(r"test result: ok\.\s+(\d+)\s+passed", combined_output)
        go_match = re.findall(r"^=== RUN\s+", combined_output, re.MULTILINE)
        if ut_match:
            parsed_count = int(ut_match.group(1))
        elif pytest_match:
            parsed_count = int(pytest_match.group(1))
        elif jest_match:
            parsed_count = int(jest_match.group(1))
        elif cargo_match:
            parsed_count = int(cargo_match.group(1))
        elif go_match:
            parsed_count = len(go_match)
        elif rc == 0 and (
            "... ok" in combined_output
            or "PASSED" in combined_output
            or re.search(r"^\s*(?:OK|PASS|PASSED)\b", combined_output, re.MULTILINE)
        ):
            parsed_count = 1

    # Check evidence that selected tests executed
    selected_evidenced = True
    if selected_tests:
        for t in selected_tests:
            if not _is_test_evidenced(t, cmd_str, combined_output):
                selected_evidenced = False
                break

    is_exec_failure = (
        "FileNotFoundError" in stderr
        or "could not start:" in stderr
        or "command not found" in stderr.lower()
        or "isolrun-landlock:" in stderr
        or "No such file or directory" in stderr
    )

    is_syntax_error = "SyntaxError:" in combined_output

    is_import_error = (
        "ImportError:" in combined_output
        or "ModuleNotFoundError:" in combined_output
    )

    is_dependency_error = (
        "DistributionNotFound" in combined_output
        or "VersionConflict" in combined_output
    )

    is_env_error = (
        not ran
        or rc in _ENVIRONMENTAL_EXIT_CODES
        or is_exec_failure
    )

    has_assertion = _detect_runner_assertion(combined_output)
    has_crash = _detect_runner_crash(combined_output)

    # Classify status
    if timed_out or rc == 124:
        status = "timeout"
    elif is_env_error:
        status = "environmental_error"
    elif is_syntax_error:
        status = "syntax_error"
    elif is_import_error:
        status = "import_error"
    elif is_dependency_error:
        status = "dependency_error"
    elif rc == 0:
        if parsed_count <= 0:
            status = "no_tests_run"
        elif not selected_evidenced:
            status = "selected_tests_not_run"
        else:
            status = "green"
    elif has_assertion and has_crash:
        status = "mixed_failure"
    elif has_assertion:
        status = "red_assertion"
    elif has_crash:
        status = "runtime_crash"
    else:
        status = "generic_failure"

    isolated = bool(isol_res.get("isolated", False))
    gaps = isol_res.get("gaps", [])
    evidence_gap = None
    if not isolated:
        evidence_gap = "Isolation evidence gap: restrictions could not be fully proved: " + (
            "; ".join(gaps) if gaps else "restricted runner reported unisolated"
        )

    return {
        "command": argv,
        "status": status,
        "exit_code": rc,
        "output": combined_output,
        "ran": ran,
        "timed_out": timed_out,
        "test_count": parsed_count,
        "selected_tests_evidenced": selected_evidenced,
        "isolated": isolated,
        "evidence_gap": evidence_gap,
        "isolrun_result": isol_res,
    }


# --------------------------------------------------------------------------- Seam 3: Pipeline & Ledger
def execute_differential_pipeline(
    task_packet: dict,
    session_id: str,
    repo_root: str | pathlib.Path,
    change_root: str | pathlib.Path,
    baseline_sha: str | None = None,
    base_dir: str = ".atlas",
    test_cmd: str | list[str] | None = None,
    disabled_primitives: object = (),
    deny_network: bool = True,
) -> dict:
    """Execute the full red-to-green differential pipeline.

    1. Discovers new and changed test files between baseline and change.
    2. Overlays them onto a disposable baseline worktree.
    3. Executes the test suite on both baseline and change under restricted execution.
    4. Evaluates whether red-to-green was observed.
    5. Records exact working tree state and persists redgreen.json and ledger entries.
    Guarantees baseline worktree cleanup on all exit paths.
    """
    root = pathlib.Path(repo_root).resolve()
    c_root = pathlib.Path(change_root).resolve()
    base = pathlib.Path(base_dir).resolve()
    packet = task_packet or {}

    b_sha = baseline_sha or packet.get("baseline_sha") or ""
    cmd_to_run = test_cmd or packet.get("verify_cmd") or "make test"
    test_glob = packet.get("test_glob")

    # 1. Discover new and changed tests
    test_files, tests_hash = discover_new_and_changed_tests(
        repo_root=root,
        baseline_sha=b_sha,
        change_root=c_root,
        test_glob=test_glob,
    )

    # 2. Record exact working tree state for change_root
    change_sha = ""
    is_dirty = False
    try:
        res = subprocess.run(
            ["git", "-C", str(c_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0:
            change_sha = res.stdout.strip()
    except Exception:
        change_sha = ""

    try:
        st_res = subprocess.run(
            ["git", "-C", str(c_root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if st_res.returncode == 0:
            is_dirty = bool(st_res.stdout.strip())
    except Exception:
        is_dirty = False

    tree_snap = presnap.snapshot(str(c_root))
    files_snap = presnap.snapshot_files(str(c_root)) if not tree_snap else {}

    working_tree_state = {
        "head_sha": change_sha,
        "tree_snapshot": tree_snap,
        "is_dirty": is_dirty,
        "files_count": len(files_snap) if files_snap else None,
    }

    wt_path: str | None = None
    baseline_res: dict | None = None
    change_res: dict | None = None

    try:
        if not test_files:
            differential = "claimed-only"
            status = "no-tests-collected"
            reason = "no-tests-collected"
        elif not b_sha:
            differential = "claimed-only"
            status = "missing-baseline-sha"
            reason = "missing-baseline-sha"
        else:
            wt_path, wt_err = reproduction.create_baseline_worktree(
                root, session_id, b_sha, base_dir=base)
            if not wt_path:
                differential = "claimed-only"
                status = "worktree-creation-failed"
                reason = wt_err or "worktree-creation-failed"
            else:
                wt_root = pathlib.Path(wt_path)
                for rel in test_files:
                    src_file = c_root / rel
                    dst_file = wt_root / rel
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_file, dst_file)

                baseline_res = run_differential_step(
                    cmd_to_run,
                    cwd=wt_path,
                    runner_type="root",
                    deny_network=deny_network,
                    disabled=disabled_primitives,
                    selected_tests=test_files,
                )

                change_res = run_differential_step(
                    cmd_to_run,
                    cwd=c_root,
                    runner_type="root",
                    deny_network=deny_network,
                    disabled=disabled_primitives,
                    selected_tests=test_files,
                )

                b_stat = baseline_res.get("status")
                c_stat = change_res.get("status")

                both_isolated = bool(baseline_res.get("isolated") and change_res.get("isolated"))
                has_isolation_gap = not both_isolated

                if b_stat == "red_assertion" and c_stat == "green":
                    if has_isolation_gap:
                        differential = "claimed-only"
                        status = "isolation-unproven"
                        reason = "isolation-gap"
                    else:
                        differential = "red-to-green"
                        status = "observed"
                        reason = None
                elif b_stat == "green" and c_stat == "green":
                    differential = "claimed-only"
                    status = "baseline-passed"
                    reason = "baseline-passed"
                elif b_stat in (
                    "import_error",
                    "syntax_error",
                    "runtime_crash",
                    "mixed_failure",
                    "generic_failure",
                    "no_tests_run",
                    "selected_tests_not_run",
                ):
                    differential = "claimed-only"
                    status = b_stat.replace("_", "-")
                    reason = b_stat.replace("_", "-")
                elif b_stat in ("timeout", "environmental_error"):
                    differential = "claimed-only"
                    status = b_stat
                    reason = b_stat
                elif c_stat != "green":
                    differential = "claimed-only"
                    status = "change-failed"
                    reason = f"change-{c_stat}"
                else:
                    differential = "claimed-only"
                    status = "unobserved"
                    reason = f"baseline={b_stat}, change={c_stat}"
    finally:
        if wt_path:
            reproduction.cleanup_baseline_worktree(wt_path, root, session_id)

    both_isolated = bool(
        (baseline_res or {}).get("isolated", False) and (change_res or {}).get("isolated", False)
    )
    gaps: list[str] = []
    if baseline_res and baseline_res.get("evidence_gap"):
        gaps.append(f"baseline: {baseline_res['evidence_gap']}")
    if change_res and change_res.get("evidence_gap"):
        gaps.append(f"change: {change_res['evidence_gap']}")
    evidence_gap = "; ".join(gaps) if gaps else None

    diff_data = {
        "differential": differential,
        "status": status,
        "baseline_sha": b_sha,
        "change_sha": change_sha,
        "working_tree_state": working_tree_state,
        "tests_hash": tests_hash,
        "command": cmd_to_run,
        "test_files": test_files,
        "baseline_result": baseline_res,
        "change_result": change_res,
        "isolated": both_isolated,
        "evidence_gap": evidence_gap,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    # Persist artifact and record ledger; surface any persistence errors explicitly
    persistence_errors: list[str] = []

    try:
        ctxstore.write_artifact(str(base), session_id, "redgreen.json", diff_data)
    except Exception as exc:
        persistence_errors.append(f"redgreen.json artifact persistence failed: {exc}")

    try:
        if differential == "red-to-green" and status == "observed" and both_isolated:
            ok = activation_contract.record_activation(
                str(base),
                session_id,
                "observed",
                {
                    "skill": "tdd",
                    "dispatch_id": dispatchlog.DIFFERENTIAL_ID,
                    "role": "root",
                    "status": "OBSERVED",
                    "details": {
                        "differential": "red-to-green",
                        "tests_hash": tests_hash,
                        "baseline_sha": b_sha,
                        "change_sha": change_sha,
                    },
                },
            )
            if not ok:
                persistence_errors.append("activation ledger recording for tdd OBSERVED failed")
        elif status == "baseline-passed":
            ok = activation_contract.record_activation(
                str(base),
                session_id,
                "observed",
                {
                    "skill": "tests-ran",
                    "dispatch_id": dispatchlog.DIFFERENTIAL_ID,
                    "role": "root",
                    "status": "OBSERVED",
                    "details": {
                        "differential": "claimed-only",
                        "tests_hash": tests_hash,
                        "baseline_sha": b_sha,
                        "change_sha": change_sha,
                        "reason": "baseline-passed",
                    },
                },
            )
            if not ok:
                persistence_errors.append("activation ledger recording for tests-ran OBSERVED failed")
        else:
            ok = activation_contract.record_activation(
                str(base),
                session_id,
                "observed",
                {
                    "skill": "tdd",
                    "dispatch_id": dispatchlog.DIFFERENTIAL_ID,
                    "role": "root",
                    "status": "MISSING",
                    "reason": reason or status,
                    "details": {
                        "differential": "claimed-only",
                        "tests_hash": tests_hash,
                        "baseline_sha": b_sha,
                    },
                },
            )
            if not ok:
                persistence_errors.append(f"activation ledger recording for tdd MISSING ({reason or status}) failed")
    except Exception as exc:
        persistence_errors.append(f"activation ledger recording failed: {exc}")

    if persistence_errors:
        diff_data["persistence_errors"] = persistence_errors

    return diff_data


# --------------------------------------------------------------------------- CLI Entry Point
def main(argv: list[str] | None = None) -> int:
    """CLI entry point for red-to-green differential."""
    parser = argparse.ArgumentParser(description="Red-to-green differential for test-first evidence (B5, #44)")
    parser.add_argument("--session", required=True, help="Session / run ID")
    parser.add_argument("--base-dir", default=".atlas", help="Atlas base directory")
    parser.add_argument("--repo-root", default=".", help="Repository root path")
    parser.add_argument("--change-root", default=".", help="Change root path")
    parser.add_argument("--baseline-sha", default=None, help="Baseline commit SHA")
    parser.add_argument("--cmd", default=None, help="Test execution command string")
    args = parser.parse_args(argv)

    try:
        state = ctxstore.get_state(args.base_dir, args.session)
    except Exception:
        state = {}

    packet = {
        "baseline_sha": args.baseline_sha or state.get("baseline_sha") or "",
        "verify_cmd": args.cmd or state.get("verify_cmd") or "make test",
        "test_glob": state.get("test_glob"),
    }

    res = execute_differential_pipeline(
        packet,
        session_id=args.session,
        repo_root=args.repo_root,
        change_root=args.change_root,
        baseline_sha=packet["baseline_sha"],
        base_dir=args.base_dir,
        test_cmd=args.cmd,
    )

    if res.get("persistence_errors"):
        print(f"RED-TO-GREEN PERSISTENCE-ERROR: {res.get('persistence_errors')}")
        return 1

    if res.get("status") == "observed" and res.get("differential") == "red-to-green":
        print(f"RED-TO-GREEN OBSERVED: {res.get('tests_hash')}")
        return 0
    else:
        print(f"RED-TO-GREEN CLAIMED-ONLY: {res.get('status')}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
