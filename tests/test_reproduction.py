"""Tests for B4 (#43): Bugfix reproduction through the restricted runner."""
from __future__ import annotations

import os
import pathlib
import subprocess
import tempfile
import unittest

from scripts import activation_contract, ctxstore, isolrun, reproduction, validate


class TestReproductionSeam(unittest.TestCase):
    """Unit tests for reproduction execution and isolation."""

    def test_successful_reproduction_records_observed_and_repro_json(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td) / ".atlas"
            run_id = "test-repro-happy"
            ctxstore.init_run(str(base), run_id, {"intent": "fix bug", "verify_cmd": "python3 bug.py"})

            # Create a bug script in td that fails with exit code 1 (real bug reproduction)
            bug_script = pathlib.Path(td) / "bug.py"
            bug_script.write_text("import sys; sys.stderr.write('AssertionError: expected 42 got 0\\n'); sys.exit(1)")

            res = reproduction.run_reproduction(
                ["python3", str(bug_script)],
                cwd=td,
                runner_type="root",
            )
            self.assertTrue(res["is_reproduced"])
            self.assertEqual(res["exit_code"], 1)
            self.assertIn("AssertionError", res["observed_failure"])

            # Execute pipeline to write repro.json and ledger entry
            task_packet = {
                "archetype": "bugfix",
                "intent": "fix bug in bug.py",
                "verify_cmd": f"python3 {bug_script}",
            }
            pipeline_res = reproduction.execute_reproduction_pipeline(
                task_packet,
                session_id=run_id,
                repo_root=td,
                root_runner_available=True,
                coder_worktree=td,
                base_dir=str(base),
                repro_cmd=["python3", str(bug_script)],
            )

            self.assertEqual(pipeline_res["status"], "reproduced")
            self.assertEqual(pipeline_res["runner"], "root")
            self.assertFalse(pipeline_res["fallback"])

            # Verify repro.json artifact
            repro_art = ctxstore.read_artifact(str(base), run_id, "repro.json")
            self.assertIsInstance(repro_art, dict)
            self.assertEqual(repro_art["status"], "reproduced")
            self.assertEqual(repro_art["exit_code"], 1)
            self.assertIn("AssertionError", repro_art["observed_failure"])
            self.assertEqual(repro_art["runner"], "root")

            # Verify activation ledger
            ledger = activation_contract.load_activations(str(base), run_id)
            observed = ledger.get("observed", [])
            self.assertEqual(len(observed), 1)
            entry = observed[0]
            self.assertEqual(entry["skill"], "diagnosing-bugs")
            self.assertEqual(entry["status"], "OBSERVED")
            self.assertEqual(entry["role"], "root")
            self.assertEqual(entry["dispatch_id"], "repro-root")
            self.assertEqual(entry["details"]["exit_code"], 1)

            # Validate entry schema
            errs = validate.validate(entry, "activation-entry")
            self.assertEqual(errs, [])

    def test_environmental_error_is_not_counted_as_reproduced(self):
        """Environmental errors (command not found 127, usage 2, timeout 124, etc.)

        must never be claimed as a successful bug reproduction.
        """
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td) / ".atlas"
            run_id = "test-repro-env-err"
            ctxstore.init_run(str(base), run_id, {"intent": "fix bug"})

            # Command that does not exist -> exit code 127
            res = reproduction.run_reproduction(
                ["/usr/bin/nonexistent_command_12345_xyz"],
                cwd=td,
                runner_type="root",
            )
            self.assertFalse(res["is_reproduced"])
            self.assertTrue(res["is_environmental_error"])

            pipeline_res = reproduction.execute_reproduction_pipeline(
                {"archetype": "bugfix"},
                session_id=run_id,
                repo_root=td,
                base_dir=str(base),
                repro_cmd=["/usr/bin/nonexistent_command_12345_xyz"],
            )

            self.assertEqual(pipeline_res["status"], "repro-missing")
            repro_art = ctxstore.read_artifact(str(base), run_id, "repro.json")
            self.assertEqual(repro_art["status"], "repro-missing")

            # Ledger must record MISSING with reason repro-missing
            ledger = activation_contract.load_activations(str(base), run_id)
            observed = ledger.get("observed", [])
            self.assertEqual(len(observed), 1)
            entry = observed[0]
            self.assertEqual(entry["status"], "MISSING")
            self.assertEqual(entry["reason"], "repro-missing")

            errs = validate.validate(entry, "activation-entry")
            self.assertEqual(errs, [])

    def test_clean_exit_zero_yields_repro_missing(self):
        """If verify_cmd passes on baseline (exit 0), the bug was NOT reproduced."""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td) / ".atlas"
            run_id = "test-repro-exit-zero"
            ctxstore.init_run(str(base), run_id, {"intent": "fix bug"})

            res = reproduction.run_reproduction(
                ["true"],
                cwd=td,
                runner_type="root",
            )
            self.assertFalse(res["is_reproduced"])
            self.assertEqual(res["exit_code"], 0)

            pipeline_res = reproduction.execute_reproduction_pipeline(
                {"archetype": "bugfix"},
                session_id=run_id,
                repo_root=td,
                base_dir=str(base),
                repro_cmd=["true"],
            )

            self.assertEqual(pipeline_res["status"], "repro-missing")
            repro_art = ctxstore.read_artifact(str(base), run_id, "repro.json")
            self.assertEqual(repro_art["status"], "repro-missing")

            ledger = activation_contract.load_activations(str(base), run_id)
            observed = ledger.get("observed", [])
            self.assertEqual(len(observed), 1)
            self.assertEqual(observed[0]["status"], "MISSING")
            self.assertEqual(observed[0]["reason"], "repro-missing")

    def test_root_runner_unavailable_triggers_coder_fallback(self):
        """When root runner is unavailable, coder fallback runs and is recorded as such."""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td) / ".atlas"
            run_id = "test-repro-coder-fallback"
            ctxstore.init_run(str(base), run_id, {"intent": "fix bug"})

            bug_script = pathlib.Path(td) / "bug_fail.py"
            bug_script.write_text("import sys; sys.stderr.write('ValueError: invalid index\\n'); sys.exit(1)")

            pipeline_res = reproduction.execute_reproduction_pipeline(
                {"archetype": "bugfix"},
                session_id=run_id,
                repo_root=td,
                root_runner_available=False,
                coder_worktree=td,
                base_dir=str(base),
                repro_cmd=["python3", str(bug_script)],
            )

            self.assertEqual(pipeline_res["status"], "reproduced")
            self.assertEqual(pipeline_res["runner"], "coder")
            self.assertTrue(pipeline_res["fallback"])

            # Verify repro.json
            repro_art = ctxstore.read_artifact(str(base), run_id, "repro.json")
            self.assertEqual(repro_art["runner"], "coder")
            self.assertTrue(repro_art["fallback"])

            # Verify ledger entry
            ledger = activation_contract.load_activations(str(base), run_id)
            observed = ledger.get("observed", [])
            self.assertEqual(len(observed), 1)
            entry = observed[0]
            self.assertEqual(entry["role"], "elite-coder")
            self.assertEqual(entry["dispatch_id"], "repro-coder")
            self.assertEqual(entry["status"], "OBSERVED")
            self.assertTrue(entry["details"]["fallback"])
            self.assertEqual(entry["details"]["runner"], "coder")

            errs = validate.validate(entry, "activation-entry")
            self.assertEqual(errs, [])

    def test_isolation_evidence_gap_recorded_when_unisolated(self):
        """When restrictions cannot be applied, isolation is recorded as False and gap noted."""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td) / ".atlas"
            run_id = "test-repro-unisolated"
            ctxstore.init_run(str(base), run_id, {"intent": "fix bug"})

            bug_script = pathlib.Path(td) / "bug_fail.py"
            bug_script.write_text("import sys; sys.exit(1)")

            # Force isolation failure by disabling primitives in isolrun
            res = reproduction.run_reproduction(
                ["python3", str(bug_script)],
                cwd=td,
                runner_type="root",
                disabled=("bwrap", "unshare", "landlock"),
                deny_network=True,
            )

            # Even if unisolated, if command failed on bug, it reproduces but records gap
            self.assertTrue(res["is_reproduced"])
            self.assertFalse(res["isolated"])
            self.assertIsNotNone(res["evidence_gap"])

            pipeline_res = reproduction.execute_reproduction_pipeline(
                {"archetype": "bugfix"},
                session_id=run_id,
                repo_root=td,
                root_runner_available=True,
                coder_worktree=td,
                base_dir=str(base),
                repro_cmd=["python3", str(bug_script)],
                disabled_primitives=("bwrap", "unshare", "landlock"),
                deny_network=True,
            )

            self.assertFalse(pipeline_res["isolated"])
            self.assertIsNotNone(pipeline_res["evidence_gap"])

            repro_art = ctxstore.read_artifact(str(base), run_id, "repro.json")
            self.assertFalse(repro_art["isolated"])
            self.assertIn("gap", repro_art["evidence_gap"].lower())

            ledger = activation_contract.load_activations(str(base), run_id)
            entry = ledger["observed"][0]
            self.assertFalse(entry["details"]["isolated"])
            self.assertIsNotNone(entry["details"]["evidence_gap"])


class TestBaselineWorktreeLifecycle(unittest.TestCase):
    """Verify disposable baseline worktree creation and cleanup."""

    def test_create_and_cleanup_baseline_worktree(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "test"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
            (repo / "f.txt").write_text("initial")
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "initial"], cwd=str(repo), check=True, capture_output=True)
            head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(repo), text=True).strip()

            wt, err = reproduction.create_baseline_worktree(str(repo), "sess1", head_sha)
            self.assertIsNone(err)
            self.assertIsNotNone(wt)
            self.assertTrue(os.path.isdir(wt))

            # Cleanup
            reproduction.cleanup_baseline_worktree(wt, str(repo), "sess1")
            self.assertFalse(os.path.exists(wt))

    def test_create_baseline_worktree_missing_sha_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            wt, err = reproduction.create_baseline_worktree(td, "sess1", None)
            self.assertIsNone(wt)
            self.assertEqual(err, "missing baseline_sha")


class TestReproductionCli(unittest.TestCase):
    """Test CLI entry point."""

    def test_cli_reproduction_exit_codes(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td) / ".atlas"
            run_id = "test-cli-repro"
            ctxstore.init_run(str(base), run_id, {"intent": "fix bug"})

            bug_script = pathlib.Path(td) / "bug_cli.py"
            bug_script.write_text("import sys; sys.exit(1)")

            # Clean bug repro -> CLI returns 0
            rc = reproduction.main([
                "--session", run_id,
                "--base-dir", str(base),
                "--repo-root", td,
                "--cmd", f"python3 {bug_script}",
            ])
            self.assertEqual(rc, 0)

            # Passing command -> CLI returns 1 (repro-missing)
            run_id_pass = "test-cli-pass"
            ctxstore.init_run(str(base), run_id_pass, {"intent": "fix bug"})
            rc = reproduction.main([
                "--session", run_id_pass,
                "--base-dir", str(base),
                "--repo-root", td,
                "--cmd", "true",
            ])
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
