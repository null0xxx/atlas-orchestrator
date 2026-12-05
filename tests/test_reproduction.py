"""Tests for B4 (#43): Bugfix reproduction through the restricted runner."""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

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
                coder_dispatch_id="coder-pass-0",
                coder_assigned_id="coder-pass-0",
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
            self.assertEqual(entry["dispatch_id"], "coder-pass-0")
            self.assertEqual(entry["stage"], "CODED")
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


def _git_repo(parent: pathlib.Path) -> tuple[pathlib.Path, str]:
    """A one-commit git repository under ``parent``: ``(repo, head_sha)``."""
    repo = parent / "repo"
    repo.mkdir()
    for cmd in (["git", "init", "-b", "main"],
                ["git", "config", "user.name", "test"],
                ["git", "config", "user.email", "test@example.com"]):
        subprocess.run(cmd, cwd=str(repo), check=True, capture_output=True)
    (repo / "f.txt").write_text("initial")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=str(repo), check=True, capture_output=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(repo), text=True).strip()
    return repo, sha


class TestBaselineWorktreeLifecycle(unittest.TestCase):
    """Verify disposable baseline worktree creation and cleanup."""

    def test_create_and_cleanup_baseline_worktree(self):
        with tempfile.TemporaryDirectory() as td:
            repo, head_sha = _git_repo(pathlib.Path(td))
            base = repo / ".atlas"

            wt, err = reproduction.create_baseline_worktree(
                str(repo), "sess1", head_sha, base_dir=str(base))
            self.assertIsNone(err)
            self.assertIsNotNone(wt)
            self.assertEqual(pathlib.Path(wt), base.resolve() / "sess1" / "baseline-worktree")
            self.assertTrue(os.path.isdir(wt))

            # Cleanup
            reproduction.cleanup_baseline_worktree(wt, str(repo), "sess1")
            self.assertFalse(os.path.exists(wt))

    def test_create_baseline_worktree_missing_sha_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td) / ".atlas"
            wt, err = reproduction.create_baseline_worktree(td, "sess1", None, base_dir=str(base))
            self.assertIsNone(wt)
            self.assertEqual(err, "missing baseline_sha")
            self.assertFalse(base.exists())


class TestBaselineWorktreeLivesInTheRunDirectory(unittest.TestCase):
    """#61: the worktree is built under the RUN the key resolves to, not under the handle.

    Since A1 (#29) ``$ATLAS_SESSION_ID`` is a session HANDLE: the run it names lives at
    ``.atlas/<run_id>/`` and is found through the session's active pointer. The worktree
    used to be joined onto the raw handle, landing in ``.atlas/<session>/`` -- outside the
    run, shared by every run of the session.
    """

    SESSION = "session-abc"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.td = pathlib.Path(self._tmp.name).resolve()
        self.repo, self.sha = _git_repo(self.td)
        self.base = self.repo / ".atlas"

    def _start(self, base: pathlib.Path) -> str:
        run_id = ctxstore.start_run(str(base), self.SESSION, {
            "intent": "fix bug", "success_criteria": ["a"], "scope_paths": ["."],
            "verify_cmd": "true", "baseline_sha": self.sha})
        self.assertNotEqual(run_id, self.SESSION)
        return run_id

    def test_a_session_handle_builds_the_worktree_under_the_run_id(self):
        run_id = self._start(self.base)
        wt, err = reproduction.create_baseline_worktree(
            str(self.repo), self.SESSION, self.sha, base_dir=str(self.base))
        self.addCleanup(reproduction.cleanup_baseline_worktree, wt, str(self.repo))
        self.assertIsNone(err)
        self.assertEqual(pathlib.Path(wt), self.base / run_id / "baseline-worktree")
        self.assertTrue((pathlib.Path(wt) / "f.txt").is_file())
        # nothing is created under the handle: that directory is not the run
        self.assertFalse((self.base / self.SESSION).exists())

    def test_cleanup_removes_the_worktree_from_the_run_directory(self):
        run_id = self._start(self.base)
        wt, _ = reproduction.create_baseline_worktree(
            str(self.repo), self.SESSION, self.sha, base_dir=str(self.base))
        reproduction.cleanup_baseline_worktree(wt, str(self.repo), self.SESSION)
        self.assertFalse((self.base / run_id / "baseline-worktree").exists())
        self.assertTrue((self.base / run_id / "state.json").is_file())  # the run itself survives
        listed = subprocess.check_output(["git", "worktree", "list"], cwd=str(self.repo), text=True)
        self.assertNotIn("baseline-worktree", listed)

    def test_each_run_of_a_session_gets_its_own_worktree_directory(self):
        first = self._start(self.base)
        wt1, _ = reproduction.create_baseline_worktree(
            str(self.repo), self.SESSION, self.sha, base_dir=str(self.base))
        self.addCleanup(reproduction.cleanup_baseline_worktree, wt1, str(self.repo))
        second = self._start(self.base)
        self.assertNotEqual(first, second)
        # the first run's worktree is still registered; the second does not collide with it
        wt2, err = reproduction.create_baseline_worktree(
            str(self.repo), self.SESSION, self.sha, base_dir=str(self.base))
        self.addCleanup(reproduction.cleanup_baseline_worktree, wt2, str(self.repo))
        self.assertIsNone(err)
        self.assertEqual(pathlib.Path(wt1), self.base / first / "baseline-worktree")
        self.assertEqual(pathlib.Path(wt2), self.base / second / "baseline-worktree")

    def test_a_key_with_no_session_pointer_is_taken_literally(self):
        # legacy runs (run id == session id) and explicit run ids keep their directory
        wt, err = reproduction.create_baseline_worktree(
            str(self.repo), "legacy-run", self.sha, base_dir=str(self.base))
        self.addCleanup(reproduction.cleanup_baseline_worktree, wt, str(self.repo))
        self.assertIsNone(err)
        self.assertEqual(pathlib.Path(wt), self.base / "legacy-run" / "baseline-worktree")

    def test_an_explicit_base_dir_is_the_one_the_handle_is_resolved_in(self):
        # the pointer lives in the ledger base, so that is where the run -- and the worktree -- is
        other = self.td / "elsewhere" / ".atlas"
        run_id = self._start(other)
        wt, err = reproduction.create_baseline_worktree(
            str(self.repo), self.SESSION, self.sha, base_dir=str(other))
        self.addCleanup(reproduction.cleanup_baseline_worktree, wt, str(self.repo))
        self.assertIsNone(err)
        self.assertEqual(pathlib.Path(wt), other / run_id / "baseline-worktree")
        self.assertFalse((self.repo / ".atlas").exists())

    def test_an_unsafe_key_is_refused_and_nothing_is_created(self):
        for bad in ("../escape", "a/b", "sessions", "", "s/tasks/../x", None):
            with self.subTest(bad=bad):
                wt, err = reproduction.create_baseline_worktree(
                    str(self.repo), bad, self.sha, base_dir=str(self.base))
                self.assertIsNone(wt)
                self.assertIn("unsafe run key", err)
        self.assertFalse(self.base.exists())
        self.assertFalse((self.repo / "escape").exists())
        listed = subprocess.check_output(["git", "worktree", "list"], cwd=str(self.repo), text=True)
        self.assertEqual(len(listed.strip().splitlines()), 1)

    def test_the_ledger_base_has_no_second_default(self):
        # The pipelines default ``base_dir`` to the cwd-relative ".atlas"; a helper default of
        # ``<repo_root>/.atlas`` would be a second answer whenever cwd != repo_root, so the
        # helpers take the base their caller resolved and have no default of their own.
        with self.assertRaises(TypeError):
            reproduction.create_baseline_worktree(str(self.repo), "legacy-run", self.sha)
        with self.assertRaises(TypeError):
            reproduction.baseline_worktree_path("legacy-run")
        self.assertFalse(self.base.exists())
        listed = subprocess.check_output(["git", "worktree", "list"], cwd=str(self.repo), text=True)
        self.assertEqual(len(listed.strip().splitlines()), 1)

    def test_the_path_is_resolved_from_the_key_and_the_base_alone(self):
        # no repo root goes in: the base is the only directory the key is resolved in
        run_id = self._start(self.base)
        self.assertEqual(reproduction.baseline_worktree_path(self.SESSION, self.base),
                         self.base / run_id / "baseline-worktree")
        self.assertEqual(reproduction.baseline_worktree_path("legacy-run", str(self.base)),
                         self.base / "legacy-run" / "baseline-worktree")
        with self.assertRaises(ValueError):
            reproduction.baseline_worktree_path("../escape", self.base)

    def test_a_relative_base_dir_yields_an_absolute_path(self):
        # the path is handed to ``git -C <repo> worktree add``, which would read a relative
        # one against the REPO, not the cwd the base was given in -- so it is made absolute here
        run_id = self._start(self.base)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.repo)
        path = reproduction.baseline_worktree_path(self.SESSION, ".atlas")
        self.assertTrue(path.is_absolute())
        self.assertEqual(path, self.base / run_id / "baseline-worktree")
        wt, err = reproduction.create_baseline_worktree(
            str(self.repo), self.SESSION, self.sha, base_dir=".atlas")
        self.addCleanup(reproduction.cleanup_baseline_worktree, wt, str(self.repo))
        self.assertIsNone(err)
        self.assertEqual(pathlib.Path(wt), path)

    def test_the_pipeline_reproduces_in_the_run_directory_worktree_and_removes_it(self):
        run_id = self._start(self.base)
        seen: dict = {}

        def fake_run(cmd, cwd, **_kw):
            seen["cwd"] = pathlib.Path(cwd)
            seen["existed"] = (pathlib.Path(cwd) / "f.txt").is_file()
            return {"command": list(cmd), "ran": True, "timed_out": False, "exit_code": 1,
                    "observed_failure": "AssertionError", "is_reproduced": True,
                    "is_environmental_error": False, "isolated": True, "evidence_gap": None,
                    "isolrun_result": {}}

        with mock.patch.object(reproduction, "run_reproduction", side_effect=fake_run):
            res = reproduction.execute_reproduction_pipeline(
                {"archetype": "bugfix", "baseline_sha": self.sha}, session_id=self.SESSION,
                repo_root=str(self.repo), base_dir=str(self.base), repro_cmd=["false"])

        self.assertEqual(res["status"], "reproduced")
        self.assertEqual(seen["cwd"], self.base / run_id / "baseline-worktree")
        self.assertTrue(seen["existed"])
        self.assertFalse(seen["cwd"].exists())                    # disposable: removed afterwards
        self.assertFalse((self.base / self.SESSION).exists())     # never under the handle
        # the artifact and the worktree were addressed through the same run directory
        self.assertTrue((self.base / run_id / "repro.json").is_file())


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



class TestPhaseOneAtGroundedFallbackAtCoded(unittest.TestCase):
    """Spec table: phase 1 is the root runner's at GROUNDED; the coder fallback is CODED's,
    under the coder's dispatch id."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.td.name)
        self.base = str(self.root / ".atlas")
        self.run = ctxstore.start_run(self.base, "sess-repro", {
            "intent": "fix", "success_criteria": ["c"], "scope_paths": ["bug.py"],
            "verify_cmd": "python3 bug.py", "baseline_sha": ""})
        ctxstore.advance(self.base, self.run, "INTENT_CAPTURED")
        ctxstore.advance(self.base, self.run, "TRIAGED", archetype="bugfix")
        (self.root / "bug.py").write_text("import sys; sys.exit(1)\n", encoding="utf-8")
        self.cmd = ["python3", str(self.root / "bug.py")]

    def tearDown(self):
        self.td.cleanup()

    def _ledger(self):
        return activation_contract.load_activations(self.base, self.run)

    def _pipeline(self, **kw):
        return reproduction.execute_reproduction_pipeline(
            {"archetype": "bugfix"}, session_id=self.run, repo_root=str(self.root),
            coder_worktree=str(self.root), base_dir=self.base, repro_cmd=self.cmd, **kw)

    def test_the_root_runner_records_all_three_layers_at_grounded(self):
        res = self._pipeline(root_runner_available=True)
        self.assertEqual(res["runner"], "root")
        ledger = self._ledger()
        for layer in ("selected", "loaded", "observed"):
            (e,) = [x for x in ledger[layer] if x["skill"] == "diagnosing-bugs"]
            self.assertEqual(e["dispatch_id"], "repro-root", layer)
            self.assertEqual(e["details"]["assigned_id"], "repro-root", layer)
            if layer != "loaded":
                self.assertEqual((e["stage"], e["role"]), ("GROUNDED", "root"), layer)

    def test_a_root_runner_that_cannot_run_defers_to_the_coder_and_runs_nothing_else(self):
        calls = []

        def boom(*a, **k):
            calls.append(k.get("runner_type"))
            raise RuntimeError("no runner")
        orig = reproduction.run_reproduction
        reproduction.run_reproduction = boom
        try:
            res = self._pipeline(root_runner_available=True)
        finally:
            reproduction.run_reproduction = orig
        self.assertEqual(calls, ["root"])
        self.assertEqual(res["status"], "deferred-to-coder")
        self.assertEqual(ctxstore.read_artifact(self.base, self.run, "repro.json")["status"], "deferred-to-coder")
        (ob,) = self._ledger()["observed"]
        self.assertEqual((ob["stage"], ob["role"], ob["dispatch_id"], ob["status"], ob["reason"]),
                         ("GROUNDED", "root", "repro-root", "MISSING", "root-runner-unavailable"))

    def test_the_coder_fallback_is_recorded_at_coded_under_the_coder_dispatch(self):
        res = self._pipeline(root_runner_available=False, coder_dispatch_id="conv-c1",
                             coder_assigned_id="coder-pass-0")
        self.assertEqual((res["runner"], res["status"]), ("coder", "reproduced"))
        ledger = self._ledger()
        (ob,) = ledger["observed"]
        self.assertEqual((ob["stage"], ob["role"], ob["dispatch_id"], ob["details"]["assigned_id"]),
                         ("CODED", "elite-coder", "conv-c1", "coder-pass-0"))
        self.assertEqual(ledger["selected"], [])  # the coder's own CODED row is recorded at its dispatch

    def test_the_coder_fallback_refuses_a_missing_or_malformed_coder_id(self):
        for kw in ({}, {"coder_dispatch_id": "conv-c1"}, {"coder_assigned_id": "coder-pass-0"},
                   {"coder_dispatch_id": "pending", "coder_assigned_id": "coder-pass-0"},
                   {"coder_dispatch_id": "conv-c1", "coder_assigned_id": "scout-grounded-1"}):
            with self.subTest(**kw):
                with self.assertRaises(ValueError):
                    self._pipeline(root_runner_available=False, **kw)
        self.assertEqual(self._ledger()["observed"], [])

    def test_the_cli_fallback_reads_the_coder_dispatch_from_the_ledger(self):
        args = ["--session", self.run, "--base-dir", self.base, "--repo-root", str(self.root),
                "--cmd", "python3 bug.py", "--no-root-runner", "--worktree", str(self.root)]
        self.assertEqual(reproduction.main(args), 2)  # no coder dispatch recorded for this pass yet
        self.assertEqual(self._ledger()["observed"], [])
        activation_contract.record_coder_dispatch(self.base, self.run, 0, host="claude", archetype="bugfix")
        self.assertEqual(reproduction.main(args), 0)
        (ob,) = self._ledger()["observed"]
        self.assertEqual((ob["stage"], ob["dispatch_id"], ob["details"]["assigned_id"]),
                         ("CODED", "coder-pass-0", "coder-pass-0"))

    def test_the_cli_is_not_applicable_on_a_non_bugfix_run(self):
        run = ctxstore.start_run(self.base, "sess-feat", {
            "intent": "add", "success_criteria": ["c"], "scope_paths": ["x"], "verify_cmd": "true",
            "baseline_sha": ""})
        ctxstore.advance(self.base, run, "INTENT_CAPTURED")
        ctxstore.advance(self.base, run, "TRIAGED", archetype="feature")
        self.assertEqual(reproduction.main(["--session", run, "--base-dir", self.base,
                                            "--repo-root", str(self.root)]), 0)
        self.assertEqual(activation_contract.load_activations(self.base, run)["observed"], [])
        with self.assertRaises(FileNotFoundError):
            ctxstore.read_artifact(self.base, run, "repro.json")


class TestTargetEnvContainment(unittest.TestCase):
    """Verify reproduction sanitizes the plugin env via proccap.target_env()."""

    @staticmethod
    def _make_capturing_runner(captured: dict, stderr: str):
        def fake_run_restricted(argv, **kwargs):
            captured["env"] = kwargs.get("env")
            return {
                "isolated": True,
                "gaps": [],
                "command": {
                    "ran": True,
                    "timed_out": False,
                    "returncode": 1,
                    "stdout": "",
                    "stderr": stderr,
                },
            }

        return fake_run_restricted

    def test_run_reproduction_passes_sanitized_target_env_to_isolrun(self):
        captured: dict = {}
        fake_run_restricted = self._make_capturing_runner(
            captured,
            "AssertionError: expected 42 got 0\n",
        )

        ambient = {
            "PYTHONSAFEPATH": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONPATH": "/fake/plugin/root",
            "ATLAS_ORIG_PYTHONPATH": "/target/app",
        }
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, ambient, clear=False):
                with mock.patch.object(isolrun, "run_restricted", side_effect=fake_run_restricted):
                    res = reproduction.run_reproduction(
                        ["python3", "-m", "unittest", "discover", "-s", "tests"],
                        cwd=td,
                        runner_type="root",
                    )

        self.assertTrue(res["is_reproduced"])
        env = captured["env"]
        self.assertIsInstance(env, dict)
        self.assertNotIn("PYTHONSAFEPATH", env)
        self.assertNotIn("PYTHONNOUSERSITE", env)
        self.assertNotIn("ATLAS_ORIG_PYTHONPATH", env)
        self.assertEqual(env.get("PYTHONPATH"), "/target/app")
        self.assertNotIn("/fake/plugin/root", env.get("PYTHONPATH", ""))

    def test_run_reproduction_respects_explicit_env_override(self):
        captured: dict = {}
        fake_run_restricted = self._make_capturing_runner(
            captured,
            "AssertionError\n",
        )

        custom_env = {"PATH": os.environ.get("PATH", "/usr/bin"), "CUSTOM_FLAG": "yes"}
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(isolrun, "run_restricted", side_effect=fake_run_restricted):
                reproduction.run_reproduction(
                    ["python3", "-m", "unittest", "discover", "-s", "tests"],
                    cwd=td,
                    env=custom_env,
                )

        self.assertEqual(captured["env"], custom_env)

    def test_unittest_discover_without_top_level_reproduces_assertion_not_import_error_under_safepath(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            (root / "mypkg").mkdir()
            (root / "mypkg" / "__init__.py").write_text("VALUE = 0\n", encoding="utf-8")
            vendor = root / "vendor"
            vendor.mkdir()
            (vendor / "vmod.py").write_text("EXPECTED = 42\n", encoding="utf-8")
            tests_dir = root / "tests"
            tests_dir.mkdir()
            (tests_dir / "test_bug.py").write_text(
                "import unittest\n"
                "from mypkg import VALUE\n"
                "from vmod import EXPECTED\n"
                "class TestBug(unittest.TestCase):\n"
                "    def test_repro(self):\n"
                "        self.assertEqual(VALUE, EXPECTED)\n",
                encoding="utf-8",
            )

            ambient = {
                "PYTHONSAFEPATH": "1",
                "PYTHONNOUSERSITE": "1",
                "PYTHONPATH": "/fake/plugin/root",
                "ATLAS_ORIG_PYTHONPATH": str(vendor),
            }
            with mock.patch.dict(os.environ, ambient, clear=False):
                res = reproduction.run_reproduction(
                    [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                    cwd=str(root),
                    runner_type="root",
                )

        self.assertTrue(res["is_reproduced"], res["observed_failure"])
        self.assertEqual(res["exit_code"], 1)
        self.assertIn("AssertionError", res["observed_failure"])
        self.assertNotIn("ModuleNotFoundError", res["observed_failure"])


if __name__ == "__main__":
    unittest.main()
