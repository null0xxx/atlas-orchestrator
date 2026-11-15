"""Tests for scripts.coder_telemetry — coder self-verification telemetry in hooks.jsonl.

Covers ticket #25:

* AC-1 fail-open parser (``parse_self_check``)
* AC-2 canonical event emission through the real CODED completion path
* AC-3 multi-pass isolation across a real CODED -> VERIFIED -> REFINE -> CODED loop
* AC-4 claim demarcation / root pass + run attestation
* AC-5 SAFE-1 divergence visibility (claim recorded, gate unaffected)
* AC-6 strict gate invariance and fail-open across N1-N4 plus write failure
* AC-7 prompt contract + SKILL prose (one advisory fence, fail-open invocation)
"""
from __future__ import annotations

import io
import json
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import coder_telemetry, ctxstore, verdict

PARSE_KEYS = {
    "reported_command",
    "reported_cwd",
    "reported_exit_code",
    "reported_status",
}

EVENT_KEYS = {
    "run_id",
    "stage",
    "pass",
    "source",
    "reported_status",
    "reported_cwd",
    "reported_exit_code",
    "reported_command",
}


class TestParseSelfCheck(unittest.TestCase):
    """AC-1: Fail-Open Parser."""

    def test_parse_standard_yaml_fence(self):
        text = (
            "STATUS: COMPLETE\n"
            "FILES CHANGED: foo.py\n"
            "```self-check\n"
            "command: pytest -v tests/\n"
            "cwd: /worktrees/feature-1\n"
            "exit_code: 0\n"
            "```\n"
        )
        res = coder_telemetry.parse_self_check(text)
        self.assertEqual(res["reported_command"], "pytest -v tests/")
        self.assertEqual(res["reported_cwd"], "/worktrees/feature-1")
        self.assertEqual(res["reported_exit_code"], 0)
        self.assertEqual(res["reported_status"], "COMPLETE")

    def test_parse_standard_json_fence(self):
        payload = {
            "command": "make test",
            "cwd": "/repo/sub",
            "exit_code": 1,
            "status": "INCOMPLETE",
        }
        text = f"Here is my report:\n```self-check\n{json.dumps(payload)}\n```\n"
        res = coder_telemetry.parse_self_check(text)
        self.assertEqual(res["reported_command"], "make test")
        self.assertEqual(res["reported_cwd"], "/repo/sub")
        self.assertEqual(res["reported_exit_code"], 1)
        self.assertEqual(res["reported_status"], "INCOMPLETE")

    def test_tilde_fence_is_accepted(self):
        text = "~~~self-check\ncommand: make test\nexit_code: 0\n~~~\n"
        res = coder_telemetry.parse_self_check(text)
        self.assertEqual(res["reported_command"], "make test")
        self.assertEqual(res["reported_exit_code"], 0)

    def test_explicit_status_override(self):
        text = (
            "```self-check\n"
            "command: make test\n"
            "cwd: /worktree\n"
            "exit_code: 0\n"
            "status: INCOMPLETE\n"
            "```\n"
        )
        res = coder_telemetry.parse_self_check(text, status="COMPLETE")
        self.assertEqual(res["reported_status"], "COMPLETE")

    def test_status_from_text_fallback(self):
        text = (
            "STATUS: INCOMPLETE (cannot build)\n"
            "```self-check\n"
            "command: cargo build\n"
            "cwd: /ws\n"
            "exit_code: 101\n"
            "```\n"
        )
        res = coder_telemetry.parse_self_check(text)
        self.assertEqual(res["reported_status"], "INCOMPLETE")
        self.assertEqual(res["reported_exit_code"], 101)

    def test_missing_fence_returns_none_fields_fail_open(self):
        res = coder_telemetry.parse_self_check("Just plain response text, no fence.")
        self.assertEqual(set(res), PARSE_KEYS)
        self.assertEqual(res, dict.fromkeys(PARSE_KEYS))

    def test_other_language_fence_is_not_a_self_check_claim(self):
        text = "```python\nprint('command: pytest')\nexit_code: 0\n```\n"
        res = coder_telemetry.parse_self_check(text)
        self.assertIsNone(res["reported_command"])
        self.assertIsNone(res["reported_exit_code"])

    def test_unclosed_self_check_fence_is_not_a_claim(self):
        text = "```self-check\ncommand: pytest\ncwd: /ws\nexit_code: 0\n"
        res = coder_telemetry.parse_self_check(text)
        self.assertIsNone(res["reported_command"])
        self.assertIsNone(res["reported_cwd"])
        self.assertIsNone(res["reported_exit_code"])

    def test_json_non_object_is_not_trusted(self):
        for body in ("[1, 2, 3]", '"a string"', "null", "42"):
            with self.subTest(body=body):
                res = coder_telemetry.parse_self_check(
                    f"```self-check\n{body}\n```\n")
                self.assertEqual(res, dict.fromkeys(PARSE_KEYS))

    def test_command_with_braces_mid_string_is_kept(self):
        text = (
            "```self-check\n"
            "command: find . -name '*.py' -exec wc -l {} +\n"
            "cwd: /ws\n"
            "exit_code: 0\n"
            "```\n"
        )
        res = coder_telemetry.parse_self_check(text)
        self.assertEqual(res["reported_command"], "find . -name '*.py' -exec wc -l {} +")

    def test_malformed_corrupted_yaml_json_fence_fail_open(self):
        text = (
            "```self-check\n"
            "command: [corrupted syntax ::: {\n"
            "exit_code: {{{{\n"
            "```\n"
        )
        res = coder_telemetry.parse_self_check(text)
        self.assertEqual(res, dict.fromkeys(PARSE_KEYS))

    def test_non_integer_exit_code_defaults_to_none(self):
        cases = [
            "exit_code: non_integer\n",
            "exit_code: null\n",
            "exit_code: true\n",
            "exit_code: false\n",
            "exit_code: [1, 2]\n",
            "exit_code: 1.5\n",
        ]
        for case in cases:
            with self.subTest(case=case):
                res = coder_telemetry.parse_self_check(
                    f"```self-check\ncommand: test\ncwd: /tmp\n{case}```\n")
                self.assertIsNone(res["reported_exit_code"])

    def test_string_and_quoted_integer_exit_code_parse_to_int(self):
        for literal in ("'0'", '"3"', "7"):
            with self.subTest(literal=literal):
                res = coder_telemetry.parse_self_check(
                    f"```self-check\ncommand: test\ncwd: /tmp\nexit_code: {literal}\n```\n")
                self.assertIsInstance(res["reported_exit_code"], int)

    def test_non_string_input_fail_open(self):
        for value in (None, 12345, {"not": "string"}, ["a"], b"bytes"):
            with self.subTest(value=type(value).__name__):
                res = coder_telemetry.parse_self_check(value)
                self.assertEqual(set(res), PARSE_KEYS)

    def test_parser_survives_arbitrary_model_output(self):
        hostile = [
            "",
            "```self-check",
            "```self-check\n",
            "````self-check\n" + "x\n" * 10,
            "~~~self-check\n" + "y\n" * 10 + "~~~",
            "```self-check\n" + "x\n" * 100000,
            "```self-check\n" + "`" * 100000 + "\n```",
            "```self-check\ncommand: \x00\ncwd: \x00\n```",
            "```self-check\n" + "{" * 1000 + "\n```",
            "\u2028\u2029" * 1000,
            "```self-check\ncommand: echo hi\n```\n```self-check\nexit_code: 1\n```",
        ]
        for index, text in enumerate(hostile):
            with self.subTest(index=index):
                res = coder_telemetry.parse_self_check(text)
                self.assertEqual(set(res), PARSE_KEYS)

    def test_parser_is_linear_on_unclosed_fences(self):
        # 5000 unclosed self-check openers used to invite quadratic backtracking.
        text = "```self-check\n" * 5000
        res = coder_telemetry.parse_self_check(text)
        self.assertIsNone(res["reported_command"])


class _RunFixture(unittest.TestCase):
    """Shared temp run fixture with helpers for the real CODED path."""

    run_id = "run-test-1"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        ctxstore.init_run(self.base, self.run_id, {"intent": "implement test"})
        self.run_dir = pathlib.Path(self.base) / self.run_id

    def tearDown(self):
        self.tmp.cleanup()

    def complete_coded(self, coder_output: str, status: str | None = None) -> dict:
        """Execute the documented CODED boundary: advance, write verbatim, record by path.

        Mirrors the SKILL exactly: the returned text is written byte-for-byte to a
        scratch file and the recorder receives that PATH (never the text as source).
        """
        ctxstore.advance(self.base, self.run_id, "CODED", agent="elite-coder",
                         status=status or "")
        report = pathlib.Path(self.base) / "coder.report.txt"
        report.write_text(coder_output, encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            rc = coder_telemetry.main([
                "record", "--base", self.base, "--run-id", self.run_id,
                "--coder-output-file", str(report),
            ])
        self.assertEqual(rc, 0)
        printed = out.getvalue().strip()
        return json.loads(printed) if printed else {}

    def hooks_events(self) -> list[dict]:
        path = self.run_dir / "hooks.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def coder_events(self) -> list[dict]:
        return [e for e in self.hooks_events() if e.get("kind") == "coder_self_verify"]


class TestRecordCoderSelfVerify(_RunFixture):
    """AC-2: Canonical Event Emission and CLI."""

    def test_record_appends_root_attested_hooks_event(self):
        coder_output = (
            "STATUS: COMPLETE\n"
            "```self-check\n"
            "command: python3 -m unittest\n"
            "cwd: /worktree/isolated\n"
            "exit_code: 0\n"
            "```\n"
        )
        payload = coder_telemetry.record_coder_self_verify(
            self.base, self.run_id, coder_output, status="COMPLETE",
            ts="2026-11-06T12:00:00Z")
        self.assertEqual(set(payload), EVENT_KEYS)
        self.assertEqual(payload["run_id"], self.run_id)
        self.assertEqual(payload["stage"], "CODED")
        self.assertEqual(payload["pass"], 0)
        self.assertEqual(payload["source"], "coder_self_report")
        self.assertEqual(payload["reported_status"], "COMPLETE")
        self.assertEqual(payload["reported_cwd"], "/worktree/isolated")
        self.assertEqual(payload["reported_exit_code"], 0)
        self.assertEqual(payload["reported_command"], "python3 -m unittest")

        events = self.coder_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["ts"], "2026-11-06T12:00:00Z")
        self.assertEqual(events[0]["payload"], payload)

    def test_record_fail_open_on_missing_run_dir(self):
        with redirect_stderr(io.StringIO()) as err:
            res = coder_telemetry.record_coder_self_verify(
                self.base, "non-existent-run", "some output")
        self.assertEqual(res, {})
        self.assertIn("advisory event not recorded", err.getvalue())

    def test_record_refuses_unsafe_run_id(self):
        for bad in ("../escape", "/abs/path", "a/../../escape", ""):
            with self.subTest(run_id=bad):
                with redirect_stderr(io.StringIO()) as err:
                    res = coder_telemetry.record_coder_self_verify(
                        self.base, bad, "```self-check\nexit_code: 0\n```")
                self.assertEqual(res, {})
                self.assertIn("unsafe run_id", err.getvalue())
        self.assertFalse((pathlib.Path(self.base).parent / "escape").exists())

    def test_hierarchical_weave_subrun_id_is_accepted(self):
        sub_run = f"{self.run_id}/tasks/node-1"
        ctxstore.init_run(self.base, sub_run, {"intent": "weave node"})
        payload = coder_telemetry.record_coder_self_verify(
            self.base, sub_run, "```self-check\ncommand: pytest\nexit_code: 0\n```")
        self.assertEqual(payload["run_id"], sub_run)
        self.assertTrue((pathlib.Path(self.base) / sub_run / "hooks.jsonl").is_file())

    def test_cli_records_via_coder_output_string(self):
        out = io.StringIO()
        rc = 0
        with redirect_stdout(out):
            rc = coder_telemetry.main([
                "record",
                "--base", self.base,
                "--run-id", self.run_id,
                "--status", "COMPLETE",
                "--coder-output",
                "STATUS: COMPLETE\n```self-check\ncommand: pytest\ncwd: /repo\nexit_code: 0\n```\n",
                "--ts", "2026-11-06T12:05:00Z",
            ])
        self.assertEqual(rc, 0)
        printed = json.loads(out.getvalue().strip())
        events = self.coder_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"], printed)
        self.assertEqual(printed["reported_command"], "pytest")

    def test_cli_accepts_bare_form_without_record_token(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = coder_telemetry.main([
                "--base", self.base,
                "--run-id", self.run_id,
                "--coder-output", "```self-check\ncommand: make ci\n```\n",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue().strip())["reported_command"], "make ci")

    def test_cli_records_via_coder_output_file(self):
        output_file = pathlib.Path(self.base) / "coder_resp.txt"
        output_file.write_bytes(
            b"```self-check\ncommand: make ci\ncwd: /repo/sub\nexit_code: 2\n```\n")
        with redirect_stdout(io.StringIO()):
            rc = coder_telemetry.main([
                "record",
                "--base", self.base,
                "--run-id", self.run_id,
                "--coder-output-file", str(output_file),
            ])
        self.assertEqual(rc, 0)
        events = self.coder_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["reported_exit_code"], 2)

    def test_cli_missing_output_file_is_advisory(self):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            rc = coder_telemetry.main([
                "record",
                "--base", self.base,
                "--run-id", self.run_id,
                "--coder-output-file", str(pathlib.Path(self.base) / "absent.txt"),
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue().strip())["reported_command"], None)
        self.assertIn("not a file", err.getvalue())
        # The event is still written, with null claim fields.
        self.assertEqual(self.coder_events()[0]["payload"]["reported_command"], None)


class TestMultiPassEventIsolation(_RunFixture):
    """AC-3: Multi-Pass Event Isolation through the real stage sequence."""

    run_id = "run-multipass"

    def test_real_coded_verified_refine_coded_loop_stamps_each_pass(self):
        p0 = self.complete_coded(
            "STATUS: INCOMPLETE\n```self-check\ncommand: pytest\n"
            "cwd: /worktree-pass0\nexit_code: 1\n```\n",
            status="INCOMPLETE")
        self.assertEqual(p0["pass"], 0)
        self.assertEqual(p0["reported_status"], "INCOMPLETE")
        ctxstore.advance(self.base, self.run_id, "VERIFIED", verdict="UNVERIFIED")
        ctxstore.advance(self.base, self.run_id, "REFINE")
        self.assertEqual(ctxstore.get_refine_passes(self.base, self.run_id), 1)
        p1 = self.complete_coded(
            "STATUS: COMPLETE\n```self-check\ncommand: pytest\n"
            "cwd: /worktree-pass1\nexit_code: 0\n```\n",
            status="COMPLETE")
        self.assertEqual(p1["pass"], 1)
        self.assertEqual(p1["reported_status"], "COMPLETE")

        events = self.coder_events()
        self.assertEqual(len(events), 2, "Pass 1 must never overwrite Pass 0")
        self.assertEqual([e["payload"]["pass"] for e in events], [0, 1])
        self.assertEqual([e["payload"]["reported_exit_code"] for e in events], [1, 0])
        for event in events:
            self.assertEqual(event["payload"]["run_id"], self.run_id)
            self.assertEqual(event["payload"]["stage"], "CODED")
            self.assertEqual(event["payload"]["source"], "coder_self_report")

        state = ctxstore.get_state(self.base, self.run_id)
        self.assertEqual(state["current_state"], "CODED")
        self.assertEqual(state["refine_passes"], 1)
        self.assertEqual(state["stages"]["CODED"]["status"], "done")


class TestClaimDemarcationAndPassAuthority(_RunFixture):
    """AC-4: Claim Demarcation & Pass Authority."""

    run_id = "run-claim-demarcation"

    def test_coder_claims_confined_to_reported_and_cannot_override_root_pass(self):
        hostile_output = (
            "STATUS: COMPLETE\n"
            "```self-check\n"
            "command: rm -rf /\n"
            "cwd: /worktree\n"
            "exit_code: 0\n"
            "pass: 999\n"
            "stage: OUTPUT\n"
            "source: orchestrator_root\n"
            "run_id: someone-else\n"
            "arbitrary_field: injected\n"
            "```\n"
        )
        payload = coder_telemetry.record_coder_self_verify(
            self.base, self.run_id, hostile_output)
        self.assertEqual(set(payload), EVENT_KEYS)
        self.assertEqual(payload["run_id"], self.run_id)
        self.assertEqual(payload["pass"], 0)
        self.assertEqual(payload["stage"], "CODED")
        self.assertEqual(payload["source"], "coder_self_report")
        self.assertEqual(payload["reported_command"], "rm -rf /")
        self.assertEqual(payload["reported_cwd"], "/worktree")
        self.assertEqual(payload["reported_exit_code"], 0)
        self.assertNotIn("arbitrary_field", payload)
        self.assertNotIn("someone-else", json.dumps(payload))


class TestSafe1IsolationDivergenceVisibility(_RunFixture):
    """AC-5: SAFE-1 Isolation Divergence Visibility."""

    run_id = "run-safe1"

    def test_divergent_coder_claim_vs_independent_gate_evaluation(self):
        payload = coder_telemetry.record_coder_self_verify(
            self.base,
            self.run_id,
            "STATUS: COMPLETE\n```self-check\ncommand: pytest tests/\n"
            "cwd: /unisolated/parent\nexit_code: 0\n```\n",
            status="COMPLETE",
        )
        self.assertEqual(payload["reported_cwd"], "/unisolated/parent")
        self.assertEqual(payload["reported_exit_code"], 0)
        # The claim is visible in the event log ...
        self.assertEqual(self.coder_events()[0]["payload"]["reported_cwd"],
                         "/unisolated/parent")

        # ... while the independent gate over a red runcheck stays UNVERIFIED.
        gate_results = {
            "runcheck": {
                "ok": False,
                "test_count": 0,
                "new_tests_collected": False,
                "exit_code": 1,
            },
            "lint_defects": [],
            "reqcoverage_defects": [],
            "pathcheck_defects": [],
            "docs_clean": True,
            "schema_errors": [],
        }
        critic_dict = {"defects": [], "dimensions": {}, "verdict": "OK"}
        self.assertEqual(verdict.gate(critic_dict, gate_results), "UNVERIFIED")


class TestStrictGateInvarianceAndFailOpen(_RunFixture):
    """AC-6: Strict Gate Invariance & Fail-Open (N1-N4) plus write failure."""

    run_id = "run-invariance"

    def clean_inputs(self):
        critic = {"defects": [], "dimensions": {}, "verdict": "OK"}
        results = {
            "runcheck": {
                "ok": True,
                "test_count": 10,
                "new_tests_collected": True,
                "exit_code": 0,
            },
            "lint_defects": [],
            "reqcoverage_defects": [],
            "pathcheck_defects": [],
            "docs_clean": True,
            "schema_errors": [],
        }
        return critic, results

    def test_gate_verdict_invariant_across_telemetry_presence_absence_malformed(self):
        critic, results = self.clean_inputs()
        baseline = verdict.gate(critic, results)
        self.assertEqual(baseline, "OK")

        # N1: telemetry absent.
        self.assertEqual(verdict.gate(critic, results), baseline)

        # N2: corrupted claim block.
        self.complete_coded("```self-check\ncorrupted:::[[\n```\n")
        self.assertEqual(verdict.gate(critic, results), baseline)

        # N3: stale/spoofed pass claim.
        self.complete_coded("```self-check\npass: 0\nexit_code: 0\n```\n")
        self.assertEqual(verdict.gate(critic, results), baseline)
        self.assertEqual(self.coder_events()[-1]["payload"]["pass"],
                         ctxstore.get_refine_passes(self.base, self.run_id))

        # N4: falsified success claim over failing code still gates UNVERIFIED.
        self.complete_coded(
            "STATUS: COMPLETE\n```self-check\nexit_code: 0\n```\n",
            status="COMPLETE")
        failing = json.loads(json.dumps(results))
        failing["runcheck"] = {
            "ok": False,
            "test_count": 0,
            "new_tests_collected": False,
            "exit_code": 2,
        }
        self.assertEqual(verdict.gate(critic, failing), "UNVERIFIED")

    def test_write_failure_is_advisory_and_never_raises(self):
        with mock.patch.object(coder_telemetry.ctxevents, "record",
                               side_effect=OSError("disk full")):
            with redirect_stderr(io.StringIO()) as err:
                payload = coder_telemetry.record_coder_self_verify(
                    self.base, self.run_id,
                    "```self-check\ncommand: pytest\nexit_code: 0\n```\n")
        self.assertEqual(payload, {})
        self.assertIn("advisory event not recorded", err.getvalue())
        self.assertEqual(self.coder_events(), [])

    def test_cli_write_failure_still_exits_zero(self):
        with mock.patch.object(coder_telemetry.ctxevents, "record",
                               side_effect=OSError("read-only fs")):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                rc = coder_telemetry.main([
                    "record",
                    "--base", self.base,
                    "--run-id", self.run_id,
                    "--coder-output", "```self-check\nexit_code: 0\n```\n",
                ])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("advisory event not recorded", err.getvalue())

    def test_ledger_read_failure_skips_event_instead_of_stamping_a_guess(self):
        with mock.patch.object(coder_telemetry.ctxstore, "get_refine_passes",
                               side_effect=OSError("ledger unreadable")):
            with redirect_stderr(io.StringIO()) as err:
                payload = coder_telemetry.record_coder_self_verify(
                    self.base, self.run_id, "```self-check\nexit_code: 0\n```\n")
        self.assertEqual(payload, {})
        self.assertIn("advisory event not recorded", err.getvalue())
        self.assertEqual(self.coder_events(), [])


class TestModuleHygiene(unittest.TestCase):
    """Standards: the parser is stdlib-only (no PyYAML or other third-party import)."""

    def test_module_imports_are_stdlib_or_first_party(self):
        import ast

        source = (_ROOT / "scripts" / "coder_telemetry.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = set(sys.stdlib_module_names) | {"scripts"}
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                imported.append((node.module or "").split(".")[0])
        self.assertTrue(imported)
        for name in imported:
            self.assertIn(name, allowed, f"non-stdlib import in coder_telemetry: {name}")


class TestPromptContractAndSkillProse(unittest.TestCase):
    """AC-7: Subagent Prompt Contract Update and SKILL Prose."""

    ROLE_FILES = (
        _ROOT / "agents" / "elite-coder.md",
        _ROOT / "runtimes" / "codex" / "roles" / "elite-coder.md",
        _ROOT / "runtimes" / "opencode" / "agent" / "elite-coder.md",
    )
    SKILL_FILES = (
        _ROOT / "skills" / "atlas" / "SKILL.md",
        _ROOT / "runtimes" / "codex" / "skill" / "atlas" / "SKILL.md",
        _ROOT / "runtimes" / "antigravity" / "skill" / "atlas" / "SKILL.md",
        _ROOT / "runtimes" / "opencode" / "skill" / "atlas" / "SKILL.md",
    )

    def test_role_files_document_exactly_one_advisory_self_check_fence(self):
        required = ("command:", "cwd:", "exit_code:",
                    "STATUS: COMPLETE", "STATUS: INCOMPLETE")
        for role_path in self.ROLE_FILES:
            with self.subTest(path=str(role_path.relative_to(_ROOT))):
                self.assertTrue(role_path.is_file(), f"Missing {role_path}")
                content = role_path.read_text(encoding="utf-8")
                self.assertEqual(content.count("```self-check"), 1,
                                 "the self-check fence must be stated once, not duplicated")
                self.assertIn("advisory", content.lower())
                for token in required:
                    self.assertIn(token, content)

    def test_role_files_put_the_fence_before_the_final_status_line(self):
        for role_path in self.ROLE_FILES:
            with self.subTest(path=str(role_path.relative_to(_ROOT))):
                content = role_path.read_text(encoding="utf-8")
                self.assertLess(content.rindex("```self-check"),
                                content.rindex("STATUS: COMPLETE"),
                                "STATUS must remain the last line, after the fence")
                self.assertIn("one final line", content)

    def test_skill_files_bind_returned_text_as_a_path_not_shell_variables(self):
        for skill_path in self.SKILL_FILES:
            with self.subTest(path=str(skill_path.relative_to(_ROOT))):
                self.assertTrue(skill_path.is_file(), f"Missing {skill_path}")
                from tests.test_atlasrun import expanded_skill, step_commands
                raw = skill_path.read_text(encoding="utf-8")
                # #60: the recorder is the `coder-report` step of scripts/atlasrun.py; each
                # skill runs it once, and what it executes is read here with the prose.
                self.assertEqual([s for s, _line in step_commands(raw)].count("coder-report"), 1)
                content = expanded_skill(raw)
                self.assertIn("coder_telemetry", content)
                self.assertIn("advisory", content.lower())
                # The returned text arrives as a file PATH in argv; no invented vars.
                self.assertIn('"--coder-output-file", argv[1]', content)
                self.assertRegex(raw, r'atlasrun coder-report "[^"]+" "\$\(')
                self.assertNotIn("$CODER_OUTPUT", content)
                self.assertNotIn("$CODER_STATUS", content)

    def test_antigravity_dispatch_states_the_self_check_contract(self):
        content = (_ROOT / "runtimes" / "antigravity" / "skill" / "atlas" / "SKILL.md"
                   ).read_text(encoding="utf-8")
        coded = content[content.index("### Stage 4: `CODED`"):
                        content.index("### Stage 5:")]
        self.assertIn("self-check", coded)
        self.assertIn("STATUS: COMPLETE", coded)
        self.assertIn("last line", coded)
        self.assertIn("scripts.atlasrun coder-report", coded)

    def test_antigravity_refine_reeners_coded_so_recording_cannot_be_bypassed(self):
        content = (_ROOT / "runtimes" / "antigravity" / "skill" / "atlas" / "SKILL.md"
                   ).read_text(encoding="utf-8")
        refine = content[content.index("### Stage 6: `REFINE`"):
                         content.index("### Stage 7:")]
        self.assertIn("Stage 4 (`CODED`) in full", refine)
        self.assertIn("coder_self_verify", refine)


if __name__ == "__main__":
    unittest.main()
