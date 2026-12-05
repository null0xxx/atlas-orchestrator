"""Tests for B5 (#44): Red-to-green differential for test-first evidence."""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from unittest import mock

from scripts import activation_contract, ctxstore, isolrun, redgreen


class TestTestDiscoverySeam(unittest.TestCase):
    """Unit tests for Seam 1: test discovery and hashing."""

    def test_discover_new_and_changed_tests_finds_tests_and_computes_hash(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)

            # Baseline commit with one existing test
            test_dir = repo / "tests"
            test_dir.mkdir()
            t1 = test_dir / "test_existing.py"
            t1.write_text("def test_old(): pass\n")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)
            res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True)
            baseline_sha = res.stdout.strip()

            # Create change root with modified test_existing.py and added test_new.py and non-test foo.py
            change_root = pathlib.Path(td) / "change"
            change_root.mkdir()
            c_tests = change_root / "tests"
            c_tests.mkdir()
            (c_tests / "test_existing.py").write_text("def test_old(): assert False\n")
            (c_tests / "test_new.py").write_text("def test_new_feature(): assert 1 == 1\n")
            (change_root / "foo.py").write_text("x = 1\n")

            test_files, tests_hash = redgreen.discover_new_and_changed_tests(
                repo_root=repo,
                baseline_sha=baseline_sha,
                change_root=change_root,
                test_glob="tests/test_*.py",
            )

            self.assertIn("tests/test_existing.py", test_files)
            self.assertIn("tests/test_new.py", test_files)
            self.assertNotIn("foo.py", test_files)
            self.assertEqual(len(tests_hash), 64)  # sha256 hex string


class TestDifferentialExecutionSeam(unittest.TestCase):
    """Unit tests for Seam 2: running tests and classifying results."""

    def test_run_differential_step_classifies_green_only_with_positive_test_count_and_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            # Script that runs a test and reports test output
            script = pathlib.Path(td) / "test_calc.py"
            script.write_text("print('test_add ... ok\\n\\nRan 1 test in 0.001s\\n\\nOK')")
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["test_calc.py"],
            )
            self.assertEqual(res["status"], "green")
            self.assertEqual(res["exit_code"], 0)
            self.assertGreater(res["test_count"], 0)
            self.assertTrue(res["selected_tests_evidenced"])

    def test_run_differential_step_exit_0_without_tests_is_not_green(self):
        with tempfile.TemporaryDirectory() as td:
            # Bare exit 0 with no tests run
            script = pathlib.Path(td) / "empty.py"
            script.write_text("import sys; sys.exit(0)")
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["test_calc.py"],
            )
            self.assertEqual(res["status"], "no_tests_run")
            self.assertEqual(res["exit_code"], 0)
            self.assertEqual(res["test_count"], 0)

    def test_run_differential_step_selected_tests_not_evidenced_is_not_green(self):
        with tempfile.TemporaryDirectory() as td:
            # Runs unrelated test, selected test not evidenced
            script = pathlib.Path(td) / "test_unrelated.py"
            script.write_text("print('test_other ... ok\\n\\nRan 1 test in 0.001s\\n\\nOK')")
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["tests/test_feature.py"],
            )
            self.assertEqual(res["status"], "selected_tests_not_run")

    def test_run_differential_step_classifies_red_assertion_on_confirmed_assertion(self):
        with tempfile.TemporaryDirectory() as td:
            script = pathlib.Path(td) / "run_fail.py"
            script.write_text("assert False, 'expected True got False'\n")
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["run_fail.py"],
            )
            self.assertEqual(res["status"], "red_assertion")
            self.assertEqual(res["exit_code"], 1)
            self.assertIn("AssertionError", res["output"])

    def test_run_differential_step_rejects_unanchored_error_text_without_test_runner(self):
        with tempfile.TemporaryDirectory() as td:
            # Script just printing error text or 'Expected:' without a test traceback
            script = pathlib.Path(td) / "fake_fail.py"
            script.write_text("import sys; sys.stderr.write('AssertionError: fake error\\nExpected: 5\\n'); sys.exit(1)")
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["fake_fail.py"],
            )
            self.assertEqual(res["status"], "generic_failure")
            self.assertEqual(res["exit_code"], 1)

    def test_run_differential_step_classifies_mixed_assertion_and_crash_as_mixed_failure(self):
        with tempfile.TemporaryDirectory() as td:
            # Real unittest suite where one test fails an assertion and another crashes
            script = pathlib.Path(td) / "test_mixed.py"
            script.write_text(
                "import unittest\n"
                "class TestMixed(unittest.TestCase):\n"
                "    def test_assert(self):\n"
                "        self.assertEqual(1, 2)\n"
                "    def test_crash(self):\n"
                "        1 / 0\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n"
            )
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["test_mixed.py"],
            )
            self.assertEqual(res["status"], "mixed_failure")
            self.assertEqual(res["exit_code"], 1)

    def test_run_differential_step_partial_selected_tests_execution_is_not_green(self):
        with tempfile.TemporaryDirectory() as td:
            # Two tests selected, but command/output only ran one of them
            t1 = pathlib.Path(td) / "test_one.py"
            t1.write_text("print('test_one ... ok\\n\\nRan 1 test in 0.001s\\n\\nOK')")
            t2 = pathlib.Path(td) / "test_two.py"
            t2.write_text("print('test_two ... ok\\n\\nRan 1 test in 0.001s\\n\\nOK')")
            res = redgreen.run_differential_step(
                ["python3", str(t1)],
                cwd=td,
                runner_type="root",
                selected_tests=["test_one.py", "test_two.py"],
            )
            self.assertEqual(res["status"], "selected_tests_not_run")
            self.assertFalse(res["selected_tests_evidenced"])

    def test_run_differential_step_directory_match_alone_does_not_evidence_selected_tests(self):
        with tempfile.TemporaryDirectory() as td:
            # Command names directory 'tests' but output is non-verbose with no test records
            sub = pathlib.Path(td) / "tests"
            sub.mkdir()
            script = sub / "test_foo.py"
            script.write_text("print('Ran 1 test in 0.001s\\n\\nOK')")
            res = redgreen.run_differential_step(
                ["python3", "-c", "import sys; print('Ran 1 test in 0.001s\\n\\nOK')"],
                cwd=td,
                runner_type="root",
                selected_tests=["tests/test_foo.py"],
            )
            self.assertEqual(res["status"], "selected_tests_not_run")
            self.assertFalse(res["selected_tests_evidenced"])

    def test_run_differential_step_all_selected_tests_evidenced_with_runner_records(self):
        with tempfile.TemporaryDirectory() as td:
            # Verbose runner output mentioning all selected tests
            output_script = pathlib.Path(td) / "run_all.py"
            output_script.write_text(
                "print('test_a (tests.test_a.TestA) ... ok\\n"
                "test_b (tests.test_b.TestB) ... ok\\n\\n"
                "Ran 2 tests in 0.002s\\n\\nOK')\n"
            )
            res = redgreen.run_differential_step(
                ["python3", str(output_script)],
                cwd=td,
                runner_type="root",
                selected_tests=["tests/test_a.py", "tests/test_b.py"],
            )
            self.assertEqual(res["status"], "green")
            self.assertTrue(res["selected_tests_evidenced"])
            self.assertEqual(res["test_count"], 2)

    def test_run_differential_step_classifies_runtime_crash_separately(self):
        with tempfile.TemporaryDirectory() as td:
            # Unhandled ZeroDivisionError is a crash, NOT a red_assertion
            script = pathlib.Path(td) / "crash.py"
            script.write_text("1 / 0\n")
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["crash.py"],
            )
            self.assertEqual(res["status"], "runtime_crash")
            self.assertEqual(res["exit_code"], 1)

    def test_run_differential_step_classifies_syntax_error_separately(self):
        with tempfile.TemporaryDirectory() as td:
            script = pathlib.Path(td) / "bad_syntax.py"
            script.write_text("def foo(\n")
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["bad_syntax.py"],
            )
            self.assertEqual(res["status"], "syntax_error")
            self.assertEqual(res["exit_code"], 1)

    def test_run_differential_step_classifies_generic_failure_separately(self):
        with tempfile.TemporaryDirectory() as td:
            # Generic exit 1 without assertion or crash output
            script = pathlib.Path(td) / "exit1.py"
            script.write_text("import sys; sys.exit(1)\n")
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["exit1.py"],
            )
            self.assertEqual(res["status"], "generic_failure")
            self.assertEqual(res["exit_code"], 1)

    def test_run_differential_step_classifies_import_error(self):
        with tempfile.TemporaryDirectory() as td:
            script = pathlib.Path(td) / "run_import_err.py"
            script.write_text("import sys; sys.stderr.write('ModuleNotFoundError: No module named nonexistent\\n'); sys.exit(1)")
            res = redgreen.run_differential_step(
                ["python3", str(script)],
                cwd=td,
                runner_type="root",
                selected_tests=["run_import_err.py"],
            )
            self.assertEqual(res["status"], "import_error")
            self.assertEqual(res["exit_code"], 1)

    def test_run_differential_step_classifies_environmental_error(self):
        with tempfile.TemporaryDirectory() as td:
            res = redgreen.run_differential_step(
                ["/nonexistent/binary/path/surely"],
                cwd=td,
                runner_type="root",
            )
            self.assertEqual(res["status"], "environmental_error")


class TestDifferentialPipeline(unittest.TestCase):
    """Unit tests for Seam 3: end-to-end pipeline and ledger recording."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.td.name) / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.repo, check=True)

        # Base implementation: add(a, b) returns 0 (unimplemented bug)
        src_dir = self.repo / "src"
        src_dir.mkdir()
        (src_dir / "calc.py").write_text("def add(a, b):\n    return 0\n")
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-m", "initial baseline"], cwd=self.repo, check=True, capture_output=True)
        res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True, check=True)
        self.baseline_sha = res.stdout.strip()

        # Change root with implementation fixed and new test added
        self.change_root = pathlib.Path(self.td.name) / "change"
        self.change_root.mkdir()
        c_src = self.change_root / "src"
        c_src.mkdir()
        (c_src / "calc.py").write_text("def add(a, b):\n    return a + b\n")

        c_tests = self.change_root / "tests"
        c_tests.mkdir()
        (c_tests / "test_calc.py").write_text(
            "import pathlib, sys\n"
            "sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))\n"
            "from src.calc import add\n"
            "assert add(2, 3) == 5, f'Expected 5 got {add(2, 3)}'\n"
            "print('OK')\n"
        )

        self.base_dir = pathlib.Path(self.td.name) / ".atlas"
        self.session_id = "sess-redgreen-test"
        ctxstore.init_run(
            str(self.base_dir),
            self.session_id,
            {
                "intent": "implement add",
                "verify_cmd": "python3 -m tests.test_calc",
                "baseline_sha": self.baseline_sha,
                "scope_paths": ["src/calc.py", "tests/test_calc.py"],
            },
        )

    def tearDown(self):
        self.td.cleanup()

    def test_pipeline_records_observed_red_to_green_on_test_first_fixture(self):
        res = redgreen.execute_differential_pipeline(
            task_packet={
                "baseline_sha": self.baseline_sha,
                "verify_cmd": "python3 -m unittest tests/test_calc.py",
            },
            session_id=self.session_id,
            repo_root=self.repo,
            change_root=self.change_root,
            baseline_sha=self.baseline_sha,
            base_dir=str(self.base_dir),
            test_cmd="python3 tests/test_calc.py",
        )

        self.assertEqual(res["differential"], "red-to-green")
        self.assertEqual(res["status"], "observed")
        self.assertEqual(res["baseline_result"]["status"], "red_assertion")
        self.assertEqual(res["change_result"]["status"], "green")
        self.assertEqual(res["baseline_sha"], self.baseline_sha)
        self.assertTrue(len(res["tests_hash"]) == 64)

        # Verify activations ledger
        ledger = activation_contract.load_activations(str(self.base_dir), self.session_id)
        observed_entries = ledger.get("observed", [])
        tdd_entries = [e for e in observed_entries if e.get("skill") == "tdd"]
        self.assertEqual(len(tdd_entries), 1)
        self.assertEqual(tdd_entries[0]["status"], "OBSERVED")
        self.assertEqual(tdd_entries[0]["details"]["differential"], "red-to-green")

        # Verify redgreen.json artifact exists
        art = ctxstore.read_artifact(str(self.base_dir), self.session_id, "redgreen.json")
        self.assertEqual(art["differential"], "red-to-green")
        self.assertEqual(art["status"], "observed")

    def test_pipeline_records_claimed_only_and_tests_ran_observed_when_baseline_passes(self):
        # Change baseline calc.py to already return a + b (already passing)
        subprocess.run(["git", "checkout", "HEAD"], cwd=self.repo, check=True)
        (self.repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        subprocess.run(["git", "commit", "-am", "baseline already passes"], cwd=self.repo, check=True)
        res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True, check=True)
        passing_baseline_sha = res.stdout.strip()

        session_id_pass = "sess-pass-baseline"
        ctxstore.init_run(
            str(self.base_dir),
            session_id_pass,
            {"intent": "implement add", "baseline_sha": passing_baseline_sha},
        )

        res = redgreen.execute_differential_pipeline(
            task_packet={"baseline_sha": passing_baseline_sha},
            session_id=session_id_pass,
            repo_root=self.repo,
            change_root=self.change_root,
            baseline_sha=passing_baseline_sha,
            base_dir=str(self.base_dir),
            test_cmd="python3 tests/test_calc.py",
        )

        self.assertEqual(res["differential"], "claimed-only")
        self.assertEqual(res["status"], "baseline-passed")
        self.assertEqual(res["baseline_result"]["status"], "green")
        self.assertEqual(res["change_result"]["status"], "green")

        # Verify activations ledger has tests-ran OBSERVED and tdd is not marked OBSERVED
        ledger = activation_contract.load_activations(str(self.base_dir), session_id_pass)
        observed = ledger.get("observed", [])
        tests_ran_entries = [e for e in observed if e.get("skill") == "tests-ran"]
        self.assertEqual(len(tests_ran_entries), 1)
        self.assertEqual(tests_ran_entries[0]["status"], "OBSERVED")
        tdd_observed = [e for e in observed if e.get("skill") == "tdd" and e.get("status") == "OBSERVED"]
        self.assertEqual(len(tdd_observed), 0)

    def test_pipeline_records_import_error_as_missing(self):
        # Change test in change_root to import a module nonexistent on baseline
        session_id_import = "sess-import-err"
        ctxstore.init_run(str(self.base_dir), session_id_import, {"intent": "import test"})

        (self.change_root / "tests" / "test_calc.py").write_text(
            "import nonexistent_lib_xyz\n"
        )

        res = redgreen.execute_differential_pipeline(
            task_packet={"baseline_sha": self.baseline_sha},
            session_id=session_id_import,
            repo_root=self.repo,
            change_root=self.change_root,
            baseline_sha=self.baseline_sha,
            base_dir=str(self.base_dir),
            test_cmd="python3 tests/test_calc.py",
        )

        self.assertEqual(res["differential"], "claimed-only")
        self.assertIn("import_error", res["baseline_result"]["status"])
        self.assertEqual(res["status"], "import-error")

    def test_pipeline_no_tests_collected_records_missing(self):
        # Empty test list
        session_id_empty = "sess-no-tests"
        ctxstore.init_run(str(self.base_dir), session_id_empty, {"intent": "no tests"})
        empty_change = pathlib.Path(self.td.name) / "change_empty"
        empty_change.mkdir()

        res = redgreen.execute_differential_pipeline(
            task_packet={"baseline_sha": self.baseline_sha, "test_glob": "tests/test_nonexistent_*.py"},
            session_id=session_id_empty,
            repo_root=self.repo,
            change_root=empty_change,
            baseline_sha=self.baseline_sha,
            base_dir=str(self.base_dir),
            test_cmd="make test",
        )
        self.assertEqual(res["differential"], "claimed-only")
        self.assertEqual(res["status"], "no-tests-collected")

    def test_pipeline_change_run_fails_records_change_failed(self):
        session_id_cfail = "sess-change-failed"
        ctxstore.init_run(str(self.base_dir), session_id_cfail, {"intent": "change fails"})

        # Make change root test also fail
        (self.change_root / "tests" / "test_calc.py").write_text(
            "assert False, 'failing assertion on change too'\n"
        )

        res = redgreen.execute_differential_pipeline(
            task_packet={"baseline_sha": self.baseline_sha},
            session_id=session_id_cfail,
            repo_root=self.repo,
            change_root=self.change_root,
            baseline_sha=self.baseline_sha,
            base_dir=str(self.base_dir),
            test_cmd="python3 tests/test_calc.py",
        )
        self.assertEqual(res["differential"], "claimed-only")
        self.assertEqual(res["status"], "change-failed")

    def test_pipeline_mixed_failure_records_claimed_only_and_missing_in_ledger(self):
        session_id_mixed = "sess-mixed"
        ctxstore.init_run(str(self.base_dir), session_id_mixed, {"intent": "mixed"})

        # Baseline calc returns 0, so test_assert fails assertion.
        # But test_crash raises ZeroDivisionError, creating a mixed failure.
        (self.change_root / "tests" / "test_calc.py").write_text(
            "import pathlib, sys, unittest\n"
            "sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))\n"
            "from src.calc import add\n"
            "class TestM(unittest.TestCase):\n"
            "    def test_assert(self):\n"
            "        self.assertEqual(add(2, 3), 5)\n"
            "    def test_crash(self):\n"
            "        1 / 0\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n"
        )

        res = redgreen.execute_differential_pipeline(
            task_packet={"baseline_sha": self.baseline_sha},
            session_id=session_id_mixed,
            repo_root=self.repo,
            change_root=self.change_root,
            baseline_sha=self.baseline_sha,
            base_dir=str(self.base_dir),
            test_cmd="python3 tests/test_calc.py",
        )
        self.assertEqual(res["differential"], "claimed-only")
        self.assertEqual(res["status"], "mixed-failure")

        # Verify ledger has tdd MISSING with mixed-failure reason
        ledger = activation_contract.load_activations(str(self.base_dir), session_id_mixed)
        observed = ledger.get("observed", [])
        tdd_entries = [e for e in observed if e.get("skill") == "tdd"]
        self.assertEqual(len(tdd_entries), 1)
        self.assertEqual(tdd_entries[0]["status"], "MISSING")
        self.assertEqual(tdd_entries[0]["reason"], "mixed-failure")

    def test_pipeline_unisolated_runner_forces_claimed_only_and_missing_in_ledger(self):
        session_id_uniso = "sess-uniso"
        ctxstore.init_run(str(self.base_dir), session_id_uniso, {"intent": "uniso"})

        # Disabled primitives force unisolated execution -> evidence_gap & claimed-only
        res = redgreen.execute_differential_pipeline(
            task_packet={"baseline_sha": self.baseline_sha},
            session_id=session_id_uniso,
            repo_root=self.repo,
            change_root=self.change_root,
            baseline_sha=self.baseline_sha,
            base_dir=str(self.base_dir),
            test_cmd="python3 tests/test_calc.py",
            disabled_primitives={"bwrap": True, "unshare": True},
        )
        self.assertFalse(res["isolated"])
        self.assertIsNotNone(res["evidence_gap"])
        self.assertEqual(res["differential"], "claimed-only")
        self.assertEqual(res["status"], "isolation-unproven")

        # Verify activations.json does NOT contain OBSERVED tdd
        ledger = activation_contract.load_activations(str(self.base_dir), session_id_uniso)
        observed = ledger.get("observed", [])
        tdd_observed = [e for e in observed if e.get("skill") == "tdd" and e.get("status") == "OBSERVED"]
        self.assertEqual(len(tdd_observed), 0)
        tdd_missing = [e for e in observed if e.get("skill") == "tdd" and e.get("status") == "MISSING"]
        self.assertEqual(len(tdd_missing), 1)
        self.assertIn("isolation", tdd_missing[0]["reason"].lower())

    def test_pipeline_records_working_tree_state_including_dirty_tree(self):
        session_id_dirty = "sess-dirty"
        ctxstore.init_run(str(self.base_dir), session_id_dirty, {"intent": "dirty"})

        # Make change_root a git repo with uncommitted changes
        subprocess.run(["git", "init", "-b", "main"], cwd=self.change_root, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=self.change_root, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.change_root, check=True)
        subprocess.run(["git", "add", "."], cwd=self.change_root, check=True)
        subprocess.run(["git", "commit", "-m", "committed change"], cwd=self.change_root, check=True, capture_output=True)

        # Now add uncommitted change (dirty)
        (self.change_root / "uncommitted.txt").write_text("dirty content\n")

        res = redgreen.execute_differential_pipeline(
            task_packet={"baseline_sha": self.baseline_sha},
            session_id=session_id_dirty,
            repo_root=self.repo,
            change_root=self.change_root,
            baseline_sha=self.baseline_sha,
            base_dir=str(self.base_dir),
            test_cmd="python3 tests/test_calc.py",
        )
        self.assertIn("working_tree_state", res)
        wt_state = res["working_tree_state"]
        self.assertTrue(wt_state["is_dirty"])
        self.assertIsNotNone(wt_state.get("tree_snapshot"))

    def test_pipeline_surfaces_persistence_errors_when_write_fails(self):
        session_id_bad = "sess-bad-persist"
        # Using a read-only or invalid directory for base_dir
        with tempfile.TemporaryDirectory() as td_ro:
            ro_base = pathlib.Path(td_ro) / "readonly"
            ro_base.mkdir(mode=0o444)  # read-only

            res = redgreen.execute_differential_pipeline(
                task_packet={"baseline_sha": self.baseline_sha},
                session_id=session_id_bad,
                repo_root=self.repo,
                change_root=self.change_root,
                baseline_sha=self.baseline_sha,
                base_dir=str(ro_base),
                test_cmd="python3 tests/test_calc.py",
            )
            # Must not swallow error: persistence_errors must be populated
            self.assertIn("persistence_errors", res)
            self.assertGreater(len(res["persistence_errors"]), 0)

    def test_pipeline_runs_the_baseline_in_the_run_directory_of_a_session_handle(self):
        # #61: the session handle resolves to a run; the baseline worktree is built under
        # that run's directory in the ledger base, never under <base>/<session>/.
        handle = "session-handle"
        run_id = ctxstore.start_run(str(self.base_dir), handle, {
            "intent": "implement add", "success_criteria": ["a"], "scope_paths": ["."],
            "verify_cmd": "true", "baseline_sha": self.baseline_sha})
        self.assertNotEqual(run_id, handle)
        seen = []

        def fake_step(_cmd, cwd, **_kw):
            seen.append((pathlib.Path(cwd), pathlib.Path(cwd).is_dir()))
            return {"status": "green", "isolated": True, "evidence_gap": None}

        with mock.patch("scripts.redgreen.run_differential_step", side_effect=fake_step):
            redgreen.execute_differential_pipeline(
                task_packet={"baseline_sha": self.baseline_sha},
                session_id=handle,
                repo_root=self.repo,
                change_root=self.change_root,
                baseline_sha=self.baseline_sha,
                base_dir=str(self.base_dir),
                test_cmd="python3 tests/test_calc.py",
            )

        wt_dir = self.base_dir.resolve() / run_id / "baseline-worktree"
        self.assertEqual(seen[0], (wt_dir, True))            # the baseline step ran inside it
        self.assertFalse(wt_dir.exists())                     # and it was removed afterwards
        self.assertFalse((self.base_dir / handle).exists())   # nothing under the handle
        self.assertFalse((self.repo / ".atlas" / handle).exists())

    def test_pipeline_cleans_up_worktree_on_failure(self):
        # Verify that if an exception is raised, worktree is cleaned up and exception propagates
        wt_dir = self.base_dir.resolve() / "sess-fail-clean" / "baseline-worktree"
        seen = []

        def crash(_cmd, cwd, **_kw):
            seen.append((pathlib.Path(cwd), pathlib.Path(cwd).is_dir()))
            raise RuntimeError("simulated step crash")

        with mock.patch("scripts.redgreen.run_differential_step", side_effect=crash):
            with self.assertRaises(RuntimeError):
                redgreen.execute_differential_pipeline(
                    task_packet={"baseline_sha": self.baseline_sha},
                    session_id="sess-fail-clean",
                    repo_root=self.repo,
                    change_root=self.change_root,
                    baseline_sha=self.baseline_sha,
                    base_dir=str(self.base_dir),
                    test_cmd="python3 tests/test_calc.py",
                )
        self.assertEqual(seen, [(wt_dir, True)])  # the worktree existed when the step crashed
        self.assertFalse(wt_dir.exists())


class TestDifferentialCli(unittest.TestCase):
    """Test CLI entry point."""

    def test_cli_returns_0_on_observed_and_1_on_claimed_only(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)

            (repo / "calc.py").write_text("def f(): return 0\n")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
            res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True)
            baseline_sha = res.stdout.strip()

            change = pathlib.Path(td) / "change"
            change.mkdir()
            (change / "calc.py").write_text("def f(): return 1\n")
            (change / "test_f.py").write_text("from calc import f; assert f() == 1\nprint('OK')\n")

            base = pathlib.Path(td) / ".atlas"
            ctxstore.init_run(str(base), "cli-sess-1", {"intent": "test"})

            # Observed red-to-green -> CLI returns 0
            rc = redgreen.main([
                "--session", "cli-sess-1",
                "--base-dir", str(base),
                "--repo-root", str(repo),
                "--change-root", str(change),
                "--baseline-sha", baseline_sha,
                "--cmd", "python3 test_f.py",
            ])
            self.assertEqual(rc, 0)

            # Baseline also passing -> CLI returns 1 (claimed-only)
            ctxstore.init_run(str(base), "cli-sess-2", {"intent": "test2"})
            rc2 = redgreen.main([
                "--session", "cli-sess-2",
                "--base-dir", str(base),
                "--repo-root", str(change),  # change as baseline -> already passes
                "--change-root", str(change),
                "--baseline-sha", "",
                "--cmd", "python3 test_f.py",
            ])
            self.assertEqual(rc2, 1)


class TestTargetEnvContainment(unittest.TestCase):
    """Verify redgreen sanitizes the plugin env via proccap.target_env()."""

    @staticmethod
    def _make_capturing_runner(captured: dict, stdout: str):
        def fake_run_restricted(argv, **kwargs):
            captured["env"] = kwargs.get("env")
            return {
                "isolated": True,
                "gaps": [],
                "command": {
                    "ran": True,
                    "timed_out": False,
                    "returncode": 0,
                    "stdout": stdout,
                    "stderr": "",
                },
            }

        return fake_run_restricted

    def test_run_differential_step_passes_sanitized_target_env_to_isolrun(self):
        captured: dict = {}
        fake_run_restricted = self._make_capturing_runner(
            captured,
            "test_x (tests.test_x.T) ... ok\n\nRan 1 test in 0.001s\n\nOK\n",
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
                    res = redgreen.run_differential_step(
                        ["python3", "-m", "unittest", "discover", "-s", "tests"],
                        cwd=td,
                        selected_tests=["tests/test_x.py"],
                    )

        self.assertEqual(res["status"], "green")
        env = captured["env"]
        self.assertIsInstance(env, dict)
        self.assertNotIn("PYTHONSAFEPATH", env)
        self.assertNotIn("PYTHONNOUSERSITE", env)
        self.assertNotIn("ATLAS_ORIG_PYTHONPATH", env)
        self.assertEqual(env.get("PYTHONPATH"), "/target/app")
        self.assertNotIn("/fake/plugin/root", env.get("PYTHONPATH", ""))

    def test_run_differential_step_respects_explicit_env_override(self):
        captured: dict = {}
        fake_run_restricted = self._make_capturing_runner(
            captured,
            "Ran 1 test in 0.001s\n\nOK\n",
        )

        custom_env = {"PATH": os.environ.get("PATH", "/usr/bin"), "CUSTOM_FLAG": "yes"}
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(isolrun, "run_restricted", side_effect=fake_run_restricted):
                redgreen.run_differential_step(
                    ["python3", "-m", "unittest", "discover", "-s", "tests"],
                    cwd=td,
                    env=custom_env,
                )

        self.assertEqual(captured["env"], custom_env)

    def test_unittest_discover_without_top_level_survives_ambient_safepath_and_plugin_pythonpath(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            (root / "mypkg").mkdir()
            (root / "mypkg" / "__init__.py").write_text("VALUE = 42\n", encoding="utf-8")
            vendor = root / "vendor"
            vendor.mkdir()
            (vendor / "vmod.py").write_text("EXTRA = 99\n", encoding="utf-8")
            tests_dir = root / "tests"
            tests_dir.mkdir()
            (tests_dir / "test_pkg.py").write_text(
                "import unittest\n"
                "from mypkg import VALUE\n"
                "from vmod import EXTRA\n"
                "class TestPkg(unittest.TestCase):\n"
                "    def test_imports(self):\n"
                "        self.assertEqual(VALUE + EXTRA, 141)\n",
                encoding="utf-8",
            )

            ambient = {
                "PYTHONSAFEPATH": "1",
                "PYTHONNOUSERSITE": "1",
                "PYTHONPATH": "/fake/plugin/root",
                "ATLAS_ORIG_PYTHONPATH": str(vendor),
            }
            with mock.patch.dict(os.environ, ambient, clear=False):
                res = redgreen.run_differential_step(
                    [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                    cwd=root,
                    runner_type="root",
                    selected_tests=["tests/test_pkg.py"],
                )

        self.assertEqual(res["status"], "green", res["output"])
        self.assertEqual(res["exit_code"], 0, res["output"])
        self.assertEqual(res["test_count"], 1)
        self.assertTrue(res["selected_tests_evidenced"])


if __name__ == "__main__":
    unittest.main()
