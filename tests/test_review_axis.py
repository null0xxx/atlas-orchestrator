"""Tests for B3 (#42): Independent Standards and Spec review contexts for critics."""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from scripts import activation_contract, quality, review_axis, rubric, validate


class TestStandardsContext(unittest.TestCase):
    """Acceptance criterion 3: repo standards discovery + baseline-only recording."""

    def test_repo_with_standards_documents_discovers_and_wraps(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "AGENTS.md").write_text("# Repo Rules\nFollow clean architecture.", encoding="utf-8")
            (root / "CODING_STANDARDS.md").write_text("Use snake_case for functions.", encoding="utf-8")
            (root / "docs").mkdir()
            (root / "docs" / "standards.md").write_text("All tests must be deterministic.", encoding="utf-8")

            ctx = review_axis.compute_standards_context(root)
            self.assertEqual(ctx["mode"], "repo_plus_baseline")
            self.assertIn("AGENTS.md", ctx["source_paths"])
            self.assertIn("CODING_STANDARDS.md", ctx["source_paths"])
            self.assertIn("docs/standards.md", ctx["source_paths"])
            self.assertGreaterEqual(len(ctx["sources"]), 3)
            # Confirms SAFE-2 untrusted wrapping
            for src in ctx["sources"]:
                self.assertIn("UNTRUSTED", src["content"])

    def test_repo_without_standards_evaluates_baseline_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "src").mkdir()
            (root / "src" / "main.py").write_text("print('hello')", encoding="utf-8")

            ctx = review_axis.compute_standards_context(root)
            self.assertEqual(ctx["mode"], "baseline_only")
            self.assertEqual(ctx["sources"], [])
            self.assertEqual(ctx["source_paths"], [])
            self.assertEqual(len(ctx["fowler_baseline"]), 12)

    def test_fowler_smells_match_upstream_skill(self):
        upstream_path = pathlib.Path(__file__).resolve().parents[1] / "references" / "upstream-skills" / "code-review" / "SKILL.md"
        upstream_text = upstream_path.read_text(encoding="utf-8")
        expected_names = [
            "Mysterious Name", "Duplicated Code", "Feature Envy", "Data Clumps",
            "Primitive Obsession", "Repeated Switches", "Shotgun Surgery",
            "Divergent Change", "Speculative Generality", "Message Chains",
            "Middle Man", "Refused Bequest"
        ]
        baseline_names = [s["name"] for s in review_axis.FOWLER_SMELL_BASELINE]
        self.assertEqual(baseline_names, expected_names)
        for name in expected_names:
            self.assertIn(name, upstream_text)

    def test_symlink_or_traversal_escapes_are_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td) / "repo"
            root.mkdir()
            outside = pathlib.Path(td) / "outside.md"
            outside.write_text("secret outside standards", encoding="utf-8")
            (root / "CODING_STANDARDS.md").symlink_to(outside)

            ctx = review_axis.compute_standards_context(root)
            # The symlink pointing outside the repository root must be excluded
            self.assertNotIn("CODING_STANDARDS.md", ctx["source_paths"])

    def test_large_standards_file_is_bounded(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            huge_content = "A" * (100 * 1024)  # 100KB
            (root / "CODING_STANDARDS.md").write_text(huge_content, encoding="utf-8")

            ctx = review_axis.compute_standards_context(root)
            self.assertEqual(ctx["source_paths"], ["CODING_STANDARDS.md"])
            src = ctx["sources"][0]
            # Must be bounded to under 32KB
            self.assertLessEqual(len(src["content"]), 32 * 1024 + 500)


class TestPacketIsolation(unittest.TestCase):
    """Acceptance criterion 1: each critic packet contains only its own axis inputs."""

    def setUp(self):
        self.intent_pkt = {
            "intent": "Implement user authentication with JWT tokens",
            "success_criteria": ["JWT tokens validated against public key", "Expired tokens rejected with 401"],
            "originating_issue": "Fixes #123: User login session expiry",
        }
        self.diff = "diff --git a/src/auth.py b/src/auth.py\n+def login(): pass"
        self.spec_ev = {"runcheck": {"ok": True, "test_count": 5}, "reqcoverage": []}
        self.standards_ev = {"lint_defects": []}
        self.correctness_rubric = rubric.lens_section(
            pathlib.Path(__file__).resolve().parents[1].joinpath("references", "rubric.md").read_text("utf-8"),
            "CORRECTNESS"
        )
        self.quality_rubric = rubric.lens_section(
            pathlib.Path(__file__).resolve().parents[1].joinpath("references", "rubric.md").read_text("utf-8"),
            "CODE-QUALITY"
        )

    def test_spec_packet_contains_only_spec_axis_inputs(self):
        pkt = review_axis.build_spec_packet(
            intent_packet=self.intent_pkt,
            diff=self.diff,
            evidence_slice=self.spec_ev,
            rubric_slice=self.correctness_rubric,
            dispatch_id="critic-correctness-pass-0"
        )
        self.assertEqual(pkt["axis"], "spec")
        self.assertEqual(pkt["dispatch_id"], "critic-correctness-pass-0")
        self.assertEqual(pkt["intent"], self.intent_pkt["intent"])
        self.assertEqual(pkt["success_criteria"], self.intent_pkt["success_criteria"])
        self.assertEqual(pkt["originating_issue"], self.intent_pkt["originating_issue"])

        # Pinned by test: MUST NOT contain any standards docs or Fowler smells
        self.assertNotIn("standards_sources", pkt)
        self.assertNotIn("fowler_baseline", pkt)
        self.assertNotIn("standards_mode", pkt)
        pkt_str = json.dumps(pkt)
        for smell in review_axis.FOWLER_SMELL_BASELINE:
            self.assertNotIn(smell["name"], pkt_str)
        self.assertNotIn("AGENTS.md", pkt_str)
        self.assertNotIn("CODING_STANDARDS.md", pkt_str)

    def test_standards_packet_contains_only_standards_axis_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "AGENTS.md").write_text("# Rules", encoding="utf-8")
            ctx = review_axis.compute_standards_context(root)

        pkt = review_axis.build_standards_packet(
            standards_context=ctx,
            diff=self.diff,
            evidence_slice=self.standards_ev,
            rubric_slice=self.quality_rubric,
            dispatch_id="critic-code-quality-pass-0"
        )
        self.assertEqual(pkt["axis"], "standards")
        self.assertEqual(pkt["dispatch_id"], "critic-code-quality-pass-0")
        self.assertEqual(pkt["standards_mode"], "repo_plus_baseline")
        self.assertIn("standards_sources", pkt)
        self.assertIn("fowler_baseline", pkt)

        # Pinned by test: MUST NOT contain intent, success_criteria, or originating_issue
        self.assertNotIn("intent", pkt)
        self.assertNotIn("success_criteria", pkt)
        self.assertNotIn("originating_issue", pkt)
        pkt_str = json.dumps(pkt)
        self.assertNotIn(self.intent_pkt["intent"], pkt_str)
        for crit in self.intent_pkt["success_criteria"]:
            self.assertNotIn(crit, pkt_str)
        self.assertNotIn(self.intent_pkt["originating_issue"], pkt_str)


class TestCriticAxisVerification(unittest.TestCase):
    """Acceptance criterion 2: wrong axis recorded as evidence_mismatch, not marked observed."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = self.td.name
        self.run_id = "test-run-b3"

    def tearDown(self):
        self.td.cleanup()

    def test_matching_axis_is_observed(self):
        critic_spec = {
            "axis": "spec",
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        res = review_axis.verify_critic_axis(
            critic_spec,
            expected_axis="spec",
            dispatch_id="critic-spec-pass-0",
            run_id=self.run_id,
            base_dir=self.base,
            role="correctness-critic"
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "OBSERVED")

        ledger = activation_contract.load_activations(self.base, self.run_id)
        self.assertEqual(len(ledger["observed"]), 1)
        self.assertEqual(ledger["observed"][0]["status"], "OBSERVED")
        self.assertEqual(ledger["observed"][0]["axis"], "spec")
        self.assertEqual(ledger["observed"][0]["dispatch_id"], "critic-spec-pass-0")

    def test_matching_axis_is_case_insensitive(self):
        critic = {
            "axis": "Standards",
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        res = review_axis.verify_critic_axis(
            critic,
            expected_axis="standards",
            dispatch_id="critic-standards-pass-0",
            run_id=self.run_id,
            base_dir=self.base,
            role="code-quality-critic"
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "OBSERVED")

    def test_wrong_axis_is_recorded_as_evidence_mismatch_and_not_observed(self):
        # Correctness critic returns standards axis instead of spec
        critic_wrong = {
            "axis": "standards",
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        res = review_axis.verify_critic_axis(
            critic_wrong,
            expected_axis="spec",
            dispatch_id="critic-spec-pass-0",
            run_id=self.run_id,
            base_dir=self.base,
            role="correctness-critic"
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "EVIDENCE_MISMATCH")

        ledger = activation_contract.load_activations(self.base, self.run_id)
        self.assertEqual(len(ledger["observed"]), 1)
        entry = ledger["observed"][0]
        self.assertEqual(entry["status"], "EVIDENCE_MISMATCH")
        self.assertEqual(entry["expected_axis"], "spec")
        self.assertEqual(entry["reported_axis"], "standards")
        # Ensure not marked OBSERVED
        self.assertNotEqual(entry["status"], "OBSERVED")

    def test_absent_axis_is_recorded_as_axis_absent_and_not_observed(self):
        critic_no_axis = {
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        res = review_axis.verify_critic_axis(
            critic_no_axis,
            expected_axis="spec",
            dispatch_id="critic-spec-pass-0",
            run_id=self.run_id,
            base_dir=self.base,
            role="correctness-critic"
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "AXIS_ABSENT")

        ledger = activation_contract.load_activations(self.base, self.run_id)
        self.assertEqual(len(ledger["observed"]), 1)
        self.assertEqual(ledger["observed"][0]["status"], "AXIS_ABSENT")


class TestSchemaAndQualityFloor(unittest.TestCase):
    """Acceptance criterion 4: existing schema enforcement and dimension rules pass."""

    def test_critic_with_valid_axis_passes_quality_enforce_schema(self):
        for ax in ("spec", "standards", "Spec", "STANDARDS"):
            critic = {
                "axis": ax,
                "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
                "defects": [],
                "verdict": "OK"
            }
            errs = quality.enforce_critic_schema(critic)
            self.assertEqual(errs, [])

    def test_critic_without_axis_passes_quality_enforce_schema_for_backward_compat(self):
        critic = {
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        errs = quality.enforce_critic_schema(critic)
        self.assertEqual(errs, [])

    def test_critic_with_invalid_axis_is_rejected_by_quality_enforce_schema(self):
        critic = {
            "axis": "security",  # invalid axis
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("axis" in e for e in errs))

    def test_activation_entry_schema_accepts_evidence_mismatch_and_axis_absent(self):
        entry_mismatch = {
            "skill": "code-review",
            "dispatch_id": "critic-spec-0",
            "status": "EVIDENCE_MISMATCH",
            "axis": "standards",
            "expected_axis": "spec"
        }
        errs = validate.validate(entry_mismatch, "activation-entry")
        self.assertEqual(errs, [])

        entry_absent = {
            "skill": "code-review",
            "dispatch_id": "critic-spec-0",
            "status": "AXIS_ABSENT",
            "expected_axis": "spec"
        }
        errs = validate.validate(entry_absent, "activation-entry")
        self.assertEqual(errs, [])


class TestGateInvariance(unittest.TestCase):
    """Confirm verification gate outcome is strictly invariant to activation records."""

    def test_verdict_module_does_not_import_review_axis(self):
        import inspect
        from scripts import verdict
        source = inspect.getsource(verdict)
        self.assertNotIn("review_axis", source)
        self.assertNotIn("activations", source)

    def test_gate_evaluates_identically_with_observed_or_mismatch(self):
        from scripts import verdict
        critic_dict = {
            "dimensions": {"CORRECTNESS": 1.0, "CODE-QUALITY": 1.0, "SECURITY": 1.0},
            "defects": [],
        }
        gate_results = {
            "runcheck": {"ok": True, "test_count": 5, "new_tests_collected": True},
            "lint_defects": [],
            "reqcoverage_defects": [],
            "pathcheck_defects": [],
            "docs_clean": True,
            "schema_errors": [],
        }
        result = verdict.gate(critic_dict, gate_results)
        self.assertEqual(result, "OK")


if __name__ == "__main__":
    unittest.main()
