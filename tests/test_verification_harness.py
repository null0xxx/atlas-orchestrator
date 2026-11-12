"""Behavioral unit tests for scripts.verification_harness (VerificationGate & VerificationVerdict).

Verifies VerificationGate.evaluate(worktree, packet) end-to-end:
1. Does-It-Run (Lens 5):
   - green test command passes gate
   - failing command fails gate with DOES-IT-RUN defect
   - zero test count fails gate
   - missing verify_cmd fails conservatively
   - custom runner port and exception handling
2. Stage 1 Full Deterministic Floor:
   - file changed outside scope_paths synthesizes out-of-scope defect and flips CORRECTNESS to "no"
   - SAST security scan defects flip SECURITY to "no" and fail gate
   - syntax or AST defects flip CODE-QUALITY to "no" and fail gate
   - docs_clean=False synthesizes docs-naming defect and fails gate
   - empty diff defect and residue path ignoring
3. Stage 2 Critic Schema & Consensus:
   - malformed critic payload produces schema errors and fails gate
   - valid critic with HIGH defect folds and flips dimension to "no", setting should_refine=True
   - refinement halts at MAX_PASSES=2 (should_refine=False on pass 2 or budget exhausted)
   - critic claiming reserved orchestrator defect ID (e.g. stale-verdict) fails schema validation
   - critic dissent and multi-critic consensus
4. VerificationVerdict and Gate Helpers:
   - data class methods, mappings, properties
   - module-level aliases and functional exports
   - aggregate and coverage_partition helpers
"""
from __future__ import annotations

import tempfile
import unittest
from typing import Any

from scripts import rubric, verification_harness
from scripts.verification_harness import (
    VerificationGate,
    VerificationVerdict,
    aggregate,
    coverage_partition,
    evaluate,
    final_status,
    gate,
    merge,
    should_refine,
)


def _clean_packet(**overrides: Any) -> dict[str, Any]:
    """Return a baseline task packet configured to pass all deterministic floors."""
    packet: dict[str, Any] = {
        "intent": "implement verified feature",
        "success_criteria": ["criterion 1"],
        "scope_paths": ["src/app.py"],
        "verify_cmd": "python3 -m unittest",
        "diff": "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n+x = 1\n",
        "changed_files": {"src/app.py": "x = 1\n"},
        "full_paths": ["src/app.py"],
        "docs_clean": True,
        "astlens_defects": [],
        "syntaxlens_defects": [],
        "sast_defects": [],
        "lint_defects": [],
        "reqcoverage_defects": [],
        "pathcheck_defects": [],
    }
    packet.update(overrides)
    return packet


def _green_runcheck(**overrides: Any) -> dict[str, Any]:
    """Return a successful runcheck result adhering to the V4 green bar."""
    rc: dict[str, Any] = {
        "ok": True,
        "returncode": 0,
        "test_count": 5,
        "new_tests_collected": True,
        "stdout_tail": "Ran 5 tests in 0.01s\nOK\n",
        "stderr_tail": "",
    }
    rc.update(overrides)
    return rc


_green_rc = _green_runcheck


def _valid_critic(
    dim_no: tuple[str, ...] = (),
    verdict: str = "OK",
    defects: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    **overrides: Any,
) -> dict[str, Any]:
    """Build a schema-compliant critic payload."""
    dims = {dim: "yes" for dim in rubric.DIMENSIONS}
    for dim in dim_no:
        dims[dim] = "no"
    critic: dict[str, Any] = {
        "dimensions": dims,
        "defects": list(defects),
        "verdict": verdict,
    }
    critic.update(overrides)
    return critic


class TestDoesItRunLens5(unittest.TestCase):
    """Lens 5 (Does-It-Run) verification behavior."""

    def test_green_test_command_passes_gate(self) -> None:
        """A clean build with passing tests passes the gate with DOES-IT-RUN 'yes'."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet()
            rc = _green_runcheck(test_count=12)

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=rc)

            self.assertEqual(verdict.status, "OK")
            self.assertEqual(verdict.verdict, "OK")
            self.assertTrue(verdict.ok)
            self.assertTrue(verdict.passed)
            self.assertFalse(verdict.should_refine)
            self.assertEqual(verdict.dimensions["DOES-IT-RUN"], "yes")
            self.assertEqual(verdict.defects, [])
            self.assertEqual(verdict.blocking_defects, [])
            self.assertEqual(verdict.schema_errors, [])

    def test_failing_command_fails_gate_with_does_it_run_defect(self) -> None:
        """A non-zero exit code fails gate with a CRITICAL DOES-IT-RUN defect."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet()
            rc = {
                "ok": False,
                "returncode": 1,
                "test_count": 3,
                "new_tests_collected": True,
                "stdout_tail": "Ran 3 tests\nFAILED (failures=1)\n",
                "stderr_tail": "AssertionError: expected True but got False",
            }

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=rc)

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertFalse(verdict.ok)
            self.assertEqual(verdict.dimensions["DOES-IT-RUN"], "no")

            defect_ids = [d.get("id") for d in verdict.defects]
            self.assertIn("runcheck", defect_ids)

            rc_defect = next(d for d in verdict.defects if d.get("id") == "runcheck")
            self.assertEqual(rc_defect.get("category"), "DOES-IT-RUN")
            self.assertEqual(rc_defect.get("severity"), "CRITICAL")
            self.assertIn(rc_defect, verdict.blocking_defects)

    def test_timed_out_command_fails_gate(self) -> None:
        """A timed-out command is marked ok=False and fails the gate."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet()
            rc = {
                "ok": False,
                "returncode": 124,
                "test_count": 0,
                "new_tests_collected": False,
                "stdout_tail": "",
                "stderr_tail": "Command timed out after 30 seconds",
            }

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=rc)

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["DOES-IT-RUN"], "no")
            self.assertTrue(any(d.get("id") == "runcheck" for d in verdict.defects))

    def test_zero_test_count_fails_gate(self) -> None:
        """Exit 0 with zero tests executed fails the V4 green bar."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet()
            rc = _green_runcheck(ok=True, returncode=0, test_count=0, new_tests_collected=False)

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=rc)

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["DOES-IT-RUN"], "no")
            self.assertTrue(any(d.get("id") == "runcheck" for d in verdict.defects))

    def test_missing_verify_cmd_fails_conservatively(self) -> None:
        """Missing or empty verify_cmd in an unmarked worktree fails conservatively."""
        with tempfile.TemporaryDirectory() as td:
            # Empty verify_cmd and no discoverable test runner in td
            packet = _clean_packet(verify_cmd="")

            verdict = VerificationGate.evaluate(td, packet)

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["DOES-IT-RUN"], "no")
            self.assertTrue(any(d.get("id") == "runcheck" for d in verdict.defects))

    def test_none_verify_cmd_fails_conservatively(self) -> None:
        """Packet with verify_cmd as None fails conservatively."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet(verify_cmd=None)

            verdict = VerificationGate.evaluate(td, packet)

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["DOES-IT-RUN"], "no")

    def test_custom_runner_invoked_and_honored(self) -> None:
        """A caller-provided runner function is invoked and its output dictates Lens 5."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet(verify_cmd="custom-test-cmd")
            calls: list[tuple[str, str]] = []

            def fake_runner(cmd: str, cwd: str, *args: Any) -> dict[str, Any]:
                calls.append((cmd, cwd))
                return _green_runcheck(test_count=7)

            verdict = VerificationGate.evaluate(td, packet, runner=fake_runner)

            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "custom-test-cmd")
            self.assertEqual(calls[0][1], str(td))
            self.assertEqual(verdict.status, "OK")
            self.assertEqual(verdict.dimensions["DOES-IT-RUN"], "yes")

    def test_runner_exception_handled_as_conservative_failure(self) -> None:
        """If runner raises an unhandled exception, evaluate safely catches and fails closed."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet()

            def exploding_runner(*args: Any) -> dict[str, Any]:
                raise RuntimeError("Runner crashed unexpectedly")

            verdict = VerificationGate.evaluate(td, packet, runner=exploding_runner)

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["DOES-IT-RUN"], "no")
            self.assertTrue(any(d.get("id") == "runcheck" for d in verdict.defects))


class TestStage1DeterministicFloor(unittest.TestCase):
    """Stage 1 Deterministic Floor tests (out-of-scope, SAST, AST/syntax, docs_clean)."""

    def test_file_changed_outside_scope_paths_synthesizes_out_of_scope_defect(self) -> None:
        """A file modified outside scope_paths synthesizes an out-of-scope defect and flips CORRECTNESS to 'no'."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet(
                scope_paths=["src/app.py"],
                full_paths=["src/app.py", "outside/evil.py"],
            )

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=_green_rc())

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["CORRECTNESS"], "no")

            oos_defects = [
                d for d in verdict.defects
                if d.get("id", "").startswith("out-of-scope:")
            ]
            self.assertEqual(len(oos_defects), 1)
            defect = oos_defects[0]
            self.assertEqual(defect.get("category"), "CORRECTNESS")
            self.assertEqual(defect.get("severity"), "HIGH")
            self.assertIn('"outside/evil.py"', defect.get("id", ""))
            self.assertIn(defect, verdict.blocking_defects)

    def test_whole_tree_scope_and_residue_paths_do_not_flag_out_of_scope(self) -> None:
        """Root scopes ('.') and known cache/build tool residue do not flag out-of-scope."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet(
                scope_paths=["."],
                full_paths=["src/app.py", "outside/other.py", ".pytest_cache/v/cache", "__pycache__/x.pyc"],
            )

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=_green_rc())

            self.assertEqual(verdict.status, "OK")
            self.assertEqual(verdict.dimensions["CORRECTNESS"], "yes")
            oos_defects = [
                d for d in verdict.defects
                if d.get("id", "").startswith("out-of-scope:")
            ]
            self.assertEqual(oos_defects, [])

    def test_sast_security_scan_defects_flip_security_and_fail_gate(self) -> None:
        """Blocking SAST defects flip SECURITY to 'no' and fail the gate."""
        with tempfile.TemporaryDirectory() as td:
            sast_defect = {
                "id": "SEC-SQL-INJECTION",
                "category": "SECURITY",
                "severity": "HIGH",
                "location": "src/app.py:42",
                "fix": "Use parameterized queries instead of string concatenation",
            }
            packet = _clean_packet(sast_defects=[sast_defect])

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=_green_rc())

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["SECURITY"], "no")
            self.assertIn(sast_defect, verdict.defects)
            self.assertIn(sast_defect, verdict.blocking_defects)

    def test_non_blocking_sast_defect_does_not_fail_gate(self) -> None:
        """A LOW or MEDIUM SAST finding does not block the gate."""
        with tempfile.TemporaryDirectory() as td:
            advisory = {
                "id": "SEC-ADVISORY",
                "category": "SECURITY",
                "severity": "MEDIUM",
                "location": "src/app.py:10",
                "fix": "Consider adding rate limiting",
            }
            packet = _clean_packet(sast_defects=[advisory])

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=_green_rc())

            self.assertEqual(verdict.status, "OK")
            self.assertEqual(verdict.verdict, "OK")
            self.assertEqual(verdict.dimensions["SECURITY"], "yes")
            self.assertIn(advisory, verdict.defects)
            self.assertEqual(verdict.blocking_defects, [])

    def test_syntax_defect_flips_code_quality_and_fails_gate(self) -> None:
        """A syntax defect categorized under CODE-QUALITY flips the dimension to 'no' and fails gate."""
        with tempfile.TemporaryDirectory() as td:
            syntax_defect = {
                "id": "SYN1-invalid-token",
                "category": "CODE-QUALITY",
                "severity": "HIGH",
                "location": "src/app.py:15",
                "fix": "Fix broken token syntax",
            }
            packet = _clean_packet(syntaxlens_defects=[syntax_defect])

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=_green_rc())

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["CODE-QUALITY"], "no")
            self.assertIn(syntax_defect, verdict.defects)
            self.assertIn(syntax_defect, verdict.blocking_defects)

    def test_ast_defect_flips_code_quality_and_fails_gate(self) -> None:
        """An AST defect categorized under CODE-QUALITY flips the dimension to 'no' and fails gate."""
        with tempfile.TemporaryDirectory() as td:
            ast_defect = {
                "id": "AST1-unresolved-node",
                "category": "CODE-QUALITY",
                "severity": "HIGH",
                "location": "src/app.py:22",
                "fix": "Resolve broken AST node",
            }
            packet = _clean_packet(astlens_defects=[ast_defect])

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=_green_rc())

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["CODE-QUALITY"], "no")
            self.assertIn(ast_defect, verdict.defects)
            self.assertIn(ast_defect, verdict.blocking_defects)

    def test_ast_defect_with_does_it_run_category_flips_does_it_run(self) -> None:
        """An AST syntax/compilation defect with category DOES-IT-RUN flips DOES-IT-RUN to 'no'."""
        with tempfile.TemporaryDirectory() as td:
            ast_defect = {
                "id": "astlens-syntax",
                "category": "DOES-IT-RUN",
                "severity": "HIGH",
                "location": "src/app.py:1",
                "fix": "Fix syntax error preventing AST parse",
            }
            packet = _clean_packet(astlens_defects=[ast_defect])

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=_green_rc())

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["DOES-IT-RUN"], "no")

    def test_docs_clean_false_synthesizes_docs_naming_defect_and_fails_gate(self) -> None:
        """docs_clean=False synthesizes a CRITICAL docs-naming defect in CODE-QUALITY and fails gate."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet(docs_clean=False)

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=_green_rc())

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["CODE-QUALITY"], "no")

            docs_defect = next((d for d in verdict.defects if d.get("id") == "docs-naming"), None)
            self.assertIsNotNone(docs_defect)
            self.assertEqual(docs_defect.get("category"), "CODE-QUALITY")
            self.assertEqual(docs_defect.get("severity"), "CRITICAL")
            self.assertIn(docs_defect, verdict.blocking_defects)

    def test_empty_diff_synthesizes_blocking_defect(self) -> None:
        """An empty diff produces an empty-diff defect in CORRECTNESS and fails gate."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet(diff="")

            verdict = VerificationGate.evaluate(td, packet, runcheck_result=_green_rc())

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["CORRECTNESS"], "no")
            self.assertTrue(any(d.get("id") == "empty-diff" for d in verdict.defects))


class TestStage2CriticSchemaAndConsensus(unittest.TestCase):
    """Stage 2 Critic Schema and Consensus tests."""

    def test_malformed_critic_payload_produces_schema_errors_and_fails_gate(self) -> None:
        """Malformed critic payload violates quality.enforce_critic_schema, populates schema_errors, and fails gate."""
        with tempfile.TemporaryDirectory() as td:
            bad_critic = {
                "dimensions": {
                    "CORRECTNESS": "invalid_value",
                    # missing remaining 5 dimensions
                },
                "defects": [
                    {
                        "id": "X1",
                        "category": "INVALID_DIM",
                        "severity": "INVALID_SEV",
                        "location": "src/app.py:1",
                        "fix": "repair",
                    }
                ],
                "verdict": "INVALID_VERDICT",
            }
            packet = _clean_packet()

            verdict = VerificationGate.evaluate(
                td,
                packet,
                runcheck_result=_green_rc(),
                critics=[bad_critic],
                require_critics=False,
            )

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertTrue(len(verdict.schema_errors) > 0)
            self.assertTrue(any("invalid_value" in err for err in verdict.schema_errors))
            self.assertTrue(any("severity: must be one of" in err for err in verdict.schema_errors))
            self.assertTrue(any("category: must be a rubric dimension" in err for err in verdict.schema_errors))
            self.assertTrue(any("verdict: must be 'OK' or 'FAIL'" in err for err in verdict.schema_errors))

    def test_critic_with_stray_top_level_key_fails_schema(self) -> None:
        """Critic with unexpected top-level keys violates schema."""
        with tempfile.TemporaryDirectory() as td:
            bad_critic = _valid_critic(extra_field="disallowed")
            packet = _clean_packet()

            verdict = VerificationGate.evaluate(
                td,
                packet,
                runcheck_result=_green_rc(),
                critics=[bad_critic],
                require_critics=False,
            )

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertTrue(any("unexpected top-level keys" in err for err in verdict.schema_errors))

    def test_valid_critic_with_high_defect_folds_and_sets_should_refine(self) -> None:
        """Valid critic with HIGH defect folds, flips category dimension to 'no', and sets should_refine=True."""
        with tempfile.TemporaryDirectory() as td:
            blocking_defect = {
                "id": "C1",
                "category": "CORRECTNESS",
                "severity": "HIGH",
                "location": "src/app.py:10",
                "fix": "Correct behavioral logic error",
            }
            critic = _valid_critic(
                dim_no=("CORRECTNESS",),
                verdict="FAIL",
                defects=[blocking_defect],
            )
            packet = _clean_packet()

            verdict = VerificationGate.evaluate(
                td,
                packet,
                runcheck_result=_green_rc(),
                critics=[critic],
                require_critics=False,
                passes=0,
            )

            self.assertEqual(verdict.status, "UNVERIFIED")
            self.assertEqual(verdict.verdict, "FAIL")
            self.assertEqual(verdict.dimensions["CORRECTNESS"], "no")
            self.assertTrue(verdict.should_refine)
            self.assertEqual(verdict.schema_errors, [])
            self.assertIn(blocking_defect, verdict.defects)
            self.assertIn(blocking_defect, verdict.blocking_defects)

    def test_refinement_halts_at_max_passes_two(self) -> None:
        """Refinement halts strictly at MAX_PASSES=2 (passes=2 yields should_refine=False)."""
        with tempfile.TemporaryDirectory() as td:
            blocking_defect = {
                "id": "C1",
                "category": "CORRECTNESS",
                "severity": "HIGH",
                "location": "src/app.py:10",
                "fix": "Correct behavioral logic error",
            }
            critic = _valid_critic(
                dim_no=("CORRECTNESS",),
                verdict="FAIL",
                defects=[blocking_defect],
            )
            packet = _clean_packet()

            # Pass 0: under cap -> refine
            v0 = VerificationGate.evaluate(
                td, packet, runcheck_result=_green_rc(), critics=[critic], require_critics=False, passes=0
            )
            self.assertTrue(v0.should_refine)

            # Pass 1: under cap -> refine
            v1 = VerificationGate.evaluate(
                td, packet, runcheck_result=_green_rc(), critics=[critic], require_critics=False, passes=1
            )
            self.assertTrue(v1.should_refine)

            # Pass 2: at cap -> halt
            v2 = VerificationGate.evaluate(
                td, packet, runcheck_result=_green_rc(), critics=[critic], require_critics=False, passes=2
            )
            self.assertFalse(v2.should_refine)
            self.assertEqual(v2.status, "UNVERIFIED")

            # Pass 3: above cap -> halt
            v3 = VerificationGate.evaluate(
                td, packet, runcheck_result=_green_rc(), critics=[critic], require_critics=False, passes=3
            )
            self.assertFalse(v3.should_refine)

    def test_budget_exhausted_disables_refine_and_returns_unverified(self) -> None:
        """When budget_exhausted=True, should_refine is False and status is UNVERIFIED even on pass 0."""
        with tempfile.TemporaryDirectory() as td:
            critic = _valid_critic(
                dim_no=("CORRECTNESS",),
                verdict="FAIL",
                defects=[{
                    "id": "C1",
                    "category": "CORRECTNESS",
                    "severity": "HIGH",
                    "location": "src/app.py:10",
                    "fix": "Fix error",
                }],
            )
            packet = _clean_packet()

            verdict = VerificationGate.evaluate(
                td,
                packet,
                runcheck_result=_green_rc(),
                critics=[critic],
                require_critics=False,
                passes=0,
                budget_exhausted=True,
            )

            self.assertFalse(verdict.should_refine)
            self.assertEqual(verdict.status, "UNVERIFIED")

    def test_critic_claiming_reserved_orchestrator_defect_id_fails_schema_validation(self) -> None:
        """A critic claiming a reserved orchestrator defect ID (e.g. stale-verdict) fails schema validation."""
        with tempfile.TemporaryDirectory() as td:
            packet = _clean_packet()

            for reserved_id in ("stale-verdict", "critic-schema", "evidence-incomplete", "critic-missing:correctness"):
                with self.subTest(reserved_id=reserved_id):
                    defect = {
                        "id": reserved_id,
                        "category": "CORRECTNESS",
                        "severity": "HIGH",
                        "location": "src/app.py:1",
                        "fix": "Attempted override of orchestrator defect",
                    }
                    critic = _valid_critic(
                        dim_no=("CORRECTNESS",),
                        verdict="FAIL",
                        defects=[defect],
                    )

                    verdict = VerificationGate.evaluate(
                        td,
                        packet,
                        runcheck_result=_green_rc(),
                        critics=[critic],
                        require_critics=False,
                    )

                    self.assertEqual(verdict.status, "UNVERIFIED")
                    self.assertEqual(verdict.verdict, "FAIL")
                    self.assertTrue(
                        any("is reserved for defects the orchestrator synthesizes itself" in err
                            for err in verdict.schema_errors),
                        f"Expected reserved id schema error for {reserved_id}, got: {verdict.schema_errors}",
                    )

    def test_multi_critic_consensus_clean_passes(self) -> None:
        """When all critics report clean verdicts and dimensions, gate passes."""
        with tempfile.TemporaryDirectory() as td:
            critics_map = {
                "critic_correctness.json": _valid_critic(),
                "critic_code_quality.json": _valid_critic(),
                "critic_security.json": _valid_critic(),
            }
            packet = _clean_packet()

            verdict = VerificationGate.evaluate(
                td,
                packet,
                runcheck_result=_green_rc(),
                critics_map=critics_map,
            )

            self.assertEqual(verdict.status, "OK")
            self.assertEqual(verdict.verdict, "OK")
            self.assertTrue(verdict.ok)
            self.assertEqual(verdict.defects, [])

    def test_missing_required_critics_synthesizes_critic_missing_defects(self) -> None:
        """When require_critics is True, omitting required critic artifacts produces critic-missing defects."""
        with tempfile.TemporaryDirectory() as td:
            partial_critics = {
                "critic_correctness.json": _valid_critic(),
            }
            packet = _clean_packet()

            verdict = VerificationGate.evaluate(
                td,
                packet,
                runcheck_result=_green_rc(),
                critics_map=partial_critics,
                require_critics=True,
            )

            self.assertEqual(verdict.status, "UNVERIFIED")
            missing_ids = [d.get("id") for d in verdict.defects if "critic-missing" in d.get("id", "")]
            self.assertIn("critic-missing:code-quality", missing_ids)
            self.assertIn("critic-missing:security", missing_ids)

    def test_critic_dissent_without_defect_synthesizes_dimension_dissent(self) -> None:
        """A critic that votes 'no' on a dimension without providing a blocking defect synthesizes dimension-dissent."""
        with tempfile.TemporaryDirectory() as td:
            dissenting_critic = _valid_critic(dim_no=("CORRECTNESS",))
            critics_map = {
                "critic_correctness.json": dissenting_critic,
                "critic_code_quality.json": _valid_critic(),
                "critic_security.json": _valid_critic(),
            }
            packet = _clean_packet()

            verdict = VerificationGate.evaluate(
                td,
                packet,
                runcheck_result=_green_rc(),
                critics_map=critics_map,
            )

            self.assertEqual(verdict.status, "UNVERIFIED")
            dissent_defect = next(
                (d for d in verdict.defects if d.get("id") == "dimension-dissent:correctness"),
                None,
            )
            self.assertIsNotNone(dissent_defect)
            self.assertEqual(dissent_defect.get("category"), "CORRECTNESS")
            self.assertEqual(dissent_defect.get("severity"), "HIGH")


class TestVerificationVerdictAndGateHelpers(unittest.TestCase):
    """Test VerificationVerdict representation and VerificationGate class/module helpers."""

    def test_verdict_properties_and_dictionary_access(self) -> None:
        """VerificationVerdict supports indexing, .get(), .to_dict(), .keys(), and iteration."""
        verdict = VerificationVerdict(
            status="OK",
            verdict="OK",
            should_refine=False,
            dimensions={dim: "yes" for dim in rubric.DIMENSIONS},
            defects=[],
            blocking_defects=[],
            schema_errors=[],
            summary="Verification OK: clean",
        )

        self.assertTrue(verdict.ok)
        self.assertTrue(verdict.passed)
        self.assertEqual(verdict["status"], "OK")
        self.assertEqual(verdict.get("verdict"), "OK")
        self.assertEqual(verdict.get("nonexistent", "fallback"), "fallback")

        d = verdict.to_dict()
        self.assertIsInstance(d, dict)
        self.assertEqual(d["status"], "OK")
        self.assertEqual(set(verdict.keys()), set(d.keys()))
        self.assertEqual(list(iter(verdict)), verdict.keys())

        with self.assertRaises(KeyError):
            _ = verdict["invalid_field"]

    def test_module_aliases_point_to_verification_gate(self) -> None:
        """Module-level aliases match the class methods."""
        self.assertIs(verification_harness.VerificationHarness, VerificationGate)
        self.assertEqual(verification_harness.MAX_PASSES, 2)
        self.assertEqual(VerificationGate.MAX_PASSES, 2)
        self.assertEqual(evaluate, VerificationGate.evaluate)
        self.assertEqual(merge, VerificationGate.merge)
        self.assertEqual(gate, VerificationGate.gate)
        self.assertEqual(should_refine, VerificationGate.should_refine)
        self.assertEqual(final_status, VerificationGate.final_status)
        self.assertEqual(aggregate, VerificationGate.aggregate)
        self.assertEqual(coverage_partition, VerificationGate.coverage_partition)

    def test_gate_helper_evaluates_composite_bar(self) -> None:
        """VerificationGate.gate returns 'OK' only when all conditions pass."""
        clean_critic = {"defects": []}
        clean_results = {
            "runcheck": {"ok": True, "test_count": 4, "new_tests_collected": True},
            "lint_defects": [],
            "reqcoverage_defects": [],
            "pathcheck_defects": [],
            "docs_clean": True,
            "schema_errors": [],
        }
        self.assertEqual(VerificationGate.gate(clean_critic, clean_results), "OK")

        # Blocking defect in critic
        blocking_critic = {"defects": [{"severity": "CRITICAL"}]}
        self.assertEqual(VerificationGate.gate(blocking_critic, clean_results), "UNVERIFIED")

        # Schema error
        with_schema_err = dict(clean_results, schema_errors=["error"])
        self.assertEqual(VerificationGate.gate(clean_critic, with_schema_err), "UNVERIFIED")

        # docs_clean is False
        with_dirty_docs = dict(clean_results, docs_clean=False)
        self.assertEqual(VerificationGate.gate(clean_critic, with_dirty_docs), "UNVERIFIED")

    def test_coverage_partition_detects_dropped_criteria(self) -> None:
        """VerificationGate.coverage_partition flags missing criteria with a CRITICAL defect."""
        frozen = ["crit1", "crit2", "crit3"]

        # Full coverage
        nodes_full = [["crit1", "crit2"], ["crit3"]]
        self.assertEqual(VerificationGate.coverage_partition(nodes_full, frozen), [])

        # Dropped criterion
        nodes_partial = [["crit1"], ["crit2"]]
        defects = VerificationGate.coverage_partition(nodes_partial, frozen)
        self.assertEqual(len(defects), 1)
        self.assertEqual(defects[0]["id"], "coverage-partition")
        self.assertEqual(defects[0]["severity"], "CRITICAL")
        self.assertIn("crit3", defects[0]["fix"])

    def test_aggregate_merges_node_verdicts_and_integration(self) -> None:
        """VerificationGate.aggregate correctly folds node verdicts and integration verdict."""
        node1 = {
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK",
        }
        node2 = {
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [
                {
                    "id": "INT1",
                    "category": "CORRECTNESS",
                    "severity": "HIGH",
                    "location": "integration.py:1",
                    "fix": "Resolve seam issue",
                }
            ],
            "verdict": "FAIL",
        }

        merged = VerificationGate.aggregate([node1, node2])
        self.assertEqual(merged["verdict"], "FAIL")
        self.assertEqual(merged["dimensions"]["CORRECTNESS"], "no")
        self.assertEqual(len(merged["defects"]), 1)


class TestShouldRefineIsTheSkillRule(unittest.TestCase):
    """B10: the harness's ``should_refine`` field is ``floorsynth.refine_required`` -- the SAME
    rule the SKILL's REFINE? block calls -- not a copy without V7 or the orchestrator filter."""

    def _eval(self, defects, passes=0):
        critic = _valid_critic(defects=defects)
        with tempfile.TemporaryDirectory() as td:
            return VerificationGate.evaluate(td, _clean_packet(), runcheck_result=_green_rc(),
                                             critics=[critic], require_critics=False, passes=passes)

    def test_v7_low_correctness_forces_a_pass(self):
        """Killed by: the old blocking-only copy (a LOW defect never refined)."""
        low = {"id": "C1", "category": "CORRECTNESS", "severity": "LOW",
               "location": "a.py:1", "fix": "f"}
        self.assertTrue(self._eval([low]).should_refine)
        self.assertFalse(self._eval([low], passes=1).should_refine)

    def test_an_orchestrator_defect_burns_no_coder_pass(self):
        """Killed by: dropping the ORCHESTRATOR_DEFECT_IDS filter."""
        stale = {"id": "critic-stale:security", "category": "SECURITY", "severity": "CRITICAL",
                 "location": "l", "fix": "f"}
        v = self._eval([stale])
        self.assertFalse(v.should_refine)
        self.assertEqual(v.status, "UNVERIFIED")   # still blocks the terminal label


if __name__ == "__main__":
    unittest.main()
